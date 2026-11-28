"""Hash retained raw attempt files and build an observed death index.

This is an evidence inventory, not a causal diagnosis or replay-verification claim.
"""
import csv
import gzip
import hashlib
import json
import shutil
from pathlib import Path

from .catalogue import cell_key


def attach(record, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    if record.get('checkpoint_every') and (directory / 'trace-core.jsonl').is_file():
        trace = directory / 'trace-core.jsonl'
        compressed = directory / 'trace-core.jsonl.gz'
        temporary = directory / 'trace-core.jsonl.gz.tmp'
        try:
            with trace.open('rb') as source, temporary.open('wb') as target:
                with gzip.GzipFile(filename='', mode='wb', fileobj=target, compresslevel=1, mtime=0) as encoded:
                    shutil.copyfileobj(source, encoded)
            temporary.replace(compressed)
            trace.unlink()
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            record['trace_compression_error'] = str(exc)
    files = {}
    for path in sorted(directory.rglob('*')):
        if path.is_file() and path.name != 'evidence.json':
            with path.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            files[str(path.relative_to(directory))] = {
                'sha256': digest,
                'bytes': path.stat().st_size,
            }
    missing = []
    if record.get('outcome') in ('death', 'turn_cap', 'completion'):
        if record.get('harness_kind', 'better-borg-c') == 'better-borg-c':
            missing.extend(name for name in ('trace.txt', 'result.json') if name not in files)
            if record['outcome'] == 'death' and not any(name.endswith('.map') for name in files):
                missing.append('native final .map')
        elif record.get('harness_kind') == 'borg-rs':
            config = 'user/pborg.yaml' if record.get('config_format') == 'pborg.yaml' else 'user/borg.txt'
            required = ['summary.json', config, 'keys.log', 'state.log',
                        'messages.log', 'town-recording.json', 'town-transactions.jsonl']
            if record.get('checkpoint_every'):
                required.append('checkpoints/index.jsonl')
            recording = directory / 'town-recording.json'
            if recording.exists():
                required += list(json.loads(recording.read_text()).get('streams', {}).values())
            missing.extend(name for name in required if name not in files)
        else:
            for required in ('run.json', 'states.jsonl', 'commands.jsonl', 'messages.jsonl'):
                if not any(name.endswith('/' + required) or name == required for name in files):
                    missing.append('raw ' + required)
    manifest = {'schema': 'borg-zoo/evidence@1', 'cell': cell_key(record), 'files': files,
                'missing_required': missing, 'complete': not missing and bool(files)}
    (directory / 'evidence.json').write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n')
    record['evidence'] = manifest


def write_indexes(target, records):
    target = Path(target)
    if any('town_shadow' in record for record in records):
        with (target / 'town-shadow.csv').open('w', newline='') as stream:
            fields = ['cell', 'profile_applied', 'outcome', 'observed_outcome', 'status', 'records', 'checked_records',
                      'median_planned_spending', 'median_retained_gold', 'sha256', 'error']
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            for record in sorted(records, key=cell_key):
                shadow = record.get('town_shadow') or {}
                writer.writerow({'cell': cell_key(record), 'profile_applied': record.get('profile_applied'),
                                 'outcome': record['outcome'],
                                 'observed_outcome': record.get('observed_outcome', record['outcome']),
                                 **{name: shadow.get(name) for name in fields[4:]}})
    problems = {cell_key(record): ((record.get('evidence') or {}).get('missing_required') or ['no raw evidence inventory'])
                for record in records if not (record.get('evidence') or {}).get('complete')}
    (target / 'evidence-status.json').write_text(json.dumps({
        'schema': 'borg-zoo/evidence-status@1', 'planned_records': len(records),
        'inventoried_records': sum(bool(record.get('evidence')) for record in records),
        'complete': not problems, 'problems': problems,
        'qualification': 'Per-file inventories are generated before upload. Raw archives have independent SHA-256 files; retrieve and verify them before claiming durable local recovery.'
    }, indent=2, sort_keys=True) + '\n')
    rows = []
    for record in sorted(records, key=cell_key):
        if record['outcome'] != 'death' and not record.get('died_after_cap'):
            continue
        rows.append({
            'cell': cell_key(record), 'specimen': record['specimen'], 'seed': record['seed'],
            'race': record.get('played_race'), 'class': record.get('played_class'),
            'outcome': record['outcome'], 'cause': record.get('cause'),
            'died_after_cap': record.get('died_after_cap'), 'final': record.get('final'),
            'evidence': record.get('evidence'),
            'diagnosis': 'unassessed',
            'qualification': 'Recorded outcome only; no causal diagnosis or replay fidelity claimed.',
        })
    (target / 'deaths.json').write_text(json.dumps(rows, indent=2, sort_keys=True) + '\n')
    with (target / 'deaths.csv').open('w', newline='') as stream:
        fields = ['cell', 'specimen', 'seed', 'race', 'class', 'outcome', 'cause', 'turn', 'depth', 'level']
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({**{k: row.get(k) for k in fields if k not in ('turn', 'depth', 'level')},
                             **{k: (row.get('final') or {}).get(k) for k in ('turn', 'depth', 'level')}})

    with (target / 'town-purchases.csv').open('w', newline='') as stream:
        fields = ['cell', 'profile', 'race', 'class', 'shop_index', 'item', 'transactions', 'units', 'gold']
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for record in sorted(records, key=cell_key):
            for item in (record.get('town_activity') or {}).get('items', []):
                writer.writerow({'cell': cell_key(record), 'profile': record['profile'],
                                 'race': record.get('played_race'), 'class': record.get('played_class'), **item})

    with (target / 'town-returns.csv').open('w', newline='') as stream:
        fields = ['cell', 'profile', 'class', 'state_available', 'invalid_trip_records', 'town_arrivals', 'new_custom_return_goals',
                  'arrivals_after_custom_goal', 'arrivals_with_selling_note',
                  'unfinished_journeys_with_custom_goal', 'sampled_town_turns', 'sampled_dungeon_turns',
                  'application_records', 'already_rising_applications', 'new_return_goals', 'return_recommendation_records']
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for record in sorted(records, key=cell_key):
            activity = record.get('return_activity')
            if activity is not None:
                writer.writerow({'cell': cell_key(record), 'profile': record['profile'],
                                 'class': record.get('played_class'),
                                 **{name: activity.get(name) for name in fields[3:]}})
