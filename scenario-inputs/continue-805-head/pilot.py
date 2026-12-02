"""Play one retained 9f319641 long-game character on the current Track P head for 3,000,000 more turns."""
import argparse
import json
from pathlib import Path
import runpy
import subprocess

HERE = Path(__file__).resolve().parent
RUNNER = runpy.run_path(str(HERE.parent/'later-inventory-paired'/'run.py'))
NATIVE = RUNNER['REPLAY']
# The shared runner checks one native setting. The shipped horde-wait switch is 1 on this head.
CHECK = {'parameter': 'caution_recall_horde_wait', 'ship': 1}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('shard', type=int)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    study = NATIVE['read_json'](HERE/'cohort.json')
    if subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=source, text=True).strip() != study['source']:
        raise ValueError('wrong specimen checkout')
    case = study['cases'][args.shard]
    output.mkdir()
    env = NATIVE['build_environment'](source, output)
    env.update(RUN_TIMEOUT_SECONDS='9000', STALL_TIMEOUT_SECONDS='180')
    saved = output/f'{case["id"]}.save'
    gold = RUNNER['download'](case, saved)
    (output/'ship'/case['id']).mkdir(parents=True)
    result = RUNNER['run_cell'](source, output/'ship', case, 'ship', saved, gold,
                                {**CHECK, 'turn_budget': study['turn_budget']}, env)
    result.update(arm='ship', trace=str((output/'ship'/case['id']/'ship'/'run').relative_to(output)))
    with (output/'cells.jsonl').open('x') as ledger:
        ledger.write(json.dumps(result) + '\n')
    status = result.get('error', (result.get('process') or {}).get('status'))
    print(case['id'], status, flush=True)
    if 'error' in result:
        raise SystemExit(f'Unqualified cell: {case["id"]}')


if __name__ == '__main__':
    main()
