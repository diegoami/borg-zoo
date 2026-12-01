"""Separate group cuts and spare books on original #909 saves."""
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
SOURCE = 'c69c8ca7ee71dd4136e21c7b70f190901941ae92'
EXPECTED = {'junk_shed_unvalued': 1, 'junk_shed_group': 1, 'junk_spare_books': 1}
ARMS = {
    'ship': {},
    'off': {'junk_shed_group': 0, 'junk_spare_books': 0},
    'group-only': {'junk_spare_books': 0},
    'books-only': {'junk_shed_group': 0},
}
MAGE = {
    'id': 'mage18', 'race': 'Gnome', 'race_idx': 4, 'class': 'Mage', 'class_idx': 1,
    'depth': 12, 'level': 18, 'turn': 2706814, 'gold': 1731, 'seed': 1,
    'cemetery': 'f3b5ed80b890aa74d15686e2820caa5075eba4ef',
    'file': 'incidents/2026-12-01-watch-gnome-mage-snaga-2710105/Borg261201093957-predeath.save',
    'save_sha256': '0c1f661d6780644d299fcb38ac8dc859a4098cfdb84f2d32a8efe3263392ce1a',
}


def run_arm(source, output, case, arm, saved, env, overrides):
    case_dir = output/arm/case['id']
    case_dir.mkdir(parents=True)
    expected = {**EXPECTED, **overrides}
    study = {'parameter': 'junk_shed_group', 'ship': expected['junk_shed_group'], 'turn_budget': 90000}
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
    cases = [MAGE, BUYBACK['PRIEST']]
    env = NATIVE['build_environment'](source, output)
    env.update(RUN_TIMEOUT_SECONDS='900', STALL_TIMEOUT_SECONDS='120')
    failures = []
    with (output/'cells.jsonl').open('x') as ledger, ThreadPoolExecutor(max_workers=2) as pool:
        futures = {}
        for case in cases:
            saved = output/f'{case["id"]}.save'
            url = f'https://raw.githubusercontent.com/diegoami/borg-cemetery/{case["cemetery"]}/{case["file"]}'
            with urlopen(url, timeout=30) as reply:
                saved.write_bytes(reply.read())
            if NATIVE['digest'](saved) != case['save_sha256']:
                raise ValueError(f'wrong original save hash for {case["id"]}')
            for arm, overrides in ARMS.items():
                job = pool.submit(run_arm, source, output, case, arm, saved, env, overrides)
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
