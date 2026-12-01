"""Measure the #895 settings on original saves with more inventory pressure."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import runpy
import subprocess
import sys
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent
BUYBACK = runpy.run_path(str(HERE.parent/'town-buyback-897'/'pilot.py'))
RUNNER = BUYBACK['REPLAY']
NATIVE = RUNNER['REPLAY']
SOURCE = '6934e683ba8b5c4b621f2e6bf238d5db13142f5b'
EXPECTED = {'town_carry_speed_percent': 10, 'junk_slow_shed_percent': 100,
            'town_carry_loot_room': 50, 'junk_slow_shed_slack': 40, 'flow_take_carry_cost': 1}
ARMS = ('ship', 'off', 'pair', 'room0', 'slack0', 'slack20')


def run_arm(source, output, case, arm, saved, env, overrides):
    case_dir = output/arm/case['id']
    case_dir.mkdir(parents=True)
    expected = {**EXPECTED, **overrides}
    study = {'parameter': 'town_carry_loot_room', 'ship': expected['town_carry_loot_room'], 'turn_budget': 30000}
    cell_env = dict(env)
    if overrides:
        cell_env['PBORG_SET'] = ';'.join(f'borg_param_{key}={value}' for key,value in overrides.items())
    # The shared runner preserves the supplied environment in its shipped arm.
    result = RUNNER['run_cell'](source, output/arm, case, 'ship', saved, case['gold'], study, cell_env)
    trace = case_dir/'ship'/'run'
    result.update(arm=arm, trace=str(trace.relative_to(output)))
    if 'error' not in result:
        params = NATIVE['read_json'](trace/'params-core.json')
        result['settings'] = {p['name']:p['value'] for p in params if p['name'] in expected}
        if result['settings']!=expected:
            result['error'] = 'observed native calibration values differ'
    return result


def main():
    source, output = (Path(arg).resolve() for arg in sys.argv[1:])
    if subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=source, text=True).strip() != SOURCE:
        raise ValueError('wrong specimen checkout')
    output.mkdir()
    cohort = NATIVE['read_json'](HERE.parent/'later-inventory-888'/'cohort.json')
    profiles = NATIVE['read_json'](HERE.parents[1]/'catalogue'/'profiles.json')['profiles']
    overrides = {arm:{k.removeprefix('borg_param_'):v for k,v in
                     profiles[f'reborn-carry-shed-1666-pilot-{arm}']['settings'].items()
                     if k.startswith('borg_param_')} for arm in ARMS}
    priest = BUYBACK['PRIEST']
    cases = [priest]
    for case in cohort['cases']:
        if case['id'] in ('warrior29','mage37'):
            cases.append({**case,'cemetery':cohort['cemetery'],
                          'file':f'characters/saves/{case["save_sha256"]}.save.gz'})
    env = NATIVE['build_environment'](source, output)
    env.update(RUN_TIMEOUT_SECONDS='900', STALL_TIMEOUT_SECONDS='120')
    failures = []
    with (output/'cells.jsonl').open('x') as ledger, ThreadPoolExecutor(max_workers=2) as pool:
        futures = {}
        for case in cases:
            saved = output/f'{case["id"]}.save'
            if case is priest:
                url = f'https://raw.githubusercontent.com/diegoami/borg-cemetery/{case["cemetery"]}/{case["file"]}'
                with urlopen(url, timeout=30) as reply:
                    saved.write_bytes(reply.read())
                if NATIVE['digest'](saved)!=case['save_sha256']:
                    raise ValueError('wrong original Priest save hash')
            else:
                RUNNER['download'](case, saved)
            for arm in ARMS:
                job = pool.submit(run_arm, source, output, case, arm, saved, env, overrides[arm])
                futures[job] = case, arm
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
