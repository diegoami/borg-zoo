"""Compare Phase Door from the original CL37 Mage town checkpoint."""
import argparse
import gzip
import json
from pathlib import Path
import subprocess

from pilot import PINS, build_environment, digest, run_visit

SAVE_SHA = '371853485d5117d8e9fed6108149d6a284bb91bf52cd8dc232421686bb0375ba'
CASE = {
    'id': 'mage-natural-town-return',
    'turn': 10841904,
    'seed': 1,
    'race_idx': 4,
    'class_idx': 1,
    'class': 'Mage',
    'level': 37,
    'gold': 789981,
    'phase': 6,
    'turn_budget': 1250,
}


def opening_phase(visit):
    town = visit['opening_town']
    held = sum(row[3] for row in town['pack'] if (row[1], row[2]) == (25, 1))
    offers = [
        {'shop': shop, 'count': row[3], 'unit_price': row[4]}
        for shop, wares in town['shops']
        if shop != 7
        for row in wares
        if (row[1], row[2]) == (25, 1) and row[3] > 0 and row[4] > 0
    ]
    return held, offers


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('control', 'candidate', 'cemetery', 'out'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    output = args.out.resolve()
    output.mkdir()
    original = args.cemetery / 'characters' / 'saves' / f'{SAVE_SHA}.save.gz'
    saved = output / 'mage-town-original.save'
    saved.write_bytes(gzip.decompress(original.read_bytes()))
    if digest(saved) != SAVE_SHA:
        raise ValueError('the original Cemetery checkpoint differs from its pinned hash')

    visits = {}
    for arm, expected_pin in PINS.items():
        source = getattr(args, arm).resolve()
        pin = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=source, text=True).strip()
        if pin != expected_pin:
            raise ValueError(f'wrong {arm} specimen')
        root = output / arm
        root.mkdir()
        visits[arm] = run_visit(arm, source, root, saved, CASE, build_environment(source, root))
    control, candidate = visits['control'], visits['candidate']
    if any(control[key] != candidate[key] for key in ('first_state', 'opening_town')):
        raise ValueError('loaded arms disagree on the native wallet, kit or shop stock')
    held, offers = opening_phase(control)
    if held != CASE['phase'] or not any(offer['unit_price'] <= CASE['gold'] for offer in offers):
        raise ValueError('the starting scroll count or the affordable offers differ')
    result = {'case': CASE, 'save_sha256': SAVE_SHA, 'offers': offers, **visits}
    (output / 'comparison.json').write_text(json.dumps(result, indent=2) + '\n')
    print(f'Matched both native loads, stock and earned wallet for {CASE["id"]}', flush=True)


if __name__ == '__main__':
    main()
