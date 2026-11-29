"""Qualify matched advanced-character wallets through the native loader."""

import hashlib
import itertools
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tarfile

import yaml

from zoo import town, town_start
from replay import donor_save

ROOT = Path(__file__).resolve().parent
START = runpy.run_path(str(ROOT.parent / 'wallet-837/pilot.py'))


def source_fixture(archive, plan, output):
    with tarfile.open(archive, 'r:gz') as tar:
        save = tar.extractfile(plan['save_member']).read()
    source = output / 'source.save'
    with source.open('xb') as stream:
        stream.write(save)
    return source


def observation(out, plan, gold, reserve):
    summary = json.loads((out / 'summary.json').read_text())
    if not summary['loaded'] or summary['loaded_turn'] != plan['saved_turn']:
        raise ValueError('native loader did not report the pinned start turn')
    if (summary['race_idx'], summary['class_idx']) != (plan['race'], plan['class']):
        raise ValueError('loaded race or class differs')
    frames = list(START['states'](out / 'state.log'))
    if not frames or (frames[0]['depth'], frames[0]['level'], frames[0]['gold']) != (0, plan['level'], gold):
        raise ValueError('first engine state does not match qualified town, level and wallet')
    params = json.loads((out / 'params-core.json').read_text())
    values = {row['name']: row['value'] for row in params}
    targets = {**plan.get('common_settings', {}), 'town_gold_reserve': reserve}
    for key, expected in targets.items():
        if values.get(key) != expected:
            raise ValueError(f'expected effective {key}={expected}, got {values.get(key)}')
    snapshots = START['jsonl'](out / 'town-state.jsonl')
    if not snapshots or snapshots[0]['gold'] != gold:
        raise ValueError('opening town observation missing or wallet differs')
    shops = snapshots[0]['shops']
    if not any(wares for _, wares in shops):
        raise ValueError('opening town observation has no store stock')
    town.collect(out)
    departure_idx = next((i for i, state in enumerate(frames) if state['depth'] > 0), None)
    departure = frames[departure_idx] if departure_idx is not None else None
    purchases = [p for p in START['jsonl'](out / 'town-transactions.jsonl')
                 if p['game_turn'] >= plan['saved_turn']]
    if departure is not None:
        purchases = [p for p in purchases if p['game_turn'] < departure['turn']
                     or (p['game_turn'] == departure['turn'] and p['key_index'] <= departure_idx)]
    return {'opening': frames[0], 'opening_stock_sha256': hashlib.sha256(
                json.dumps(shops, separators=(',', ':')).encode()).hexdigest(),
            'effective_reserve': reserve, 'purchase_receipts': purchases,
            'spent': sum(p['gold_spent'] for p in purchases), 'first_departure': departure,
            'outcome': summary['stop_reason']}


def main(source, archive, output, definition, donor):
    plan = yaml.safe_load(definition.read_text())
    pin = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=source, text=True).strip()
    if plan['source'] != pin:
        raise ValueError('unexpected Reborn source pin')
    output.mkdir()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('BORG_', 'PBORG_', 'BORGH_', 'ANGBAND_'))}
    env.update(BORG_IMPL='rust', TZ='UTC', LANG='C.UTF-8', LC_ALL='C.UTF-8',
               RUN_TIMEOUT_SECONDS='90', STALL_TIMEOUT_SECONDS='30')
    if 'key' in plan:
        source_save = donor_save(archive, donor, output / 'donor', plan, env)
        source_hash = hashlib.sha256(source_save.read_bytes()).hexdigest()
    else:
        source_save = source_fixture(archive, plan, output)
        source_hash = plan['save_sha256']
    with (output / 'build.log').open('x') as log:
        subprocess.run(['harness/build.sh'], cwd=source, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
    original = source_save.read_bytes()
    rows = []
    with (output / 'cells.jsonl').open('x') as journal:
        for gold, (arm, reserve) in itertools.product(plan['wallets'], plan['arms'].items()):
            fixture = output / f'{gold}-{arm}.save'
            receipt = town_start.prepare(source_save, fixture, expected_sha256=source_hash,
                                         gold=gold, level=plan['level'])
            # Reversing the wallet change must recover all the original save bytes.
            assert town_start.wallet_variant(fixture.read_bytes(), gold=receipt['source_gold'],
                                             level=plan['level'])[0] == original
            out = output / 'cells' / str(gold) / arm
            case_env = {**env, 'BORG_TOWN_STATE': str(out / 'town-state.jsonl')}
            overrides = dict(plan.get('common_settings', {}))
            if arm != 'shipped':
                overrides['town_gold_reserve'] = reserve
            if overrides:
                case_env['PBORG_SET'] = ';'.join(f'borg_param_{key}={value}' for key,value in overrides.items())
            status = START['run'](source, plan, out, plan['seed'], case_env,
                                  extra=['-load', str(fixture), '-keep-load-rng'])
            row = {**receipt, 'arm': arm, 'status': status}
            try:
                row.update(observation(out, plan, gold, reserve))
            except (OSError, ValueError, KeyError, IndexError) as exc:
                row['error'] = str(exc)
            rows.append(row)
            journal.write(json.dumps(row) + '\n')
            journal.flush()
            print(gold, arm, row.get('spent'), row.get('error'), flush=True)
    passing = [row for row in rows if not row['status'] and 'error' not in row]
    matched = (len(passing) == len(rows)
               and len({row['opening_stock_sha256'] for row in passing}) == 1
               and len({tuple(row['opening'][f] for f in ('pack','equip')) for row in passing}) == 1)
    (output / 'gate.json').write_text(json.dumps({'cells': len(rows), 'verified': len(passing),
                                                 'matching_stock_and_kit': matched}) + '\n')
    return not matched


if __name__ == '__main__':
    raise SystemExit(main(*(Path(arg).resolve() for arg in sys.argv[1:])))
