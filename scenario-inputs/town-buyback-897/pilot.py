"""Replay the eight original town-buyback starts on the pinned #897 build."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import runpy
import subprocess
from urllib.request import urlopen
import sys

HERE = Path(__file__).resolve().parent
REPLAY = runpy.run_path(str(HERE.parent / 'later-inventory-paired' / 'run.py'))
SOURCE = 'e1ce74903424b381a5d49f08bb1416b036204fb7'
SLOT = 'town_partial_no_slot_cost'
GUARD = 'town_visit_no_buyback'
PRIEST = {
    'id': 'priest9', 'race': 'Half-Elf', 'race_idx': 1, 'class': 'Priest', 'class_idx': 3,
    'depth': 1, 'level': 9, 'turn': 532580, 'gold': 51, 'seed': 1, 'turn_budget': 90000,
    'cemetery': '4eab5a10d3acf23358feb7f4b4a3bb601d5c069c',
    'file': 'incidents/2026-12-01-watch-half-elf-priest-weight-cleanup-532580/Borg261201003013.save',
    'save_sha256': '71a09c353ed6f0803e3561179f5638c92fd789919157fd174bdce97c9892fd23',
}


def run_arm(source, output, case, arm, saved, env):
    enabled = int(arm == 'ship')
    study = {'parameter': SLOT, 'ship': enabled, 'turn_budget': 6000}
    cell_env = dict(env)
    if not enabled:
        cell_env['PBORG_SET'] = f'borg_param_{SLOT}=0;borg_param_{GUARD}=0'
    case_dir = output/arm/case['id']
    case_dir.mkdir(parents=True)
    # The shared runner preserves the supplied environment for its shipped arm.
    result = REPLAY['run_cell'](source, output/arm, case, 'ship', saved, case['gold'], study, cell_env)
    trace = case_dir/'ship'/'run'
    result.update(arm=arm, trace=str(trace.relative_to(output)))
    if 'error' not in result:
        params = REPLAY['REPLAY']['read_json'](trace/'params-core.json')
        guard = next((p['value'] for p in params if p['name']==GUARD), None)
        if guard != enabled:
            result['error'] = 'native buy-back guard differs'
        else:
            result['settings'] = {SLOT: result['setting'], GUARD: guard}
    return result


def main():
    source, output = (Path(arg).resolve() for arg in sys.argv[1:])
    if subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=source, text=True).strip() != SOURCE:
        raise ValueError('wrong specimen checkout')
    output.mkdir()
    cohort = json.loads((HERE.parent/'later-inventory-888'/'cohort.json').read_text())
    cases = [PRIEST]
    for case in cohort['cases']:
        cases.append({**case, 'cemetery': cohort['cemetery'],
                      'file': f'characters/saves/{case["save_sha256"]}.save.gz'})
    env = REPLAY['REPLAY']['build_environment'](source, output)
    env.update(RUN_TIMEOUT_SECONDS='900', STALL_TIMEOUT_SECONDS='120')
    failures = []
    with (output/'cells.jsonl').open('x') as ledger, ThreadPoolExecutor(max_workers=2) as pool:
        futures = {}
        for case in cases:
            saved = output/f'{case["id"]}.save'
            if case is PRIEST:
                url = f'https://raw.githubusercontent.com/diegoami/borg-cemetery/{case["cemetery"]}/{case["file"]}'
                with urlopen(url, timeout=30) as reply:
                    saved.write_bytes(reply.read())
                if REPLAY['REPLAY']['digest'](saved)!=case['save_sha256']:
                    raise ValueError('wrong original Priest save hash')
            else:
                REPLAY['download'](case, saved)
            for arm in ('off','ship'):
                job = pool.submit(run_arm, source, output, case, arm, saved, env)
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
