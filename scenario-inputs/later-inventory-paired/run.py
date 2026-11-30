"""Run saved starts on one pinned specimen with shipped and disabled settings."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import gzip
from io import BytesIO
import json
from pathlib import Path
import runpy
import struct
import subprocess
import tarfile
from urllib.request import urlopen

from zoo import town
from zoo.town_start import block_v1, blocks, player_wallet

HERE = Path(__file__).resolve().parent
REPLAY = runpy.run_path(str(HERE.parent / 'phase-876-town' / 'pilot.py'))
NATIVE = REPLAY['NATIVE']


def download(case, target):
    url = f'https://raw.githubusercontent.com/diegoami/borg-cemetery/{case["cemetery"]}/{case["file"]}'
    with urlopen(url, timeout=30) as reply:
        data = reply.read()
    if 'archive_sha256' in case:
        archive_path = target.with_name('source.tar.gz')
        archive_path.write_bytes(data)
        if REPLAY['digest'](archive_path) != case['archive_sha256']:
            raise ValueError(f'wrong evidence archive for {case["id"]}')
        with tarfile.open(fileobj=BytesIO(data), mode='r:gz') as archive:
            with archive.extractfile('./checkpoint.save') as save:
                data = save.read()
    else:
        data = gzip.decompress(data)
    target.write_bytes(data)
    if REPLAY['digest'](target) != case['save_sha256']:
        raise ValueError(f'wrong save hash for {case["id"]}')
    _, start, end = block_v1(blocks(data), b'player')
    offset, level = player_wallet(data[start:end])
    gold = struct.unpack_from('<I', data, start + offset)[0]
    if level != case['level'] or case['gold'] not in (None, gold):
        raise ValueError(f'wrong native opening level or gold for {case["id"]}')
    return gold


def read_if_present(path, read):
    return read(path) if path.exists() else None


def run_cell(source, output, case, arm, saved, gold, study, env):
    root = output / case['id'] / arm
    root.mkdir()
    out = root / 'run'
    cap = case['turn'] + case.get('turn_budget', study['turn_budget'])
    cell_env = {**env, 'BORG_TOWN_STATE': str(out / 'town-state.jsonl'),
                'BORG_TOWN_PLAN_RECORD': str(out / 'town-plan.jsonl')}
    parameter = study['parameter']
    class_name = study.get('class_override')
    if arm == 'off':
        suffix = f'__{class_name}' if class_name else ''
        cell_env['PBORG_SET'] = f'borg_param_{parameter}{suffix}={study[arm]}'
    cmd = ['harness/run.sh', str(out), str(case['seed']), str(case['race_idx']), str(case['class_idx']),
           str(cap), 'exact,menu,keep-load-rng', '--', '-load', str(saved)]
    with (root / 'runner.log').open('x') as log:
        status = subprocess.run(cmd, cwd=source, env=cell_env, stdout=log, stderr=subprocess.STDOUT).returncode
    result = {'case': case, 'arm': arm, 'exit_code': status, 'turn_cap': cap}
    result['process'] = read_if_present(out/'process.json', REPLAY['read_json'])
    result['summary'] = read_if_present(out/'summary.json', REPLAY['read_json'])
    runtime = (result['process'] or {}).get('status')
    if status != 0 and runtime not in ('stall', 'timeout'):
        return {**result, 'error': 'native runner failed outside the bounded stop conditions'}

    config = dict(line.split('=', 1) for line in (out/'config.txt').read_text().splitlines() if '=' in line)
    frames = list(NATIVE['states'](out/'state.log'))
    seed_id = result['summary']
    if seed_id and (not seed_id['loaded'] or
                    (seed_id['loaded_turn'], seed_id['race_idx'], seed_id['class_idx']) !=
                    (case['turn'], case['race_idx'], case['class_idx'])):
        return {**result, 'error': 'native load receipt differs'}
    fields = ('turn', 'depth', 'level', 'gold')
    if not frames or config.get('save_sha256') != case['save_sha256'] or tuple(frames[0][k] for k in fields) != (
            case['turn'], case['depth'], case['level'], gold):
        return {**result, 'error': 'native opening turn, depth, level, gold, or save bytes differ'}

    setting = next((p for p in REPLAY['read_json'](out/'params-core.json') if p['name'] == parameter), {})
    entry = setting.get('class_values', {}).get(class_name, setting) if class_name else setting
    if entry.get('value') != study[arm]:
        return {**result, 'error': f'native setting differs for {parameter}', 'setting': entry}

    transitions = []
    previous = frames[0]
    for frame in frames[1:]:
        if (previous['depth'] == 0) != (frame['depth'] == 0):
            transitions.append(frame)
        previous = frame
    result.update(setting=entry['value'], opening=frames[0], ending=frames[-1], transitions=transitions,
                  purchases=town.collect(out), keys_sha256=REPLAY['digest'](out/'keys.log'))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('issue', choices=('891','892'))
    parser.add_argument('shard', type=int)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    study = REPLAY['read_json'](HERE / f'{args.issue}.json')
    source, output = args.source.resolve(), args.output.resolve()
    if subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=source, text=True).strip() != study['source']:
        raise ValueError('wrong specimen checkout')
    output.mkdir()
    env = REPLAY['build_environment'](source, output)
    env.update(RUN_TIMEOUT_SECONDS='1200', STALL_TIMEOUT_SECONDS='120')
    cases = study['cases'][args.shard::study['shards']]
    failures = []
    with (output/'cells.jsonl').open('x') as ledger, ThreadPoolExecutor(max_workers=2) as pool:
        futures = {}
        for case in cases:
            root = output/case['id']
            root.mkdir()
            saved = root/'original.save'
            try:
                gold = download(case, saved)
            except (OSError, ValueError, tarfile.TarError) as error:
                for arm in ('off','ship'):
                    ledger.write(json.dumps({'case':case,'arm':arm,'error':str(error)})+'\n')
                ledger.flush()
                failures.append(case['id'])
                continue
            for arm in ('off','ship'):
                job = pool.submit(run_cell,source,output,case,arm,saved,gold,study,env)
                futures[job] = case,arm
        for job in as_completed(futures):
            case,arm = futures[job]
            try:
                result = job.result()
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
