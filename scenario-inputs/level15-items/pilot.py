"""Play the issue-supplied synthetic starts and retain one receipt per attempt."""
import argparse
from collections import Counter
import hashlib
from itertools import product
import json
import os
from pathlib import Path
import re
import subprocess

import yaml

INPUTS = Path(__file__).resolve().parent
ACTIONS = {
    'dragon_breath': r"aiming.*dragon.s breath",
    'dispel_undead': r"reading.*dispel undead",
    'second_sight': r"eating.*second sight",
    'emergency': r"eating.*emergency",
    'restoration': r"zapping.*restoration",
    'staff': r"using.*staff.*cure light wounds",
    'confusion_cure': r"fixing confusion",
    'confused_no_walk': r"confused: no walk to the stairs",
}


def digest(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def read_json(path):
    return json.loads(path.read_text())


def read_attempt(out, row, expected, cap):
    summary = read_json(out / 'summary.json')
    process = read_json(out / 'process.json')
    row['terminal'] = {key: summary.get(key) for key in (
        'stop_reason', 'game_turns', 'dead', 'death_cause', 'clevel', 'max_depth',
    )}
    row['binary_sha256'] = process.get('executable_sha256_before')
    row['play_sha256'] = digest(out / 'keys.log')
    values = {key: [] for key in expected}
    for entry in read_json(out / 'params-core.json'):
        if entry['name'] in values:
            values[entry['name']].append(entry['value'])
    row['resolved'] = values
    if (process.get('status') != 'success' or process.get('timed_out') is not False
            or not row['binary_sha256']
            or process.get('executable_sha256_after') != row['binary_sha256']):
        raise ValueError('invalid native process receipt')
    if any(type(summary.get(key)) is not type(value) or summary[key] != value
           for key, value in row['expected_start'].items()):
        raise ValueError('native start does not match the requested record')
    if any(values[key] != [value] for key, value in expected.items()):
        raise ValueError('native settings disagree with the requested arm')
    reason, dead, turns = (summary[key] for key in ('stop_reason', 'dead', 'game_turns'))
    if dead is True and reason == 'death':
        row['outcome'] = 'death'
    elif dead is False and reason == 'turns' and turns >= cap:
        row['outcome'] = 'cap'
    elif dead is False and reason not in ('death', 'turns'):
        row['outcome'] = 'stopped'
    else:
        raise ValueError('native summary does not establish a terminal outcome')
    messages = (out / 'messages.log').read_text(errors='replace')
    row['message_counts'] = {
        key: len(re.findall(pattern, messages, re.IGNORECASE)) for key, pattern in ACTIONS.items()
    }
    row['verified'] = True


def write_readout(rows, arms, out):
    base = {(r['character'], r['depth'], r['seed']): r for r in rows if r['arm'] == 'on'}
    table = [
        '| Arm | Verified | Death | Cap | Stopped | Identical keys vs on | Rescued vs on | Newly killed vs on |',
        '| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |',
    ]
    for arm in arms:
        group = [row for row in rows if row['arm'] == arm]
        counts = Counter(r.get('outcome') for r in group)
        pairs = [(base[r['character'], r['depth'], r['seed']], r) for r in group]
        compared = [(a, b) for a, b in pairs if a['verified'] and b['verified']]
        standard = [(a, b) for a, b in compared if {a['outcome'], b['outcome']} <= {'death', 'cap'}]
        identical = sum(a['play_sha256'] == b['play_sha256'] for a, b in compared)
        rescued = sum(a['outcome'] == 'death' and b['outcome'] == 'cap' for a, b in standard)
        newly_killed = sum(a['outcome'] == 'cap' and b['outcome'] == 'death' for a, b in standard)
        table.append(f'| {arm} | {sum(r["verified"] for r in group)}/{len(group)} | {counts["death"]} | {counts["cap"]} '
                     f'| {counts["stopped"]} | {identical} | {rescued} | {newly_killed} |')
    report = '\n'.join(table) + '\n'
    (out / 'readout.md').write_text(report)
    if summary := os.environ.get('GITHUB_STEP_SUMMARY'):
        with Path(summary).open('a') as handle:
            handle.write(report)
    print(report, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('issue', type=int)
    parser.add_argument('source', type=Path)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    configuration = yaml.safe_load((INPUTS / 'studies.yaml').read_text())
    pin, cap = configuration['source'], configuration['cap']
    study = configuration['studies'][args.issue]
    source, out = args.source.resolve(), args.out.resolve()
    out.mkdir(parents=True)
    if subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=source, text=True).strip() != pin:
        raise SystemExit('source checkout differs from the study pin')
    if subprocess.check_output(['git', 'status', '--porcelain'], cwd=source, text=True).strip():
        raise SystemExit('source checkout has modified files')
    for record in configuration['records'].values():
        if digest(INPUTS / record['file']) != record['sha256']:
            raise SystemExit('character record differs from the verified fixture')
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(('BORG_', 'PBORG_', 'BORGH_', 'ANGBAND_'))}
    env.update(BORG_IMPL='rust', TZ='UTC', RUN_TIMEOUT_SECONDS='125', STALL_TIMEOUT_SECONDS='60')
    with (out / 'build.log').open('w') as log:
        subprocess.run(['harness/build.sh'], cwd=source, env=env, stdout=log,
                       stderr=subprocess.STDOUT, check=True)

    rows = []
    with (out / 'cells.jsonl').open('x') as journal:
        for (name, record), depth, seed, (arm, disable) in product(
                configuration['records'].items(), study['depths'], study['seeds'], study['arms'].items()):
            target = out / f'{name}-dl{depth}-{seed}-{arm}'
            expected = {param: int(label not in disable) for label, param in study['params'].items()}
            settings = ';'.join(f'borg_param_{param}={value}' for param, value in expected.items())
            start = dict(synthetic=True, loaded=False, dungeon_mode='one_way',
                         start_build_sha256=record['sha256'], initial_cave_depth=depth,
                         seed=seed, race_idx=record['race'], class_idx=record['cls'],
                         initial_clevel=configuration['level'])
            row = dict(issue=args.issue, character=name, depth=depth, seed=seed, arm=arm,
                       pin=pin, expected_start=start, expected_settings=expected, verified=False)
            result = subprocess.run([
                'harness/run.sh', str(target), str(seed), str(record['race']), str(record['cls']),
                str(cap), f'exact,menu,start-depth={depth}', '--', '-start-build',
                str(INPUTS / record['file']),
            ], cwd=source, env={**env, 'PBORG_SET': settings}, check=False)
            row['exit'] = result.returncode
            try:
                if result.returncode:
                    raise ValueError('native harness failed; see process and stderr receipts')
                read_attempt(target, row, expected, cap)
            except (OSError, KeyError, TypeError, ValueError) as error:
                row['error'] = str(error)
            rows.append(row)
            journal.write(json.dumps(row) + '\n')
            journal.flush()
            os.fsync(journal.fileno())
            print(f'{target.name}: {row.get("error") or row["outcome"]}', flush=True)
    write_readout(rows, study['arms'], out)
    return int(not all(row['verified'] for row in rows)
               or len({row.get('binary_sha256') for row in rows}) != 1)


if __name__ == '__main__':
    raise SystemExit(main())
