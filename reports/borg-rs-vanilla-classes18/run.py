"""Reproduce the Zoo classes-18 parity pilot with prepared Borg-rs builds."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import redirect_stdout
import hashlib
import importlib.machinery
import importlib.util
from itertools import zip_longest
import json
from pathlib import Path
import platform
import subprocess

from zoo import borgrs, catalogue

parser = argparse.ArgumentParser()
parser.add_argument('gate', type=Path)
parser.add_argument('output', type=Path)
parser.add_argument('--jobs', type=int, default=3)
args = parser.parse_args()
stage = args.gate.resolve() / 'source'
args.output = args.output.resolve()

def read_id(path):
    return dict(line.split('=', 1) for line in path.read_text().splitlines() if '=' in line)

def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + '\n')

def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()

identity = read_id(args.gate / 'identity')
pin = identity['upstream_commit']
port = identity['port_commit']
assert identity['parity_target'] == 'vanilla'
assert (stage / 'harness/borg.txt').read_bytes() == (stage / 'angband/src/borg/borg.txt').read_bytes()
assert subprocess.check_output(['git', 'rev-parse', 'HEAD:angband/lib'], cwd=stage, text=True).strip() == identity['upstream_data_tree']

args.output.mkdir()
cat = catalogue.catalogue()
cat['profiles']['vanilla-stock'] = {
    'settings': {'borg_cheat_death': False, 'borg_respawn_winners': False},
    'base': 'shipped',
}
suite = cat['suites']['classes-18']
arms = {'vanilla-c': 'c', 'vanilla-c-repeat': 'c', 'vanilla-rust': 'rust'}

build_paths = {}
build_manifests = {}
for impl in sorted(set(arms.values())):
    native = stage / 'build' / impl
    build = args.output / ('build-' + impl)
    build.mkdir()
    bid = read_id(native / 'BUILD_ID')
    assert all(bid[key] == value for key, value in identity.items())
    game = native / 'game'
    assert bid['binary_sha256'] == digest(game / 'angband')
    # The build directory holds the binary and stock data, as in Zoo's regular adapter.
    (build / 'game').symlink_to(game, target_is_directory=True)
    (build / 'borg.txt').symlink_to(stage / 'harness/borg.txt')
    manifest = {'kind': 'borg-rs', 'impl': impl, 'source_commit': port,
                'binary_sha256': bid['binary_sha256'], 'build_id': bid,
                'compiler': bid['cc'], 'rustc': bid.get('rustc'),
                'platform': f'{platform.system()} {platform.machine()}',
                'complete': True}
    write_json(build / 'build.json', manifest)
    build_paths[impl] = build
    build_manifests[impl] = manifest

for name, impl in arms.items():
    cat['specimens']['specimens'][name] = {
        'ref': port, 'kind': 'borg-rs', 'impl': impl, 'exact_turns': True,
        'depth_stream': True, 'verify_effective_settings': True,
    }
experiment = {'suites': ['classes-18'], 'specimens': list(arms), 'profiles': ['vanilla-stock']}
cells = catalogue.cells(experiment, cat)


def run(cell):
    try:
        record = borgrs.run_cell(cell, build_paths[arms[cell['specimen']]], args.output / 'work', cat, keep=True)
    except Exception as error:
        record = {**cell, 'outcome': 'harness_failure', 'error': repr(error), 'final': {}}
    return record


records = {}
with (args.output / 'cells.jsonl').open('w') as output, ThreadPoolExecutor(max_workers=args.jobs) as workers:
    # Interleave builds on the same seeds.
    ordered = sorted(cells, key=lambda cell: suite['seeds'].index(cell['seed']))
    for finished in as_completed(workers.submit(run, cell) for cell in ordered):
        record = finished.result()
        path = catalogue.cell_key(record)
        records[path] = record
        output.write(json.dumps(record, sort_keys=True) + '\n')
        output.flush()
        print(path, record['outcome'], record.get('final'), record.get('error'), flush=True)

loader = importlib.machinery.SourceFileLoader('borg_diff', str(stage / 'harness/diff'))
spec = importlib.util.spec_from_loader(loader.name, loader)
diff = importlib.util.module_from_spec(spec)
loader.exec_module(diff)
work = args.output / 'work'
report = {
    'zoo_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
    'identity': identity, 'suite': 'classes-18', 'cap': suite['cap'], 'boundary': 'exact',
    'binary_sha256': {impl: manifest['binary_sha256'] for impl, manifest in build_manifests.items()},
    'profile': cat['profiles']['vanilla-stock'], 'pairs': [],
}

def first_difference(a, b):
    with a.open('rb') as a_stream, b.open('rb') as b_stream:
        for number, (x, y) in enumerate(zip_longest(a_stream, b_stream), 1):
            if x != y:
                return {'line': number, 'c': None if x is None else x.decode(errors='replace').strip(),
                        'other': None if y is None else y.decode(errors='replace').strip()}
    return None

def receipt(cell_path):
    record = records[cell_path]
    directory = work / cell_path
    return {
        'outcome': record['outcome'], 'final': record['final'],
        'config_error': record.get('config_error'), 'error': record.get('error'),
        'sha256': {name: digest(directory / name) for name in ('keys.log', 'messages.log', 'state.log', 'user/borg.txt')
                   if (directory / name).is_file()},
    }

with (args.output / 'diff.log').open('w') as log, redirect_stdout(log):
    for seed in suite['seeds']:
        race, cls = catalogue.character(suite, seed)
        paths = {arm: catalogue.cell_key({'suite': 'classes-18', 'specimen': arm,
                                         'profile': 'vanilla-stock', 'seed': seed}) for arm in arms}
        c = paths['vanilla-c']
        row = {'seed': seed, 'race': race, 'class': cls, 'arms': {arm: receipt(path) for arm, path in paths.items()},
               'comparisons': {}}
        for arm in ('vanilla-c-repeat', 'vanilla-rust'):
            other = paths[arm]
            control, candidate = row['arms']['vanilla-c'], row['arms'][arm]
            valid = all(x['outcome'] in {'turn_cap', 'death', 'completion'} and not x['config_error']
                        for x in (control, candidate))
            matched = diff.compare_run(f'{arm}/{seed}', str(work / c), str(work / other))
            row['comparisons'][arm] = {
                'matched': valid and matched and control['sha256'].get('user/borg.txt') == candidate['sha256'].get('user/borg.txt'),
                'first_difference': {name: first_difference(work / c / name, work / other / name)
                                     for name in ('keys.log', 'messages.log', 'state.log')
                                     if (work / c / name).is_file() and (work / other / name).is_file()
                                     and control['sha256'][name] != candidate['sha256'][name]},
            }
        report['pairs'].append(row)
write_json(args.output / 'comparison.json', report)
print({arm: sum(row['comparisons'][arm]['matched'] for row in report['pairs'])
       for arm in ('vanilla-c-repeat', 'vanilla-rust')})
