"""Replay a retained paired-study start to a town arrival, then compare two settings."""

import hashlib
import itertools
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile

import yaml

ROOT = Path(__file__).resolve().parent
STATE = re.compile(r'^([0-9]+) \S+ d([0-9]+)/([0-9]+) .*?\bau([0-9]+)\b.*?\blv([0-9]+)\b')
RECALL = 208


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def state_rows(path):
    with path.open() as stream:
        return [tuple(map(int, m.groups())) for line in stream if (m := STATE.match(line))]


def donor_save(archive, donor, output, plan, env):
    root = plan['donor_member']
    prefix = output / 'prefix.keys'
    for folder in ('user', 'save', 'archive', 'panic', 'scores'):
        (output / folder).mkdir(parents=True)
    with tarfile.open(archive, 'r:gz') as tar:
        receipt = json.load(tar.extractfile(f'{root}/town-recording.json'))
        for name in ('pborg.yaml','scary_monsters.txt'):
            (output / 'user' / name).write_bytes(tar.extractfile(f'{root}/user/{name}').read())
        with tar.extractfile(f'{root}/keys.log') as stream:
            prefix.write_bytes(b''.join(itertools.islice(stream, plan['key'])))
    if sha(output / 'user/pborg.yaml') != receipt['config_sha256']:
        raise ValueError('donor YAML differs from the retained game receipt')
    binary = donor / 'game/angband'
    build = json.loads((donor / 'build.json').read_text())
    if sha(binary) != build['binary_sha256'] or build['source_commit'][:8] != '1c9f3ed9':
        raise ValueError('donor binary identity differs')
    fixture = output / 'arrival.save'
    command = [str(binary), '-mborgh', '-n', '-uBorg',
               *(f'-d{folder}={output / folder}' for folder in ('user','save','archive','panic','scores')),
               '--', '-seed', str(plan['seed']), '-race', str(plan['race']), '-class', str(plan['class']),
               '-turns', '3000000', '-menu-letters', '-exact-turns', '-keys', str(plan['key']),
               '-keylog', str(output / 'keys.log'), '-statelog', str(output / 'state.log'),
               '-summary', str(output / 'summary.json'), '-save-living-on-stop', str(fixture)]
    with (output / 'stderr.log').open('x') as log:
        subprocess.run(command, cwd=binary.parent, env=env, stdout=log, stderr=subprocess.STDOUT,
                       timeout=900, check=True)
    if sha(output / 'keys.log') != sha(prefix):
        raise ValueError('replayed keys differ from the archived prefix')
    if state_rows(output / 'state.log')[-1] != (plan['saved_turn'], 0, plan['max_depth'], plan['gold'], plan['level']):
        raise ValueError('replayed position is not the pinned town arrival')
    if not fixture.is_file():
        raise ValueError('donor native save was not written')
    return fixture


def evaluate(out, plan):
    summary = json.loads((out / 'summary.json').read_text())
    states = state_rows(out / 'state.log')
    if (not summary['loaded'] or summary['loaded_turn'] != plan['saved_turn'] or not states
            or states[0][1:] != (0, plan['max_depth'], plan['gold'], plan['level'])):
        raise ValueError('native loaded start differs from the captured town state')
    with (out / 'params-core.json').open() as stream:
        settings = {r['name']: r['value'] for r in json.load(stream)}
    records = []
    opening_stock = None
    plan_path = out / 'town-plan.jsonl'
    if plan_path.exists():
        with plan_path.open() as stream:
            for line in stream:
                row = json.loads(line)
                carried = sum(item[3] for item in row['kit'] if item[0] == 0 and item[2] == RECALL)
                if not records:
                    opening_stock = any(item[2] == RECALL for item in row['wares'])
                records.append([row['gturn'], carried])
    first_departure = next((s for s in states if s[1] > 0), None)
    first_max = next((s for s in states if s[1] == plan['max_depth']), None)
    messages = (out / 'messages.log').read_text(errors='replace')
    until = first_departure[0] if first_departure else summary['game_turns']
    messages = '\n'.join(line for line in messages.splitlines()
                         if (stamp := re.match(r'^\d+ (\d+) ', line))
                         and plan['saved_turn'] <= int(stamp[1]) <= until)
    return {'effectively_configured_recall': settings['town_recall_curve_scale_percent'],
            'opening_planner_recall': records[0] if records else None,
            'opening_stocked_recall': opening_stock,
            'recall_purchase_receipts': [line for line in messages.splitlines()
                                         if 'You bought ' in line and 'Word of Recall' in line],
            'last_planner_recall_before_departure': next((r for r in reversed(records)
                 if not first_departure or r[0] <= first_departure[0]), None),
            'first_departure': first_departure, 'first_at_previous_max_depth': first_max,
            'recall_down_notes': messages.count('Recalling into dungeon.'),
            'insufficient_recall_notes': messages.count('Not enough recalls to recall'),
            'stop_reason': summary['stop_reason'], 'dead': summary['dead']}


def main(source, donor, archive, output):
    plan = yaml.safe_load((ROOT / 'pilot.yaml').read_text())
    definition = yaml.safe_load((ROOT.parents[1]/'definitions/reborn-recall-tails-839-pilot.yaml').read_text())
    pin = subprocess.check_output(['git','rev-parse','HEAD'],cwd=source,text=True).strip()
    if pin != plan['source']:
        raise ValueError('wrong pinned study source')
    env = {k:v for k,v in os.environ.items() if not k.startswith(('BORG_', 'PBORG_', 'BORGH_', 'ANGBAND_'))}
    env.update(TZ='UTC', LANG='C.UTF-8', LC_ALL='C.UTF-8', BORG_IMPL='rust',
               RUN_TIMEOUT_SECONDS='120', STALL_TIMEOUT_SECONDS='40')
    output.mkdir()
    fixture = donor_save(archive, donor, output/'donor', plan, env)
    with (output/'build.log').open('x') as log:
        subprocess.run(['harness/build.sh'],cwd=source,env=env,stdout=log,stderr=subprocess.STDOUT,check=True)
    ok = 0
    with (output/'cells.jsonl').open('x') as journal:
        for arm in plan['arms']:
            out = output / arm
            env_arm = {**env}
            env_arm['BORG_TOWN_PLAN_RECORD'] = str(out/'town-plan.jsonl')
            overrides = definition['arms'][arm]
            if overrides:
                env_arm['PBORG_SET']=';'.join(f'{key}={value}' for key,value in overrides.items())
            cap = plan['saved_turn'] + plan['followup_turns']
            args = ['harness/run.sh', str(out), str(plan['seed']), str(plan['race']), str(plan['class']),
                    str(cap), 'exact,menu,keep-load-rng', '--', '-load', str(fixture)]
            with (output/f'{arm}.log').open('x') as log:
                status = subprocess.run(args,cwd=source,env=env_arm,stdout=log,stderr=subprocess.STDOUT).returncode
            row = {'arm':arm,'fixture_sha256':sha(fixture),'status':status}
            try:
                row.update(evaluate(out,plan))
                value = overrides.get('borg_param_town_recall_curve_scale_percent',250)
                if status == 0 and row['effectively_configured_recall'] == value:
                    ok += 1
            except (OSError, ValueError, KeyError, IndexError) as exc:
                row['error'] = str(exc)
            journal.write(json.dumps(row)+'\n')
            journal.flush()
            print(json.dumps(row),flush=True)
    return ok != len(plan['arms'])


if __name__ == '__main__':
    raise SystemExit(main(*(Path(arg).resolve() for arg in sys.argv[1:])))
