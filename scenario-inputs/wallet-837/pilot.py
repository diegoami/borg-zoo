"""Run the bounded first-departure shopping qualification."""

import hashlib
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

from zoo import town

BIRTH_GOLD = re.compile(r'(?m)^player:start-gold:(\d+)$')
STATE = re.compile(
    r'^(?P<turn>\d+) \d+,\d+ d(?P<depth>\d+)/\d+ .+?\bau(?P<gold>\d+)\b'
    r'.+?\blv(?P<level>\d+)\b.+?\bp(?P<pack>[0-9a-f]+) e(?P<equip>[0-9a-f]+)\b'
)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def states(path):
    for line in path.read_text().splitlines():
        match = STATE.match(line)
        if match:
            row = match.groupdict()
            yield {**row, **{k: int(row[k]) for k in ('turn', 'depth', 'gold', 'level')}}


def run(source, plan, out, seed, env, extra=(), flags='exact,menu'):
    out.parent.mkdir(parents=True, exist_ok=True)
    args = ['harness/run.sh', str(out), str(seed), str(plan['race']), str(plan['class']),
            str(plan['cap']), flags, '--', *extra]
    with out.with_suffix('.log').open('x') as log:
        return subprocess.run(args, cwd=source, env=env, stdout=log, stderr=subprocess.STDOUT).returncode


def make_data(lib, root, text, gross):
    for name in ('gamedata', 'customize', 'help', 'screens'):
        shutil.copytree(lib / name, root / name)
    constants = root / 'gamedata/constants.txt'
    constants.write_text(BIRTH_GOLD.sub(f'player:start-gold:{gross}', text))
    return digest(constants)


def observation(out, plan, seed, wallet, target):
    game = json.loads((out / 'summary.json').read_text())
    identity = (game['seed'], game['race_idx'], game['class_idx'])
    if identity != (seed, plan['race'], plan['class']) or game['loaded']:
        raise ValueError('start identity differs')
    params = json.loads((out / 'params-core.json').read_text())
    effective = {row['name']: row.get('class_values', {}).get('warrior', {}).get('value', row['value'])
                 for row in params}
    expected = {**plan.get('common_settings', {}), plan['target']: target}
    for key, value in expected.items():
        if effective.get(key) != value:
            raise ValueError(f'expected {key}={value}, got {effective.get(key)}')
    frames = list(states(out / 'state.log'))
    if not frames or (frames[0]['depth'], frames[0]['level'], frames[0]['gold']) != (0, plan['level'], wallet):
        raise ValueError('first engine state does not match town, CL and wallet')
    snapshots = jsonl(out / 'town-state.jsonl')
    if not snapshots or snapshots[0]['gold'] != wallet:
        raise ValueError('opening town receipt is missing or differs from the wallet')
    shops = snapshots[0]['shops']
    if not any(wares for _, wares in shops):
        raise ValueError('opening town receipt has no store stock')
    activity = town.collect(out)
    purchases = jsonl(out / 'town-transactions.jsonl')
    departing = next((row for row in frames if row['depth'] > 0), None)
    last_town = snapshots[-1]
    return {'opening_kit': [frames[0]['pack'], frames[0]['equip']],
            'opening_stock_sha256': hashlib.sha256(json.dumps(shops, separators=(',', ':')).encode()).hexdigest(),
            'effective_target': target, 'outcome': game['stop_reason'],
            'purchases': purchases, 'gold_spent': activity['gold_spent'],
            'departure': departing,
            'last_observed_town_kit': {k: last_town[k] for k in ('turn', 'gold', 'pack', 'equip')}}


def main(source, output, definition):
    plan = yaml.safe_load(definition.read_text())
    sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=source, text=True).strip()
    if sha != plan['source']:
        raise ValueError(f'wrong source checkout {sha}')
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('BORG_', 'PBORG_', 'BORGH_', 'ANGBAND_'))}
    env.update(BORG_IMPL='rust', TZ='UTC', RUN_TIMEOUT_SECONDS='90', STALL_TIMEOUT_SECONDS='30')
    output.mkdir()
    with (output / 'build.log').open('x') as log:
        subprocess.run(['harness/build.sh'], cwd=source, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
    lib = source / 'build/rust/game/lib'
    constants = (lib / 'gamedata/constants.txt').read_text()
    start_gold, = BIRTH_GOLD.findall(constants)
    calibration = {}
    for seed in plan['seeds']:
        out = output / 'calibration' / str(seed)
        status = run(source, plan, out, seed, env, flags='exact,menu,key-limit=1')
        if status:
            raise RuntimeError(f'wallet calibration failed for seed {seed}: {status}')
        opening = next(states(out / 'state.log'))
        calibration[seed] = int(start_gold) - opening['gold']

    results = []
    with (output / 'cells.jsonl').open('x') as journal:
        for seed, wallet in itertools.product(plan['seeds'], plan['wallets']):
            gross = wallet + calibration[seed]
            world = output / 'data' / str(seed) / str(wallet)
            constants_hash = make_data(lib, world, constants, gross)
            for arm, target in plan['arms'].items():
                out = output / 'cells' / str(seed) / str(wallet) / arm
                cell_env = {**env, 'BORGH_DATA_ROOT': str(world), 'BORG_TOWN_STATE': str(out / 'town-state.jsonl')}
                overrides = {**plan.get('common_settings', {})}
                if arm != 'shipped':
                    overrides[f'{plan["target"]}__warrior'] = target
                if overrides:
                    cell_env['PBORG_SET'] = ';'.join(f'borg_param_{key}={value}' for key, value in overrides.items())
                status = run(source, plan, out, seed, cell_env, extra=['-depth', '1'])
                row = {'seed': seed, 'wallet': wallet, 'arm': arm, 'gross_start_gold': gross,
                       'constants_sha256': constants_hash, 'status': status}
                try:
                    row.update(observation(out, plan, seed, wallet, target))
                except (OSError, ValueError, KeyError) as exc:
                    row['error'] = str(exc)
                results.append(row)
                journal.write(json.dumps(row) + '\n')
                journal.flush()
                print(seed, wallet, arm, row.get('outcome') or row.get('error'), flush=True)

    problems = [row for row in results if row['status'] or 'error' in row]
    for seed in plan['seeds']:
        passing = [row for row in results if row['seed'] == seed and 'opening_stock_sha256' in row]
        if (len(passing) != len(plan['wallets']) * len(plan['arms'])
                or len({row['opening_stock_sha256'] for row in passing}) != 1
                or len({tuple(row['opening_kit']) for row in passing}) != 1):
            problems.append({'seed': seed, 'error': 'opening kit or store stock could not be matched'})
    (output / 'gate.json').write_text(json.dumps({'cells': len(results), 'problems': problems}, indent=2) + '\n')
    return bool(problems)


if __name__ == '__main__':
    source_dir, output_dir = (Path(arg).resolve() for arg in sys.argv[1:3])
    definition = Path(sys.argv[3]) if len(sys.argv) > 3 else Path(__file__).with_name('pilot.yaml')
    raise SystemExit(main(source_dir, output_dir, definition))
