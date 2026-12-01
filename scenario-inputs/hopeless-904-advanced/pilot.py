"""Measure the #904 escape policy from original higher-level dungeon saves."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import runpy
import subprocess

HERE = Path(__file__).resolve().parent
RUNNER = runpy.run_path(str(HERE.parent/'later-inventory-paired'/'run.py'))
NATIVE = RUNNER['REPLAY']
FIGHT = 'hopeless_fight'
HORDE = 'hopeless_min_attackers'
ARMS = {
    'ship': {},
    'hopeless': {FIGHT: 1},
    'race-only': {FIGHT: 1, HORDE: 100},
}


def replay(source, output, case, cap, saved, gold, arm, env):
    overrides = ARMS[arm]
    expected = overrides.get(FIGHT, 0)
    cell_env = dict(env)
    if overrides:
        cell_env['PBORG_SET'] = ';'.join(f'borg_param_{key}={value}' for key,value in overrides.items())
    case_dir = output/arm/case['id']
    case_dir.mkdir(parents=True)
    # The shared runner preserves the supplied environment for its shipped arm.
    result = RUNNER['run_cell'](source, output/arm, case, 'ship', saved, gold,
                                {'parameter': FIGHT, 'ship': expected, 'turn_budget': cap}, cell_env)
    trace = case_dir/'ship'/'run'
    result.update(arm=arm, trace=str(trace.relative_to(output)))
    if 'error' not in result:
        params = NATIVE['read_json'](trace/'params-core.json')
        result['hopeless_settings'] = {row['name']:row['value'] for row in params
                                       if row['name'] in (FIGHT,HORDE)}
        if any(result['hopeless_settings'].get(k)!=v for k,v in overrides.items()):
            result['error'] = 'observed native overrides differ'
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('shard', type=int, choices=(0,1))
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    study = NATIVE['read_json'](HERE/'cohort.json')
    if subprocess.check_output(['git','rev-parse','HEAD'], cwd=source, text=True).strip()!=study['source']:
        raise ValueError('wrong specimen checkout')
    output.mkdir()
    env = NATIVE['build_environment'](source, output)
    env.update(RUN_TIMEOUT_SECONDS='1050', STALL_TIMEOUT_SECONDS='120')
    failures = []
    with (output/'cells.jsonl').open('x') as ledger, ThreadPoolExecutor(max_workers=2) as pool:
        futures = {}
        for case in study['cases'][args.shard::2]:
            saved = output/f'{case["id"]}.save'
            gold = RUNNER['download'](case, saved)
            for arm in ARMS:
                job = pool.submit(replay, source, output, case, study['turn_budget'], saved, gold, arm, env)
                futures[job] = case,arm
        for future in as_completed(futures):
            case, arm = futures[future]
            try:
                result = future.result()
            except (OSError, ValueError, KeyError) as error:
                result = {'case':case,'arm':arm,'error':str(error)}
            ledger.write(json.dumps(result)+'\n')
            ledger.flush()
            if 'error' in result:
                failures.append(f'{case["id"]}/{arm}')
            print(case['id'], arm, result.get('error', (result.get('process') or {}).get('status')), flush=True)
    if failures:
        raise SystemExit(f'Unqualified cells: {", ".join(failures)}')


if __name__ == '__main__':
    main()
