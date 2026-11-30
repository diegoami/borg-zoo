"""Find the first three CI-eligible deaths on the exact #1611 command."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess

SOURCE = 'd8d88af5d8ea2a0e717098dd002a2c85ee032801'
CEMETERY = 'c102319ddbf6f2d777db4d4ad5d258b45d5deae2'


def sha(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def read(path):
    return json.loads(path.read_text())


def run_seed(source, root, env, seed):
    folder = root / str(seed)
    folder.mkdir()
    out, registry = folder / 'run', folder / 'deaths'
    row = dict(seed=seed, eligible=False)
    with (folder / 'harness.log').open('wb') as log:
        attempt = subprocess.run(['harness/run.sh', str(out), str(seed), '2', '1', '100000', 'menu'],
                                 cwd=source, env={**env, 'BORG_DEATH_RECORDS_DIR': str(registry)},
                                 stdout=log, stderr=subprocess.STDOUT, check=False)
    row['exit'] = attempt.returncode
    outcome = read(out / 'summary.json')
    row.update({key: outcome.get(key) for key in (
        'race', 'class', 'race_idx', 'class_idx', 'game_turns', 'depth', 'dead', 'death_cause', 'stop_reason',
    )})
    if attempt.returncode or (outcome['seed'], row['race_idx'], row['class_idx']) != (seed, 2, 1):
        raise ValueError(f'{seed}: invalid harness result: {row}')
    if not row['dead']:
        if row['stop_reason'] != 'turns' or row['game_turns'] < 100000:
            raise ValueError(f'{seed}: unresolved non-death: {row}')
        return row

    # A new fixture is expected to be unrecorded. Use its exported registry
    # as the known set to verify that the native run resolves to this dossier.
    with (folder / 'reconcile.log').open('wb') as log:
        subprocess.run(['python3', 'tools/reconcile-deaths.py', str(registry), '--registry', str(registry),
                        '--runs', str(out)], cwd=source, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
    record_path, = registry.glob('D-*/record.json')
    record = read(record_path)
    original, = [a for a in record['attempts'] if a['role']=='original' and a['outcome']=='death']
    if original['result_sha256'] != sha(out / 'keys.log'):
        raise ValueError(f'{seed}: death record key hash differs')
    trace = [json.loads(line) for line in (record_path.parent/'trace-core-tail.jsonl').read_text().splitlines()]
    eligible = (0 < len(trace) <= 200 and all(entry['check'] != 'unclassified' for entry in trace)
                and record['core_decision_trace']['lines'] == len(trace))
    row.update(eligible=eligible, case=record_path.parent.name, start=record['encounter_family'],
               keys=original['result_sha256'], trace_lines=len(trace),
               params=record['identity']['params_core_sha256'])
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('source','cemetery','out'):
        parser.add_argument(name,type=Path)
    args=parser.parse_args()
    source, cemetery, root = (p.resolve() for p in (args.source,args.cemetery,args.out))
    root.mkdir(parents=True)
    for checkout, pin in ((source,SOURCE),(cemetery,CEMETERY)):
        if subprocess.check_output(['git','rev-parse','HEAD'],cwd=checkout,text=True).strip()!=pin:
            raise SystemExit(f'{checkout} differs from the pinned CI checkout')
    assert (source/'death-tools-pin.txt').read_text().strip() == CEMETERY
    env={k:v for k,v in os.environ.items() if not k.startswith(('BORG_','PBORG_','BORGH_','ANGBAND_'))}
    env.update(BORG_IMPL='rust', BORG_CORE='borg-rs', BORG_CORE_OVERRIDES='off',
               BORG_CEMETERY_DIR=str(cemetery), RUN_TIMEOUT_SECONDS='90', TZ='UTC')
    with (root/'build.log').open('wb') as log:
        subprocess.run(['harness/build.sh'],cwd=source,env=env,stdout=log,stderr=subprocess.STDOUT,check=True)
    accepted=[]
    with ThreadPoolExecutor(max_workers=4) as pool, (root/'attempts.jsonl').open('x') as journal:
        for first in range(1016,1080,4):
            batch = pool.map(lambda seed: run_seed(source, root, env, seed), range(first,first+4))
            for row in batch:
                journal.write(json.dumps(row)+'\n')
                journal.flush()
                print(json.dumps(row),flush=True)
                if row['eligible']:
                    accepted.append(row)
            if len(accepted)>=3:
                break
    (root/'results.json').write_text(json.dumps(accepted[:3],indent=2)+'\n')
    if len(accepted)<3:
        raise SystemExit('fewer than three verified death fixtures in 1016–1079')


if __name__=='__main__':
    main()
