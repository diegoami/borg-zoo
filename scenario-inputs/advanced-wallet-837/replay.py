"""Reproduce the pinned native key prefix to a recorded town state."""

import hashlib
import itertools
import json
import re
import subprocess
import tarfile

STATE = re.compile(r'^([0-9]+) \S+ d([0-9]+)/([0-9]+) .*?\bau([0-9]+)\b.*?\blv([0-9]+)\b')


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
