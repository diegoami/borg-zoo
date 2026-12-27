"""Automatic pilots for Parametrized-Borg pull requests (borg-zoo#827).

A Parametrized-Borg pull request into `track-p2` that carries the label
`zoo-pilot` gets the zoo's standard paired pilot: its head against its
merge base with `track-p2`, the shipped settings in both arms, the 45 starts
of `classes-1800-verysmall` at 100,000 turns. Nobody opens a request issue or
a zoo session; a scheduled workflow (`.github/workflows/auto-pilot.yml`) does
this, using only the workflow's own token (a public repository is readable
without a secret):

    python3 -m zoo autopilot run [--dry-run]    find labelled pull requests, start pilots
    python3 -m zoo autopilot report ...         the result, posted (auto-pilot-report.yml)

`run` takes each labelled pull request whose head has no pilot yet and, for
at most MAX pilots at a time, writes the pilot's definition, specimens and
experiment on a branch `autopilot/prN-HEAD8` (main plus those generated
files; they never enter main's catalogue, so the full CI sweep of #826 never
re-checks them) and dispatches `compare.yml` on that branch. A pilot whose
pull request has a newer head is cancelled and the new head is piloted once.
The branch name is the record that a head was piloted.

Settings, as repository variables (Settings > Secrets and variables >
Actions > Variables), read from the environment:

    AUTOPILOT_MAX      pilots running at once          (default 1)
    AUTOPILOT_SHARDS   run jobs per specimen           (default 3: 6 run jobs)
    AUTOPILOT_LABEL    the label                       (default zoo-pilot)

Pilots only: a larger tier is still the owner's call (RULES 14, 16).
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from . import catalogue as cat_mod
from . import define, preflight, stats

ROOT = cat_mod.ROOT
SOURCE = 'diegoami/Parametrized-Borg'
BASE_BRANCH = 'track-p2'
ZOO = 'diegoami/borg-zoo'
ISSUE = 827                       # the zoo issue every generated definition names
TIER = 'verysmall'                # classes-1800 starts 1-45, 100,000 turns
SETTINGS = {'borg_reborn_core': 'borg-rs', 'borg_reborn_errand': 'none'}  # the shipped game
PROFILE_PREFIX = 'autopilot'
ARM = 'ship'
BRANCH_PREFIX = 'autopilot/'
TRACKING_LABEL = 'autopilot'
TRACKING_TITLE = 'Automatic pilots of Parametrized-Borg pull requests: results'


def setting(name, default):
    value = os.environ.get(name, '').strip()
    return type(default)(value) if value else default


# --- names -----------------------------------------------------------------

def branch_name(number, head):
    return f'{BRANCH_PREFIX}pr{number}-{head[:8]}'


def experiment_name(number, head):
    return f'autopilot-pr{number}-{head[:8]}'


def specimen_name(sha):
    return f'4.2.6-reborn-rust-autopilot-{sha[:8]}'


def parse_branch(branch):
    """(pull request number, head8) of an autopilot branch, or None."""
    m = re.fullmatch(rf'{re.escape(BRANCH_PREFIX)}pr(\d+)-([0-9a-f]{{8}})', branch or '')
    return (int(m.group(1)), m.group(2)) if m else None


# --- GitHub (read with the workflow's token) ----------------------------------

def gh_api(path, method='GET', body=None, token=None):
    """The JSON of a `gh api` call; `body` is sent as the JSON request body; `token` replaces
    the workflow's own."""
    cmd = ['gh', 'api', '-X', method, path]
    if body is not None:
        cmd += ['--input', '-']
    env = dict(os.environ, GH_TOKEN=token) if token else None
    done = subprocess.run(cmd, input=json.dumps(body) if body is not None else None,
                          capture_output=True, text=True, env=env)
    if done.returncode:
        raise RuntimeError(f'gh api {method} {path}: {done.stderr.strip() or done.stdout.strip()}')
    return json.loads(done.stdout) if done.stdout.strip() else None


def requested_pulls(api, label):
    """Open pull requests into the integration branch with `label`, oldest first."""
    out, page = [], 1
    while True:
        batch = api(f'repos/{SOURCE}/pulls?state=open&base={BASE_BRANCH}&per_page=100&page={page}')
        out += [p for p in batch if label in {x['name'] for x in p.get('labels', [])}]
        if len(batch) < 100:
            break
        page += 1
    return sorted(out, key=lambda p: p['number'])


def merge_base(api, head):
    return api(f'repos/{SOURCE}/compare/{BASE_BRANCH}...{head}')['merge_base_commit']['sha']


def pilot_branches(api):
    """Names of the autopilot branches of the zoo repository."""
    refs = api(f'repos/{ZOO}/git/matching-refs/heads/{BRANCH_PREFIX.rstrip("/")}') or []
    names = {r['ref'].removeprefix('refs/heads/') for r in refs}
    return {n for n in names if n.startswith(BRANCH_PREFIX)}


def stale_branches(api, wanted, active, now, days=7):
    """Autopilot branches nobody needs: not the current head of a labelled pull request, no run in
    flight on them, and their commit is more than `days` old (a rerun of a failed pilot still finds them)."""
    refs = api(f'repos/{ZOO}/git/matching-refs/heads/{BRANCH_PREFIX.rstrip("/")}') or []
    out = []
    for ref in refs:
        name = ref['ref'].removeprefix('refs/heads/')
        if not name.startswith(BRANCH_PREFIX) or name in wanted or name in active:
            continue
        committed = api(f'repos/{ZOO}/commits/{ref["object"]["sha"]}')['commit']['committer']['date']
        age = now - datetime.datetime.fromisoformat(committed.replace('Z', '+00:00'))
        if age > datetime.timedelta(days=days):
            out.append(name)
    return out


def pilot_runs(api):
    """compare.yml runs of autopilot branches that have not finished: {id, branch, status}."""
    out = []
    for status in ('queued', 'in_progress'):
        runs = api(f'repos/{ZOO}/actions/workflows/compare.yml/runs?status={status}&per_page=100')
        out += [{'id': r['id'], 'branch': r['head_branch'], 'status': status}
                for r in runs.get('workflow_runs', []) if (r['head_branch'] or '').startswith(BRANCH_PREFIX)]
    return out


def ran_branches(api, names):
    """The autopilot branches among `names` that have a compare.yml run that was not cancelled, in
    any other state. A branch without one was pushed but never dispatched, or its only runs were
    cancelled (the label was removed, then put back): a fresh opt-in dispatches it again."""
    out = set()
    for name in names:
        runs = api(f'repos/{ZOO}/actions/workflows/compare.yml/runs?branch={name}&per_page=100').get('workflow_runs', [])
        if any(r.get('conclusion') != 'cancelled' for r in runs):
            out.add(name)
    return out


# --- what a specimen pins ----------------------------------------------------

def sha256(data):
    return hashlib.sha256(data).hexdigest()


NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')   # a bare file name; no path, no leading dot
ENTRY = re.compile(r'(borg_[a-zA-Z0-9_@]+):[ \t]*(.*)')


def fetch_commit(repository, sha, into):
    """Fetch one commit of a public repository into the empty git directory `into`. Nothing is
    checked out and nothing of it is run: its files are read as data with read_blob."""
    def git(*args):
        done = subprocess.run(['git', '-C', str(into), *args], capture_output=True, text=True)
        if done.returncode:
            raise RuntimeError(f'git {args[0]} {repository}@{sha[:8]}: {done.stderr.strip()}')
    git('init', '-q')
    git('fetch', '-q', '--depth', '1', f'https://github.com/{repository}', sha)


def read_blob(into, path, commit='FETCH_HEAD'):
    """The bytes of a regular file of the fetched commit, or None. A symbolic link or a submodule
    is not read."""
    listed = subprocess.run(['git', '-C', str(into), 'ls-tree', '-z', commit, '--', path],
                            capture_output=True, text=True)
    if listed.returncode or not listed.stdout:
        return None
    mode, kind, *_ = listed.stdout.split(None, 2)
    if kind != 'blob' or mode not in ('100644', '100755'):
        return None
    return subprocess.run(['git', '-C', str(into), 'show', f'{commit}:{path}'], capture_output=True, check=True).stdout


def parse_settings(text):
    """{name: value text} of the single-line `borg_name: value` entries of a pborg.yaml, or of the
    `borg_name = value` lines of a borg.txt. The pull request's own settings editor is never run
    (it would run its code with this job's write token): this is the same reading, here."""
    values = {}
    for line in text.splitlines():
        match = ENTRY.fullmatch(line.rstrip('\r'))
        if match:
            name, value = match.groups()
            if value.startswith('"'):
                try:
                    value, _ = json.JSONDecoder().raw_decode(value)
                except ValueError:
                    continue
            else:
                value = re.split(r'\s+#', value, maxsplit=1)[0].strip()
            values[name] = value
            continue
        match = re.match(r'^[ \t]*(borg_\w+)[ \t]*=[ \t]*(.*?)[ \t]*$', line)
        if match:
            values[match.group(1)] = match.group(2)
    return values


def pinned_inputs(read):
    """{'scary_lists': {name: sha256}, 'plans': {name: sha256}} the shipped configuration of a
    commit reads, as a specimen pins them (the build refuses a scary list the specimen does not pin).
    `read(path)` gives a file's bytes or None."""
    text = read('harness/pborg.yaml') or read('harness/borg.txt')
    if text is None:
        raise RuntimeError('the commit has neither harness/pborg.yaml nor harness/borg.txt')
    values = parse_settings(text.decode('utf-8', errors='replace'))
    out = {}
    for key, folder, field in (('borg_scary_list', 'harness', 'scary_lists'), ('borg_plan', 'harness/plans', 'plans')):
        name = values.get(key)
        if name and name != 'none':
            if not NAME.fullmatch(name):
                raise RuntimeError(f'{key} {name!r} is not a bare file name')
            data = read(f'{folder}/{name}')
            if data is None:
                raise RuntimeError(f'{folder}/{name} is not a regular file of the commit')
            out[field] = {name: sha256(data)}
    return out


def specimen_block(sha, role, number, inputs):
    """A catalogue specimen for a pilot build: labelled as a pilot, never as a shipped build."""
    return {'name': specimen_name(sha), 'repository': SOURCE, 'ref': sha,
            'label': f'Automatic pilot build (borg-zoo#{ISSUE}): {role} of {SOURCE}#{number}, commit {sha[:8]}, '
                     f'built to be measured once against its pair; not a shipped build.',
            **inputs}


# --- the definition ----------------------------------------------------------

def definition(number, head, base, head_inputs, base_inputs):
    name = experiment_name(number, head)
    base_name, head_name = specimen_name(base), specimen_name(head)
    return {
        'name': name,
        'issue': ISSUE,
        'question': f'Does {SOURCE}#{number} ({head[:8]}) play differently from its {BASE_BRANCH} merge base '
                    f'({base[:8]}) at the shipped settings?',
        'tier': TIER,
        'suite': define.TIERS[TIER],
        'pilot': True,
        'specimens': [specimen_block(base, 'merge base', number, base_inputs),
                      specimen_block(head, 'head', number, head_inputs)],
        'settings': dict(SETTINGS),
        'profile_prefix': PROFILE_PREFIX,
        'arms': {ARM: {}},
        'control_specimen': base_name,
        'control_profile': f'{PROFILE_PREFIX}-{ARM}',
        'owner_authorization': f'Standing, borg-zoo#{ISSUE}: a Parametrized-Borg pull request into {BASE_BRANCH} labelled '
                               'zoo-pilot is piloted automatically, as a pilot only. Heavier tiers stay the owner\'s call.',
        'prespecified': (
            'Fixed before any result (RULES 14, 16, 22, #758). A paired pilot, descriptive only: the head and '
            f'the merge base of pull request {SOURCE}#{number}, the shipped settings in both, the same starts '
            f'(classes-1800 starts 1-45, five per class, {define.TIERS[TIER]}), 100,000 turns. Gate: no '
            'config_error; one binary per build; every cell ends in death, turn_cap or borg_stopped. Progress '
            'endpoint CL5 reached by 100,000 turns (known attainment out of all starts), deaths, unfinished '
            'cells, and the pairing against the merge base (rescued, newly killed, exact McNemar p, identical '
            'plays). A pilot is a lead for the pull request\'s own checks, never a claim of improvement '
            '(RULES 8).'),
        'extra': {'retain_evidence': False,
                  'auto_pilot': {'pull_request': f'{SOURCE}#{number}', 'head': head,
                                 'base_branch': BASE_BRANCH, 'merge_base': base}},
    }


def generate(root, number, head, base, head_inputs, base_inputs):
    """Write the definition, specimens, profile and experiment into `root`; (experiment path, problems)."""
    root = Path(root)
    d = definition(number, head, base, head_inputs, base_inputs)
    path = root / 'definitions' / f'{d["name"]}.yaml'
    path.write_text(f'# Generated by zoo autopilot (borg-zoo#{ISSUE}); not part of main.\n' + define.dump(d))
    _, problems, changes = define.plan(path, root)
    if problems:
        return None, problems
    define.write(changes, root)
    exp_path = define.target(d, root)
    cat = cat_mod.catalogue(root)
    exp = cat_mod.experiment(exp_path, cat)
    cat_mod.plan(exp, 3, cat)
    problems = preflight.check(exp, cat)
    return (None, problems) if problems else (exp_path, [])


# --- the scheduled run -------------------------------------------------------

def git(*args, check=True):
    done = subprocess.run(['git', *args], capture_output=True, text=True)
    if check and done.returncode:
        raise RuntimeError(f'git {" ".join(args)}: {done.stderr.strip()}')
    return done.stdout.strip()


def redispatch(pull, api, shards, dispatch=None):
    """Dispatch compare.yml on the branch of a pilot that was pushed and never ran."""
    number, head = pull['number'], pull['head']['sha']
    branch, experiment = branch_name(number, head), f'experiments/{experiment_name(number, head)}.json'
    (dispatch or dispatch_compare)(branch, experiment, shards)
    return {'pull': number, 'head': head, 'branch': branch, 'experiment': experiment, 'redispatched': True}


def commit_inputs(sha):
    """What the shipped configuration of a Parametrized-Borg commit pins, read as data."""
    with tempfile.TemporaryDirectory() as tmp:
        fetch_commit(SOURCE, sha, tmp)
        return pinned_inputs(lambda path: read_blob(tmp, path))


def start_pilot(pull, api, shards, run=git, dispatch=None, root=None, inputs_of=commit_inputs):
    """Generate a pilot's branch for one pull request, push it and dispatch compare.yml on it.

    The files are generated in a disposable worktree of HEAD, so a pilot that fails half way leaves
    nothing in the checkout for the next one to commit. A dispatch that fails leaves the pushed
    branch; the next scan sees it has no run and dispatches again."""
    root = Path(root or ROOT)
    number, head = pull['number'], pull['head']['sha']
    base = merge_base(api, head)
    if base == head:
        raise RuntimeError('the head is its own merge base: nothing to compare')
    inputs = {head: inputs_of(head), base: inputs_of(base)}
    branch = branch_name(number, head)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / 'work'
        run('-C', str(root), 'worktree', 'add', '-q', '--detach', str(work), 'HEAD')
        try:
            exp_path, problems = generate(work, number, head, base, inputs[head], inputs[base])
            if problems:
                raise RuntimeError('; '.join(problems))
            run('-C', str(work), 'add', '-A')
            run('-C', str(work), '-c', 'user.name=borg-zoo', '-c', 'user.email=borg-zoo@users.noreply.github.com',
                'commit', '-q', '-m', f'Automatic pilot of {SOURCE}#{number} at {head[:8]} against {base[:8]} (borg-zoo#{ISSUE})')
            run('-C', str(work), 'push', 'origin', f'HEAD:refs/heads/{branch}')
            experiment = exp_path.relative_to(work).as_posix()
        finally:
            run('-C', str(root), 'worktree', 'remove', '--force', str(work), check=False)
    (dispatch or dispatch_compare)(branch, experiment, shards)
    return {'pull': number, 'head': head, 'base': base, 'branch': branch, 'experiment': experiment}


def dispatch_compare(branch, experiment, shards):
    subprocess.run(['gh', 'workflow', 'run', 'compare.yml', '--repo', ZOO, '--ref', branch,
                    '-f', f'experiment={experiment}', '-f', 'arm=', '-f', f'shards={shards}'], check=True)


def choose(pulls, branches, runs, limit, ran=None, skip=()):
    """(candidates, to cancel, room): what this scan does about the labelled pulls.

    Each candidate is (pull, kind): kind "new" for a head with no branch, "dispatch" for a head whose
    branch exists but has no run that was not cancelled (`ran` lists the branches that have one;
    None counts every branch as having run). A head with a run is done; a head named in `skip`
    (backing off after failures) is left out. A run of an autopilot branch whose pull request has a
    newer head, or no longer asks for a pilot, is cancelled; it still holds its slot until it has
    stopped, so it counts against `limit` this scan and the replacement starts at the next one.
    `room` is the number of pilots that may start now: the caller tries the candidates, oldest pull
    request first, until that many dispatches have succeeded, so a pull request that cannot be
    prepared never blocks those behind it."""
    wanted = {p['number']: branch_name(p['number'], p['head']['sha']) for p in pulls}
    cancel = []
    for run in runs:
        parsed = parse_branch(run['branch'])
        if parsed and wanted.get(parsed[0]) != run['branch']:
            cancel.append(run)
    room = max(0, limit - len({r['branch'] for r in runs}))
    todo = []
    for p in pulls:
        name = wanted[p['number']]
        if name in skip:
            continue
        if name not in branches:
            todo.append((p, 'new'))
        elif ran is not None and name not in ran:
            todo.append((p, 'dispatch'))
    return todo, cancel, room


def find_tracking_issue(api, create=True):
    found = api(f'repos/{ZOO}/issues?labels={TRACKING_LABEL}&state=open&per_page=1')
    if found:
        return found[0]['number']
    if not create:
        return None
    body = (f'One comment per automatic pilot of a Parametrized-Borg pull request labelled `zoo-pilot` '
            f'(borg-zoo#{ISSUE}, `docs/AUTOPILOT.md`): the paired result of its head against its `{BASE_BRANCH}` '
            'merge base, or why the pilot could not run. Pilots only, descriptive (RULES 8, 14); a larger '
            'tier is the owner\'s call.')
    return api(f'repos/{ZOO}/issues', 'POST', {'title': TRACKING_TITLE, 'body': body, 'labels': [TRACKING_LABEL]})['number']


MARK = '<!-- autopilot {kind} pr={pr} head={head} -->'


def comment(api, issue, text, repository=ZOO):
    footer = '\n\n---\n_Posted by the zoo\'s automatic pilot workflow (borg-zoo#827)._'
    return api(f'repos/{repository}/issues/{issue}/comments', 'POST', {'body': text + footer})


BOT = 'github-actions[bot]'   # the author of every comment this workflow posts with its own token


def comments_by(api, repository, number, author):
    """The comments of an issue or pull request written by `author`. Anyone can comment on a
    public repository, so a marker in somebody else's comment is never a record."""
    out, page = [], 1
    while True:
        batch = api(f'repos/{repository}/issues/{number}/comments?per_page=100&page={page}')
        out += [c for c in batch if (c.get('user') or {}).get('login') == author]
        if len(batch) < 100:
            return out
        page += 1


def already_posted(api, issue, marker, repository=ZOO, author=BOT):
    return any(marker in c['body'] for c in comments_by(api, repository, issue, author))


FAILED = re.compile(r'<!-- autopilot (?:new|dispatch)-failed pr=(\d+) head=([0-9a-f]+) -->')
BACKOFF = datetime.timedelta(minutes=30)   # after the first failure; doubles with each
MAX_ATTEMPTS = 5                           # then the head is left until the pull request moves on


def failure_history(api, issue):
    """{(pull number, head8): [times of its failed attempts]} from the tracking issue's comments
    that this workflow wrote (not from anyone else's: an outside comment cannot use up a head's
    attempts)."""
    out = {}
    for c in comments_by(api, ZOO, issue, BOT):
        m = FAILED.search(c['body'])
        if m:
            out.setdefault((int(m.group(1)), m.group(2)), []).append(
                datetime.datetime.fromisoformat(c['created_at'].replace('Z', '+00:00')))
    return out


def backing_off(failures, now):
    """The (number, head8) keys that must not be tried yet: the last failure is more recent than
    BACKOFF * 2**(failures - 1) ago, or MAX_ATTEMPTS failures have been recorded."""
    out = set()
    for key, times in failures.items():
        if len(times) >= MAX_ATTEMPTS or now - max(times) < BACKOFF * 2 ** (len(times) - 1):
            out.add(key)
    return out


def run_scan(api=gh_api, dry_run=False, start=start_pilot, redo=redispatch, now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    label, limit, shards = setting('AUTOPILOT_LABEL', 'zoo-pilot'), setting('AUTOPILOT_MAX', 1), setting('AUTOPILOT_SHARDS', 3)
    pulls = requested_pulls(api, label)
    branches = pilot_branches(api)
    wanted = {branch_name(p['number'], p['head']['sha']) for p in pulls}
    runs = pilot_runs(api)
    notify_errors = []
    try:
        issue = find_tracking_issue(api, create=False)
        failures = failure_history(api, issue) if issue else {}
    except Exception as err:  # scheduling goes on without the history; the error is reported at the end
        issue, failures = None, {}
        notify_errors.append(f'reading the tracking issue: {err}')
    waiting = backing_off(failures, now)
    skip = {branch_name(p['number'], p['head']['sha']) for p in pulls if (p['number'], p['head']['sha'][:8]) in waiting}
    todo, cancel, room = choose(pulls, branches, runs, limit, ran_branches(api, wanted & branches), skip)
    report = {'labelled': [p['number'] for p in pulls], 'candidates': [(p['number'], kind) for p, kind in todo],
              'backing_off': sorted(n for n, _ in waiting), 'room': room,
              'cancel': [r['id'] for r in cancel], 'started': [], 'failed': [], 'deferred': [], 'notify_errors': notify_errors}
    print(json.dumps(report))
    if dry_run:
        return report
    for r in cancel:
        subprocess.run(['gh', 'run', 'cancel', str(r['id']), '--repo', ZOO], check=False)
    active = {r['branch'] for r in runs}
    for name in stale_branches(api, wanted, active, now):
        api(f'repos/{ZOO}/git/refs/heads/{name}', 'DELETE')
    for pull, kind in todo:
        if room <= 0:
            report['deferred'].append(pull['number'])
            continue
        number, head = pull['number'], pull['head']['sha']
        try:
            report['started'].append((redo if kind == 'dispatch' else start)(pull, api, shards))
            room -= 1          # only a dispatched pilot takes a slot; a failed attempt takes none
        except Exception as err:  # one pull request's trouble must not stop the others, nor block them
            print(f'pilot of #{number} {head[:8]} failed to {"dispatch" if kind == "dispatch" else "start"}: {err}',
                  file=sys.stderr)
            report['failed'].append({'pull': number, 'error': str(err)})
            tries = len(failures.get((number, head[:8]), [])) + 1
            marker = MARK.format(kind=f'{kind}-failed', pr=number, head=head[:8])
            again = ('It is tried again after a back-off, and not at all after '
                     f'{MAX_ATTEMPTS} failures; a new push is piloted as a new head.' if tries < MAX_ATTEMPTS else
                     f'This was attempt {tries}: it is not tried again for this head.')
            try:  # a failed notification must not stop the pull requests behind this one
                issue = issue or find_tracking_issue(api)
                comment(api, issue, f'{marker}\n**Pilot of {SOURCE}#{number} ({head[:8]}) could not '
                                    f'{"be dispatched" if kind == "dispatch" else "start"} (attempt {tries}).** `{err}`\n\n{again}')
            except Exception as note:
                print(f'the failure of #{number} could not be recorded: {note}', file=sys.stderr)
                notify_errors.append(f'recording the failure of #{number}: {note}')
    return report


# --- the result ----------------------------------------------------------------

def load_result(results, name, run):
    """(meta, cells) of exactly the run `run` ("RUN-ATTEMPT", as compare.yml names the directory) of the
    experiment under results/, or None. No other run is ever used in its place."""
    meta_path = Path(results, name, run, 'meta.json')
    if not meta_path.is_file():
        return None
    meta = json.loads(meta_path.read_text())
    cells = [json.loads(line) for line in (meta_path.parent / 'cells.jsonl').read_text().splitlines() if line.strip()]
    return meta, cells


def p_text(p):
    return 'n/a' if p is None else f'{p:.3f}'


def result_text(meta, cells, site='https://diegoami.github.io/borg-zoo/'):
    exp = meta['experiment']
    auto = exp.get('auto_pilot', {})
    head, base = auto.get('head', ''), auto.get('merge_base', '')
    # Pilots recorded before the switch always compared with track-p.
    base_branch = auto.get('base_branch', 'track-p')
    control, profile = exp['control'], exp['control_profile']
    by = {}
    for c in cells:
        by.setdefault(c['specimen'], []).append(c)
    rows = []
    for label, sha in (('merge base', base), ('head', head)):
        s = stats.arm_summary(by.get(specimen_name(sha), []))
        other = {k: v for k, v in s['counts'].items() if v and k not in ('death', 'turn_cap')}
        rows.append(f'| {label} `{sha[:8]}` | {s["cells"]} | {s["deaths"]} / {s["valid"]} | '
                    f'{s["cl5_reached"]} / {s["cl5_known"]} | {s["median_max_level"]} | '
                    f'{", ".join(f"{k} {v}" for k, v in sorted(other.items())) or "none"} |')
    lines = [f'**Automatic pilot of {auto.get("pull_request", exp["name"])}**: head `{head[:8]}` against its '
             f'`{base_branch}` merge base `{base[:8]}`, shipped settings, classes-1800 starts 1-45, 100,000 turns.', '',
             '| build | cells | deaths / finished | CL5 by 100,000 turns | median max level | other outcomes |',
             '|---|---|---|---|---|---|', *rows, '']
    if control in by and specimen_name(head) in by:
        p = stats.paired(by[control], by[specimen_name(head)])
        lines += [f'Paired over {p["pairs"]} starts: **rescued {p["rescued"]}**, **newly killed {p["newly_killed"]}** '
                  f'(exact McNemar p = {p_text(p["death_p"])}); CL5 by 100,000 turns gained {p["cl5_gained"]}, '
                  f'lost {p["cl5_lost"]} over {p["cl5_pairs"]} known pairs (p = {p_text(p["cl5_p"])}); '
                  f'{p["identical_traces"]} identical plays.', '']
    missing = meta.get('missing_cells', 0)
    if missing:
        lines += [f'**{missing} cells have no record** (a job failed or was cancelled); read the run before the numbers.', '']
    lines += [f'Run: {meta.get("run_url", "")} · [zoo site]({site}) · pilot only, descriptive (RULES 8, 14); '
              'a larger tier is the owner\'s call.']
    return '\n'.join(lines)


def run_report(args, api=gh_api, pr_api=None):
    parsed = parse_branch(args.branch)
    if not parsed:
        print(f'{args.branch} is not an autopilot branch')
        return 0
    number, head8 = parsed
    if args.conclusion == 'cancelled':
        print('cancelled (superseded or stopped): nothing to report')
        return 0
    name = f'autopilot-pr{number}-{head8}'
    marker = MARK.format(kind='result', pr=number, head=f'{head8} run={args.run_id}-{args.attempt}')
    run = f'{args.run_id}-{args.attempt}'
    loaded = load_result(args.results, name, run) if args.conclusion == 'success' else None
    if loaded:
        text = f'{marker}\n{result_text(*loaded)}'
    else:
        why = args.conclusion if args.conclusion != 'success' else 'succeeded but left no result under its own run id'
        text = (f'{marker}\n**Automatic pilot of {SOURCE}#{number} ({head8}): the run {why}.** '
                f'No result was recorded. Run: https://github.com/{ZOO}/actions/runs/{args.run_id}')
    summary = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary:
        Path(summary).write_text(text + '\n')
    if args.dry_run:
        print(text)
        return 0
    # Two destinations, each tried whatever happens to the other; a failure of either ends the job red
    # (after both were tried), and a rerun posts to the one that failed, once (markers are looked for
    # among this workflow's own comments only).
    errors = []
    try:
        issue = find_tracking_issue(api)
        if not already_posted(api, issue, marker):
            comment(api, issue, text)
    except Exception as err:
        errors.append(f'the tracking issue: {err}')
    token = os.environ.get('PR_TOKEN', '')
    if token:  # a token with write access to Parametrized-Borg: the result also goes on the pull request
        try:
            post_api = pr_api or (lambda path, method='GET', body=None: gh_api(path, method, body, token))
            login = post_api('user')['login']
            if not already_posted(post_api, number, marker, SOURCE, login):
                comment(post_api, number, text, SOURCE)
        except Exception as err:
            errors.append(f'{SOURCE}#{number}: {err}')
    if errors:
        raise RuntimeError('result not delivered to: ' + '; '.join(errors))
    return 0


def finished_pilot_runs(api, days=14, now=None):
    """The compare.yml runs of autopilot branches that have finished, from the last `days` days."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    since = (now - datetime.timedelta(days=days)).strftime('%Y-%m-%d')
    out, page = [], 1
    while True:
        batch = api(f'repos/{ZOO}/actions/workflows/compare.yml/runs?status=completed&per_page=100&page={page}'
                    f'&created=%3E%3D{since}').get('workflow_runs', [])
        out += [r for r in batch if parse_branch(r['head_branch'])]
        if len(batch) < 100:
            return out
        page += 1


def report_pending(api, results, dry_run=False, pr_api=None, days=14, runs=None):
    """Post the result of every finished pilot that has none yet. The `workflow_run` report can miss a run
    (it did not fire for a run dispatched with the workflow token), so each scan reconciles: a result is
    posted once per run and attempt, whoever posts it first (the marker is looked for among this workflow's
    own comments). Every run is tried; the errors are raised together at the end."""
    errors, done = [], []
    for r in (runs if runs is not None else finished_pilot_runs(api, days)):
        args = argparse.Namespace(branch=r['head_branch'], run_id=str(r['id']), attempt=str(r.get('run_attempt', 1)),
                                  conclusion=r.get('conclusion') or 'failure', results=results, dry_run=dry_run)
        try:
            run_report(args, api, pr_api)
            done.append(r['id'])
        except Exception as err:
            errors.append(f'run {r["id"]}: {err}')
    if errors:
        raise RuntimeError('; '.join(errors))
    return done


def main(argv):
    p = argparse.ArgumentParser(prog='python -m zoo autopilot', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('run', help='start pilots for labelled pull requests')
    s.add_argument('--dry-run', action='store_true', help='say what would start or be cancelled; change nothing')
    s = sub.add_parser('report', help='post the result of a finished pilot')
    s.add_argument('--branch', required=True)
    s.add_argument('--run-id', required=True)
    s.add_argument('--attempt', default='1')
    s.add_argument('--conclusion', required=True)
    s.add_argument('--results', required=True, help='the results/ directory of the results branch')
    s.add_argument('--dry-run', action='store_true')
    s = sub.add_parser('report-pending', help='post the result of every finished pilot that has none yet')
    s.add_argument('--results', required=True, help='the results/ directory of the results branch')
    s.add_argument('--dry-run', action='store_true')
    args = p.parse_args(argv)
    if args.cmd == 'report-pending':
        try:
            print(json.dumps({'reported': report_pending(gh_api, args.results, args.dry_run)}))
        except RuntimeError as err:
            print(err, file=sys.stderr)
            return 1
        return 0
    if args.cmd == 'run':
        report = run_scan(dry_run=args.dry_run)
        # a scan that could not record a failure ends red, after it has tried every pull request
        return 1 if report['notify_errors'] or (report['failed'] and not report['started']) else 0
    return run_report(args)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
