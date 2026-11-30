"""Compare a level-15 native Druid's first town visit on the #876 pins."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess

from zoo import town

ROOT = Path(__file__).resolve().parents[2]
NATIVE = runpy.run_path(str(ROOT / 'scenario-inputs/wallet-837/pilot.py'))
SOURCE_SHA = 'f4a7bcc2656c6452b3ee1d576995f24382e0da5b6132ecdfa7a7ac473eec1ded'
PINS = {'control': '42d4ea407a10475d596e63c991667f4af46eb034',
        'candidate': '5bda48150a0b919b55a876c0c2fb89bbe788c03d'}
START = 841228
GOLD = 1641
READ = re.compile(r'^# Reading Scrolls? of Phase Door\b')
REMAINING = re.compile(r'^You have (?:no more|\d+|an?) Scrolls? of Phase Door\b')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_json(path):
    return json.loads(path.read_text())


def confirm_reads(out, departure_turn):
    reads = []
    pending = None
    for line in (out / 'messages.log').read_text().splitlines():
        fields = line.split(' ', 3)
        if len(fields) != 4:
            continue
        key, turn, _, message = fields
        key, turn = int(key), int(turn)
        if READ.match(message):
            pending = key, turn
        elif pending and REMAINING.match(message) and turn == pending[1] and 0 <= key-pending[0] <= 20:
            reads.append({'turn': turn, 'before_first_departure': departure_turn is None or turn < departure_turn,
                          'native_receipt': message})
            pending = None
    return reads


def build_environment(source, root):
    env = {k:v for k,v in os.environ.items() if not k.startswith(('BORG_','PBORG_','BORGH_','ANGBAND_'))}
    env.update(BORG_IMPL='rust', BORG_CORE='borg-rs', RUN_TIMEOUT_SECONDS='125', STALL_TIMEOUT_SECONDS='40',
               TZ='UTC', BORG_CEMETERY_DIR=str(source.parent / 'cemetery'),
               BORG_DEATH_RECORDS_DIR=str(root / 'death-records'))
    with (root/'build.log').open('w') as log:
        subprocess.run(['harness/build.sh'], cwd=source, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
    return env


def run_visit(arm, source, root, saved, case, env):
    start, end = case['turn'], case['turn'] + case.get('turn_budget', 20000)
    seed, race, cls = case['seed'], case['race_idx'], case['class_idx']
    gold, level = case['gold'], case['level']
    out = root/'run'
    env = dict(env)
    env['BORG_TOWN_STATE'] = str(out/'town-state.jsonl')
    env['BORG_TOWN_PLAN_RECORD'] = str(out/'town-plan.jsonl')
    subprocess.run(['harness/run.sh',str(out),str(seed),str(race),str(cls),str(end),
                    'exact,menu,keep-load-rng','--','-load',str(saved)], cwd=source, env=env, check=True)
    summary = read_json(out/'summary.json')
    if not summary['loaded'] or (summary['loaded_turn'],summary['race_idx'],summary['class_idx']) != (start,race,cls):
        raise ValueError('native load identity differs')
    config = dict(line.split('=',1) for line in (out/'config.txt').read_text().splitlines() if '=' in line)
    assert config['save_sha256']==digest(saved)
    frames = list(NATIVE['states'](out/'state.log'))
    opening = frames[0]
    assert (opening['depth'],opening['level'],opening['gold'],opening['turn'])==(0,level,gold,start)
    observed = NATIVE['jsonl'](out/'town-state.jsonl')[0]
    assert observed['gold']==gold and any(wares for _,wares in observed['shops'])
    settings = {r['name']:r for r in read_json(out/'params-core.json')}
    cls_name = case['class'].lower()
    staple = 11 if cls_name == 'ranger' else 8 if cls_name in ('warrior', 'paladin', 'rogue', 'blackguard') else 6
    want = {'town_phase_reserve': 0 if arm == 'candidate' else 3,
            'town_staple_phase': staple + (2 if arm == 'candidate' else 0),
            'restock_dl6_min_phase_door': 0 if arm == 'candidate' else 1}
    actual = {k: settings[k].get('class_values', {}).get(cls_name, {}).get('value', settings[k]['value'])
              for k in want}
    assert actual == want, (actual, want)
    town.collect(out)
    departure = next((row for row in frames if row['depth']>0),None)
    cutoff = departure['turn'] if departure else None
    purchases = [r for r in NATIVE['jsonl'](out/'town-transactions.jsonl')
                 if cutoff is None or r['game_turn']<cutoff]
    row = dict(arm=arm, pin=PINS[arm], first_state=opening,
               opening_town={k:observed[k] for k in ('shops','pack','equip','home')},
               first_departure=departure, purchases=purchases, phase_reads=confirm_reads(out,cutoff),
               settings=actual, terminal={k:summary.get(k) for k in ('stop_reason','death_cause','game_turns','max_depth','clevel')})
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('arm', choices=PINS)
    for arg in ('source', 'donor', 'out'):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    root, source = args.out.resolve(), args.source.resolve()
    root.mkdir()
    pin = subprocess.check_output(['git','rev-parse','HEAD'], cwd=source, text=True).strip()
    if pin != PINS[args.arm]:
        raise ValueError('wrong specimen checkout')
    original = args.donor / 'donor/arrival.save'
    source_receipt = read_json(args.donor / 'donor/summary.json')
    assert [source_receipt[k] for k in ('game_turns','seed','clevel','max_depth','depth','race_idx','class_idx')] == [
        START,1759985081,15,10,0,0,2]
    if digest(original) != SOURCE_SHA:
        raise ValueError('original town save differs from its pinned SHA-256')
    saved = root/'level15-town-original.save'
    shutil.copyfile(original, saved)
    assert digest(saved) == SOURCE_SHA
    wallet = {'source_sha256': SOURCE_SHA, 'loaded_sha256': SOURCE_SHA,
              'character_level': 15, 'depth': 0, 'earned_gold': GOLD}
    env = build_environment(source, root)
    case = dict(turn=START, seed=1759985081, race_idx=0, class_idx=2, gold=GOLD, level=15, **{'class':'Druid'})
    row = run_visit(args.arm, source, root, saved, case, env)
    row['wallet'] = wallet
    (root/'cell.json').write_text(json.dumps(row,indent=2)+'\n')
    print(json.dumps({k:row[k] for k in ('wallet','arm','first_state','first_departure','phase_reads','settings','terminal')}))


if __name__=='__main__':
    main()
