"""The test workflow's checks, fast (borg-zoo#826).

    python3 -m zoo ci select [--base REF | --all]    what a sweep would check, and why
    python3 -m zoo ci sweep  [--base REF | --all]    plan, preflight and plan every arm
    python3 -m zoo ci tests  [--jobs N]              the unit tests, one process per test file

`sweep` replaces the shell loops that ran one `python3 -m zoo ...` process per
experiment and per arm (about 50 minutes for the 768 experiments of 2026-11-28,
nearly all of it process start and catalogue load). It loads the catalogue
once, forks the workers after that, and plans every arm inside the same
process. It checks exactly what the loops checked:

- the experiment validates and plans (`zoo plan --experiment`);
- every arm of an experiment in experiments/ plans on its own
  (`zoo plan --experiment E --arm A`);
- every specimen an experiment names passes the preflight (`zoo preflight`).
  The preflight is a function of the specimen alone, so each specimen is
  checked once, not once per experiment.

With `--base REF` (a pull request) the sweep covers only the experiments and
smoke files that the change adds or modifies, plus every experiment that names
a specimen, profile or suite whose catalogue entry changed. It covers all of
them (the full sweep, run on main and nightly) when the change touches code
that planning uses (`planning_files`), the workflow itself, or the catalogue's
top-level fields, and when the base cannot be read. A regression in an
unchanged experiment that these rules miss is found by the next full sweep.
"""
import argparse
import ast
import json
import multiprocessing
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

from . import catalogue as cat_mod
from . import preflight

ROOT = cat_mod.ROOT
SHARDS = 4  # `zoo plan` default
WORKFLOW = '.github/workflows/test.yml'
# The catalogue files an experiment's plan reads, and the key holding their entries.
ENTRIES = {'specimens': 'specimens', 'profiles': 'profiles', 'suites': 'suites'}
# Top-level keys of those files that carry no pin or rule (prose only).
PROSE = {'note'}


class Fallback(Exception):
    """The change cannot be narrowed: sweep everything."""


def sweep_files(root=ROOT):
    """Every experiment and smoke file a full sweep checks (smoke/retired/ is never planned)."""
    root = Path(root)
    return [*sorted((root / 'experiments').glob('*.json')), *sorted((root / 'smoke').glob('*.json'))]


# --- what a change touches -------------------------------------------------

def _git(root, *args):
    done = subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True)
    if done.returncode:
        raise Fallback(f'git {" ".join(args)}: {done.stderr.strip() or done.returncode}')
    return done.stdout


def changed_files(base, root=ROOT):
    """(status, path) of every file that differs between `base` and the working tree's HEAD. Read
    NUL-delimited: git quotes a path with non-ASCII or unusual characters in its other formats."""
    out = _git(root, 'diff', '--name-status', '-z', '--no-renames', base, 'HEAD')
    fields = out.split('\0')
    return [(status[:1], path) for status, path in zip(fields[0::2], fields[1::2]) if status]


def _imports(path):
    """Names of the zoo modules that `path` imports (relative or `zoo.x`)."""
    found = set()
    for node in ast.walk(ast.parse(Path(path).read_text())):
        if isinstance(node, ast.ImportFrom) and node.level == 1:
            if node.module:
                found.add(node.module.split('.')[0])
            else:
                found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and (node.module or '').startswith('zoo.'):
            found.add(node.module.split('.')[1])
        elif isinstance(node, ast.Import):
            found.update(a.name.split('.')[1] for a in node.names if a.name.startswith('zoo.'))
    return found


def planning_files(root=ROOT):
    """The zoo/ files a plan or a preflight depends on: the modules the checks
    import, transitively, plus the package's entry points. Other modules (the
    site, the reports) cannot change what an experiment plans."""
    zoo = Path(root) / 'zoo'
    seen, todo = set(), ['catalogue', 'preflight', 'ci']
    while todo:
        name = todo.pop()
        path = zoo / f'{name}.py'
        if name in seen or not path.exists():
            continue
        seen.add(name)
        todo.extend(_imports(path))
    return {f'zoo/{name}.py' for name in seen} | {'zoo/__init__.py', 'zoo/__main__.py'}


def _read_catalogue_at(base, root):
    """The catalogue as it was at `base`, loaded from a temporary tree."""
    tmp = tempfile.TemporaryDirectory()
    (Path(tmp.name) / 'catalogue').mkdir()
    for name in ENTRIES:
        text = _git(root, 'show', f'{base}:catalogue/{name}.json')
        (Path(tmp.name) / f'catalogue/{name}.json').write_text(text)
    return tmp


def _top_level(path):
    raw = json.loads(Path(path).read_text())
    return {k: v for k, v in raw.items() if k not in PROSE and k != ENTRIES[Path(path).stem]}


def _profile_signature(cat, name):
    """What a profile plays: its entry and, for a class-dependent one, its parts' entries."""
    profile = cat['profiles'].get(name)
    if profile is None:
        return None
    parts = {part: cat['profiles'].get(part) for part in cat_mod.profile_parts(cat, name)}
    return json.dumps([profile, parts], sort_keys=True)


def catalogue_changes(base, root=ROOT):
    """The specimens, profiles and suites whose entry differs from `base`, as
    {'specimens': {...}, 'profiles': {...}, 'suites': {...}}. Raises Fallback
    when a top-level field (a schema, the harness pin) changed or the base
    cannot be read."""
    old_tree = _read_catalogue_at(base, root)
    with old_tree:
        try:
            old = cat_mod.catalogue(old_tree.name)
        except Exception as err:  # a catalogue the code cannot load: nothing to compare against
            raise Fallback(f'the catalogue at {base[:12]} does not load: {err}') from err
        for name in ENTRIES:
            if _top_level(Path(old_tree.name) / f'catalogue/{name}.json') != _top_level(root / f'catalogue/{name}.json'):
                raise Fallback(f'catalogue/{name}.json: a top-level field changed')
    new = cat_mod.catalogue(root)
    old_specimens, new_specimens = old['specimens']['specimens'], new['specimens']['specimens']
    changed = {
        'specimens': {n for n in {*old_specimens, *new_specimens} if old_specimens.get(n) != new_specimens.get(n)},
        'suites': {n for n in {*old['suites'], *new['suites']} if old['suites'].get(n) != new['suites'].get(n)},
        'profiles': {n for n in {*old['profiles'], *new['profiles']}
                     if _profile_signature(old, n) != _profile_signature(new, n)},
    }
    return changed


def names_of(path):
    """(specimens, profiles, suites) an experiment file names, read without validating it."""
    raw = json.loads(Path(path).read_text())
    return set(raw.get('specimens', [])), set(raw.get('profiles', [])), set(raw.get('suites', []))


def select(base=None, root=ROOT):
    """(files, reasons, full): the experiment files to sweep and why. `full` is
    true when every file is swept."""
    root = Path(root)
    everything = sweep_files(root)
    if not base:
        return everything, ['full sweep requested'], True
    try:
        rows = changed_files(base, root)
        planning = planning_files(root)
        for status, path in rows:
            if path in planning:
                raise Fallback(f'{path} changed: code that planning uses')
            if path == WORKFLOW:
                raise Fallback(f'{path} changed')
        catalogue_changed = any(p.startswith('catalogue/') and p.endswith(f'{n}.json')
                                for _, p in rows for n in ENTRIES)
        changed = catalogue_changes(base, root) if catalogue_changed else {k: set() for k in ENTRIES}
    except Fallback as why:
        return everything, [f'{why}: full sweep'], True
    edited = {root / path for status, path in rows
              if status != 'D' and Path(path).suffix == '.json' and Path(path).parent.as_posix() in ('experiments', 'smoke')}
    reasons, chosen = [], []
    for path in everything:
        specimens, profiles, suites = names_of(path)
        label = path.relative_to(root).as_posix()
        if path in edited:
            reasons.append(f'{label}: added or changed')
            chosen.append(path)
            continue
        hits = sorted([*(f'specimen {n}' for n in specimens & changed['specimens']),
                       *(f'profile {n}' for n in profiles & changed['profiles']),
                       *(f'suite {n}' for n in suites & changed['suites'])])
        if hits:
            reasons.append(f'{label}: names {", ".join(hits)}, changed in the catalogue')
            chosen.append(path)
    return chosen, reasons, False


# --- the sweep ---------------------------------------------------------------

_CATALOGUE = None  # loaded once in the parent, inherited by the forked workers


def check_experiment(path):
    """The problems of one experiment file: [] when it plans whole and, for an
    experiment, arm by arm. (path, problems, seconds)."""
    started = time.monotonic()
    path = Path(path)
    problems = []
    try:
        exp = cat_mod.load_experiment(path, None, _CATALOGUE)
        cat_mod.plan(exp, SHARDS, _CATALOGUE)
        if path.parent.name == 'experiments':
            for specimen, profile in cat_mod.arms(exp):
                arm = f'{specimen}:{profile}'
                try:
                    cat_mod.plan(cat_mod.narrow_to_arm(exp, arm), SHARDS, _CATALOGUE)
                except Exception as err:
                    problems.append(f'arm {arm} does not plan: {type(err).__name__}: {err}')
    except Exception as err:
        problems.append(f'{type(err).__name__}: {err}')
    return str(path), problems, time.monotonic() - started


def check_specimens(names, root=ROOT, fetch=preflight.git_fetch_file, threads=8):
    """{specimen: [problem]} for the specimens that fail the preflight; each is checked once."""
    cat = _CATALOGUE or cat_mod.catalogue(root)

    def one(name):
        return name, preflight.check({'specimens': [name]}, cat, fetch)
    with ThreadPoolExecutor(threads) as pool:
        return {name: problems for name, problems in pool.map(one, sorted(names)) if problems}


def sweep(files, jobs):
    """Run the sweep over `files`. (failures, seconds): failures is a list of "file: problem"."""
    global _CATALOGUE
    started = time.monotonic()
    _CATALOGUE = cat_mod.catalogue()
    failures = []
    specimens = set()
    for path in files:
        try:
            specimens |= names_of(path)[0]
        except Exception as err:
            failures.append(f'{path}: unreadable: {err}')
    # fork after the catalogue is loaded: the workers share it
    context = multiprocessing.get_context('fork')
    with ProcessPoolExecutor(jobs, mp_context=context) as pool:
        results = list(pool.map(check_experiment, [str(p) for p in files], chunksize=4))
    for path, problems, _ in results:
        failures.extend(f'{Path(path).relative_to(ROOT).as_posix()}: {p}' for p in problems)
    # an experiment that did not validate may name a specimen the catalogue lacks
    known = _CATALOGUE['specimens']['specimens']
    for name, problems in check_specimens({s for s in specimens if s in known}).items():
        failures.extend(f'preflight {name}: {p}' for p in problems)
    return failures, time.monotonic() - started


# --- the unit tests ----------------------------------------------------------

def unit_test_files(root=ROOT):
    """The test files, the slowest-looking (largest) first."""
    files = sorted((Path(root) / 'tests').glob('test_*.py'), key=lambda p: -p.stat().st_size)
    return [p.name for p in files]


def run_test_module(name, root=ROOT):
    """(name, returncode, output, seconds): `unittest discover` on one file, as the workflow ran them all."""
    started = time.monotonic()
    done = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-p', name],
                          cwd=root, capture_output=True, text=True)
    return name, done.returncode, done.stdout + done.stderr, time.monotonic() - started


def run_tests(jobs, root=ROOT):
    """Run every test file in its own process, `jobs` at a time. (failed names, seconds)."""
    started = time.monotonic()
    failed = []
    with ThreadPoolExecutor(jobs) as pool:
        for name, code, output, seconds in pool.map(lambda n: run_test_module(n, root), unit_test_files(root)):
            print(f'{"ok  " if code == 0 else "FAIL"} {seconds:7.1f}s  {name}')
            if code:
                failed.append(name)
                print(output)
    return failed, time.monotonic() - started


# --- command line ------------------------------------------------------------

def summary(lines):
    path = os.environ.get('GITHUB_STEP_SUMMARY')
    if path:
        with open(path, 'a') as out:
            out.write('\n'.join(lines) + '\n')


def main(argv):
    p = argparse.ArgumentParser(prog='python -m zoo ci', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('command', choices=['select', 'sweep', 'tests'])
    p.add_argument('--base', default=None, help='a pull request: sweep only what the change since this commit touches')
    p.add_argument('--all', action='store_true', help='sweep every experiment (main, nightly)')
    p.add_argument('--jobs', type=int, default=os.cpu_count() or 1)
    args = p.parse_args(argv)
    if args.command == 'tests':
        failed, seconds = run_tests(args.jobs)
        print(f'{len(unit_test_files())} test files in {seconds:.0f}s, {len(failed)} failed')
        summary([f'unit tests: {len(unit_test_files())} files in {seconds:.0f} s, {len(failed)} failed'])
        return 1 if failed else 0
    files, reasons, full = select(None if args.all else args.base)
    scope = f'all {len(files)} experiment and smoke files' if full else f'{len(files)} of {len(sweep_files())} files'
    print(f'sweep: {scope}')
    for reason in reasons[:40]:
        print(f'  {reason}')
    if len(reasons) > 40:
        print(f'  ... and {len(reasons) - 40} more')
    if args.command == 'select':
        return 0
    failures, seconds = sweep(files, args.jobs)
    for failure in failures:
        print(f'FAIL {failure}', file=sys.stderr)
    print(f'swept {len(files)} files in {seconds:.0f}s, {len(failures)} problems')
    summary([f'sweep: {scope}' + (' (a change to what the checks use)' if full and args.base else ''),
             *(f'- {r}' for r in reasons[:20]), f'{len(failures)} problems in {seconds:.0f} s'])
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
