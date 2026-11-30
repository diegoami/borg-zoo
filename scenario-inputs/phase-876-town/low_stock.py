"""Find a natural low-stock Mage town checkpoint before comparing Phase Door."""
import argparse
import gzip
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
from urllib.request import urlopen

from pilot import PINS, build_environment, digest, read_json, run_visit
from zoo.town_start import block_v1, blocks, player_wallet

CEMETERY = '7fddfd8aff770c8d4c43976292e0dd3fd7afd9b6'
ORIGINAL_SHA = 'f2afdb7352d96106eff40534613fd06fa6a38e08b53a374627459ba424a3aeb1'
ORIGINAL_TURN = 10815143
CAPTURE_CAP = ORIGINAL_TURN + 30000
SEED, RACE, CLASS = 1, 4, 1
TERM = re.compile(rb'scroll\x00Phase Door\x00', re.I)


def jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def wallet_and_phase(save):
    data = save.read_bytes()
    index = blocks(data)
    _, start, end = block_v1(index, b'player')
    offset, level = player_wallet(data[start:end])
    gold = struct.unpack_from('<I', data, start + offset)[0]
    _, start, end = block_v1(index, b'gear')
    gear = data[start:end]
    quantities = [gear[m.end()+2] for m in TERM.finditer(gear)]
    half = len(quantities) // 2
    if quantities[:half] != quantities[half:]:
        raise ValueError(f'physical and known Phase Door records disagree for {save}')
    return gold, level, sum(quantities[:half])


def qualify(source, output, env):
    url = (f'https://raw.githubusercontent.com/diegoami/borg-cemetery/{CEMETERY}/'
           'scenarios/mage-rubble-10815143/start.save.gz')
    original = output/'original-dungeon.save'
    with urlopen(url, timeout=30) as reply:
        original.write_bytes(gzip.decompress(reply.read()))
    if digest(original) != ORIGINAL_SHA or wallet_and_phase(original) != (787811,37,0):
        raise ValueError('original, unmodified Mage save differs')
    capture = output/'capture'
    subprocess.run(['harness/run.sh',str(capture),str(SEED),str(RACE),str(CLASS),str(CAPTURE_CAP),
                    'exact,menu,keep-load-rng','--','-load',str(original)],cwd=source,
                    env={**env,'CHECKPOINT_EVERY':'100'},check=True)
    summary = read_json(capture/'summary.json')
    if not summary['loaded'] or summary['loaded_turn'] != ORIGINAL_TURN:
        raise ValueError('control did not load the original save at its recorded turn')
    rows = jsonl(capture/'checkpoints/index.jsonl')
    town = [r for r in rows if r['depth']==0 and r['clevel']>=15]
    examined=[]
    for row in town:
        source_save = capture/'checkpoints'/row['file']
        gold,level,scrolls = wallet_and_phase(source_save)
        if level!=row['clevel']:
            raise ValueError('checkpoint level differs from its native bytes')
        examined.append(dict(turn=row['game_turn'], gold=gold, level=level, phase=scrolls))
        if gold < 15 or scrolls >= 3:
            continue
        saved = output/'qualified-town.save'
        shutil.copyfile(source_save,saved)
        return saved, dict(id='mage-natural-low-stock',turn=row['game_turn'],seed=row['seed'],
            race_idx=RACE,class_idx=CLASS,level=level,gold=gold,depth=0,
            phase=scrolls,save_sha256=digest(saved),**{'class':'Mage'}), examined
    (output/'qualification.json').write_text(json.dumps({
        'qualified':False,'original_sha256':ORIGINAL_SHA,'checkpoints':len(rows),
        'town_checkpoints':examined,'terminal':summary},indent=2)+'\n')
    print(f'No eligible town save in {len(rows)} native checkpoints, {len(town)} in town.',flush=True)
    return None, None, examined


def opening_phase(row):
    town=row['opening_town']
    held=sum(r[3] for r in town['pack'] if (r[1],r[2])==(25,1))
    stock=[(r[3],r[4]) for _,items in town['shops'] for r in items if (r[1],r[2])==(25,1)]
    return held, stock


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('control','candidate','out'):
        parser.add_argument(name,type=Path)
    args=parser.parse_args()
    output=args.out.resolve()
    output.mkdir()
    for arm in PINS:
        source=getattr(args,arm).resolve()
        pin=subprocess.check_output(['git','rev-parse','HEAD'],cwd=source,text=True).strip()
        if pin!=PINS[arm]:
            raise ValueError(f'wrong {arm} specimen')
    control_root=output/'control'
    control_root.mkdir()
    env=build_environment(args.control.resolve(),control_root)
    saved,case,examined=qualify(args.control.resolve(),output,env)
    if saved is None:
        return
    a=run_visit('control',args.control.resolve(),control_root,saved,case,env)
    held, stock=opening_phase(a)
    if held!=case['phase'] or not any(count>0 and price<=case['gold'] for count,price in stock):
        (output/'qualification.json').write_text(json.dumps({'qualified':False,'reason':
            'matched native town stock is unavailable or unaffordable','case':case,'observed_phase':held,
            'offers':stock,'town_checkpoints':examined},indent=2)+'\n')
        return
    candidate_root=output/'candidate'
    candidate_root.mkdir()
    candidate_env=build_environment(args.candidate.resolve(),candidate_root)
    b=run_visit('candidate',args.candidate.resolve(),candidate_root,saved,case,candidate_env)
    if any(a[k]!=b[k] for k in ('first_state','opening_town')):
        raise ValueError('loaded arms disagree on the native wallet, kit or shop stock')
    result={'qualified':True,'original_sha256':ORIGINAL_SHA,'case':case,'offers':stock,
            'town_checkpoints':examined,'control':a,'candidate':b}
    (output/'qualification.json').write_text(json.dumps(result,indent=2)+'\n')
    print('Matched both native loads, stock and earned wallet:',case,flush=True)


if __name__=='__main__':
    main()
