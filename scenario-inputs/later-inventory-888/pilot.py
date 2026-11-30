"""Measure the first town visit from each original later-game save in #888."""
import argparse
import gzip
import json
from pathlib import Path
import runpy
import subprocess

from zoo import town

HERE = Path(__file__).resolve().parent
REPLAY = runpy.run_path(str(HERE.parent / 'phase-876-town' / 'pilot.py'))


def revision(path):
    return subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=path, text=True).strip()


def run_case(source, donor, output, case, cap, env):
    root = output / case['id']
    root.mkdir()
    out = root / 'run'
    sha = case['save_sha256']
    saved = root / 'original.save'
    saved.write_bytes(gzip.decompress((donor / 'characters' / 'saves' / f'{sha}.save.gz').read_bytes()))
    if REPLAY['digest'](saved) != sha:
        raise ValueError('native save hash differs')

    status = subprocess.run(
        ['harness/run.sh', str(out), str(case['seed']), str(case['race_idx']), str(case['class_idx']),
         str(case['turn'] + cap), 'exact,menu,keep-load-rng', '--', '-load', str(saved)],
        cwd=source, env={**env, 'BORG_TOWN_STATE': str(out / 'town-state.jsonl'),
                        'BORG_TOWN_PLAN_RECORD': str(out / 'town-plan.jsonl')},
    ).returncode
    result = {'case': case, 'exit_code': status}
    process_path = out / 'process.json'
    if process_path.exists():
        result['process'] = REPLAY['read_json'](process_path)
    summary_path = out / 'summary.json'
    if summary_path.exists():
        result['summary'] = REPLAY['read_json'](summary_path)
    accepted_stop = status == 0 or result.get('process', {}).get('status') in ('stall', 'timeout')
    if not accepted_stop:
        return {**result, 'error': 'harness did not complete or report a bounded stall/timeout'}

    config = dict(line.split('=', 1) for line in (out / 'config.txt').read_text().splitlines() if '=' in line)
    frames = list(REPLAY['NATIVE']['states'](out / 'state.log'))
    observations = REPLAY['NATIVE']['jsonl'](out / 'town-state.jsonl')
    if not frames or not observations or config.get('save_sha256') != sha:
        return {**result, 'error': 'missing native open state, shop observation, or save receipt'}
    expected = tuple(case[key] for key in ('turn', 'depth', 'level', 'gold'))
    opening = tuple(frames[0][key] for key in ('turn', 'depth', 'level', 'gold'))
    observed = tuple(observations[0][key] for key in ('turn', 'depth', 'level', 'gold'))
    identity = observations[0]['race'], observations[0]['class']
    if opening != expected or observed != expected or identity != (case['race_idx'], case['class_idx']):
        return {**result, 'error': 'native opening state differs from the original catalogue'}
    if not any(wares for _, wares in observations[0]['shops']):
        return {**result, 'error': 'native opening stock is unavailable'}
    town.collect(out)
    departure = next((frame for frame in frames if frame['depth'] > 0), None)
    cutoff = departure['turn'] if departure else float('inf')
    purchases = REPLAY['NATIVE']['jsonl'](out / 'town-transactions.jsonl')
    return {**result, 'opening_town': observations[0], 'first_departure': departure,
            'last_town_observation': next(row for row in reversed(observations) if row['turn'] < cutoff),
            'last_state': frames[-1],
            'purchases_before_departure': [row for row in purchases if case['turn'] <= row['game_turn'] < cutoff]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('source', 'donor', 'output'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    source, donor, output = (getattr(args, name).resolve() for name in ('source', 'donor', 'output'))
    cohort = REPLAY['read_json'](HERE / 'cohort.json')
    if revision(source) != cohort['track_p'] or revision(donor) != cohort['cemetery']:
        raise ValueError('checkout differs from the pinned cohort')
    output.mkdir()
    env = REPLAY['build_environment'](source, output)
    failed = []
    with (output / 'cells.jsonl').open('x') as ledger:
        for case in cohort['cases']:
            try:
                row = run_case(source, donor, output, case, cohort['turn_budget'], env)
            except (OSError, ValueError, KeyError) as error:
                row = {'case': case, 'error': str(error)}
            ledger.write(json.dumps(row) + '\n')
            ledger.flush()
            if 'error' in row:
                failed.append(case['id'])
            print(case['id'], row.get('error', row.get('process', {}).get('status')), flush=True)
    if failed:
        raise SystemExit(f'Unqualified native starts: {", ".join(failed)}')


if __name__ == '__main__':
    main()
