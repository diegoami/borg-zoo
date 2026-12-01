"""Measure the #917 Recall-wait rule from original higher-level dungeon saves."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import runpy
import subprocess

HERE = Path(__file__).resolve().parent
RUNNER = runpy.run_path(str(HERE.parent/'later-inventory-paired'/'run.py'))
NATIVE = RUNNER['REPLAY']
WAIT = 'caution_recall_horde_wait'
CONDITIONS = {'caution_recall_horde_count':7, 'caution_recall_horde_radius':3,
              'caution_recall_horde_area_hits':2}
ARMS = {'ship': {}, 'off': {WAIT:0}}


def replay(source, output, case, cap, saved, gold, arm, env):
    overrides = ARMS[arm]
    expected = overrides.get(WAIT, 1)
    cell_env = dict(env)
    if overrides:
        cell_env['PBORG_SET'] = ';'.join(f'borg_param_{key}={value}' for key,value in overrides.items())
    case_dir = output/arm/case['id']
    case_dir.mkdir(parents=True)
    # The shared runner preserves the supplied environment for its shipped arm.
    result = RUNNER['run_cell'](source, output/arm, case, 'ship', saved, gold,
                                {'parameter': WAIT, 'ship': expected, 'turn_budget': cap}, cell_env)
    trace = case_dir/'ship'/'run'
    result.update(arm=arm, trace=str(trace.relative_to(output)))
    if 'error' not in result:
        params = NATIVE['read_json'](trace/'params-core.json')
        result['horde_wait_settings'] = {row['name']:row['value'] for row in params
                                       if row['name'] in (*CONDITIONS,WAIT)}
        if any(result['horde_wait_settings'].get(k)!=v for k,v in {**CONDITIONS,WAIT:expected}.items()):
            result['error'] = 'observed native overrides differ'
    if 'BORG_WORLD' in env and 'error' not in result:
        config = dict(line.split('=', 1) for line in (trace/'config.txt').read_text().splitlines()
                      if '=' in line)
        world = Path(env['BORG_WORLD'])
        result['world'] = {key: config.get(key) for key in
                           ('borg_world', 'borg_world_sha256', 'borg_world_data_sha256')}
        if (result['world']['borg_world'] != world.stem
                or result['world']['borg_world_sha256'] != NATIVE['digest'](world)
                or not result['world']['borg_world_data_sha256']):
            result['error'] = 'observed native world differs'
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('shard', type=int, choices=(0,1))
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--world', type=Path)
    parser.add_argument('--world-sha256')
    parser.add_argument('--minimum-depth', type=int, default=0)
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    study = NATIVE['read_json'](HERE/'cohort.json')
    if subprocess.check_output(['git','rev-parse','HEAD'], cwd=source, text=True).strip()!=study['source']:
        raise ValueError('wrong specimen checkout')
    if (args.world is None) != (args.world_sha256 is None):
        parser.error('--world and --world-sha256 must be supplied together')
    world = args.world.resolve() if args.world is not None else None
    if world is not None and NATIVE['digest'](world) != args.world_sha256:
        raise ValueError('world config differs from the requested hash')
    cases = [case for case in study['cases'] if case['depth'] >= args.minimum_depth]
    if not cases:
        raise ValueError('no original starts meet the depth limit')
    output.mkdir()
    env = NATIVE['build_environment'](source, output)
    env.update(RUN_TIMEOUT_SECONDS='1050', STALL_TIMEOUT_SECONDS='120')
    if world is not None:
        env['BORG_WORLD'] = str(world)
    failures = []
    with (output/'cells.jsonl').open('x') as ledger, ThreadPoolExecutor(max_workers=2) as pool:
        futures = {}
        for case in cases[args.shard::2]:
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
