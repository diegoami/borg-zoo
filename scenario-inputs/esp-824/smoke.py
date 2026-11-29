import hashlib
import itertools
import json
import os
from pathlib import Path
import subprocess

root = Path(__file__).resolve().parent
plan = json.loads((root / 'plan.json').read_text())
smoke = plan['smoke']
env = {k: v for k, v in os.environ.items()
       if not k.startswith(('BORG_', 'PBORG_', 'BORGH_', 'ANGBAND_'))}
env.update(BORG_IMPL='rust', TZ='UTC', RUN_TIMEOUT_SECONDS='120')
roots = {}
engine_digest = '5c74bf92c62fbc9275d620de7f9452fc1993874f90a149b567037a94b203862b'
for arm in plan['arms'].values():
    pin = arm['source']
    if pin in roots:
        continue
    source = root / pin[:8]
    assert subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=source, text=True).strip() == pin
    assert not subprocess.check_output(['git', 'status', '--porcelain'], cwd=source, text=True).strip()
    engine = subprocess.check_output(['git', 'ls-tree', '-r', 'HEAD', '--',
                                       'engine/angband', 'engine/patches', 'engine/frontend',
                                       'engine/UPSTREAM'], cwd=source)
    assert hashlib.sha256(engine).hexdigest() == engine_digest
    subprocess.run(['harness/build.sh'], cwd=source, env=env, check=True)
    roots[pin] = source

valid = 0
with (root / 'smoke-cells.jsonl').open('x') as cells:
    for name, depth, seed, arm_name in itertools.product(plan['records'], smoke['depths'], smoke['seeds'], plan['arms']):
        record, arm = plan['records'][name], plan['arms'][arm_name]
        source, fixture = roots[arm['source']], root / record['record']
        assert hashlib.sha256(fixture.read_bytes()).hexdigest() == record['sha256']
        out = root / 'smoke' / name.lower() / str(depth) / str(seed) / arm_name
        run_env = {**env}
        if arm_name == 'cguess':
            run_env['PBORG_SET'] = 'borg_param_update_miss_wall_guess=0'
        args = ['harness/run.sh', str(out), str(seed), str(record['race']), str(record['class']),
                str(smoke['cap']), f'exact,menu,start-depth={depth}', '--', '-start-build', str(fixture)]
        status = subprocess.run(args, cwd=source, env=run_env, check=False).returncode
        result = {'record': name, 'depth': depth, 'seed': seed, 'arm': arm_name, 'source': arm['source'], 'exit': status}
        summary = out / 'summary.json'
        try:
            actual = json.loads(summary.read_text())
            result['summary'] = {key: actual.get(key) for key in ('synthetic', 'loaded', 'start_build_sha256',
                                  'initial_cave_depth', 'dungeon_mode', 'game_turns', 'clevel', 'max_depth',
                                  'stop_reason', 'dead', 'death_cause')}
            receipt = json.loads((out / 'params-core.json').read_text())
            values = [entry['value'] for entry in receipt if entry['name'] == 'update_miss_wall_guess']
            if len(values) != 1:
                raise ValueError('expected one resolved update_miss_wall_guess value')
            value = values[0]
            result['effective_miss_wall_guess'] = value
            messages = (out / 'messages.log').read_text(errors='replace')
            result['message_counts'] = {phrase: messages.count(phrase) for phrase in
                ('a miss, not a wall (#929)', 'Perhaps wall near targetted location', 'Guessing wall')}
            result['identity_ok'] = (
                not status and actual.get('synthetic') is True and actual.get('loaded') is False
                and actual.get('start_build_sha256') == record['sha256']
                and actual.get('initial_cave_depth') == depth and actual.get('dungeon_mode') == 'one_way'
                and actual.get('seed') == seed and actual.get('race_idx') == record['race']
                and actual.get('class_idx') == record['class'] and value == arm['miss_wall_guess'])
        except (OSError, KeyError, ValueError) as error:
            result['error'] = str(error)
        if result.get('identity_ok'):
            valid += 1
        cells.write(json.dumps(result) + '\n')
        cells.flush()
        os.fsync(cells.fileno())
print(f'{valid}/{smoke["cells"]} attempts passed start and settings checks', flush=True)
raise SystemExit(valid != smoke['cells'])
