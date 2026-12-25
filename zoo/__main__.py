"""borg-zoo command line: plan, arms, build, run, collect, site."""
import argparse
import datetime
import json
import os
import sys
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from . import catalogue as cat_mod
from . import harness, site, evidence, preflight, configuration, deaths, gamedate


def cmd_arms(args):
    exp = cat_mod.experiment(args.experiment)
    for specimen, profile in cat_mod.arms(exp):
        print(f'{specimen}:{profile}')


def cmd_preflight(args):
    cat = cat_mod.catalogue()
    exp = cat_mod.load_experiment(args.experiment, args.arm, cat)
    problems = preflight.check(exp, cat)
    for problem in problems:
        print(f'preflight: {problem}', file=sys.stderr)
    print(json.dumps({'experiment': exp['name'], 'arm': args.arm or None, 'problems': len(problems)}))
    return 1 if problems else 0


def cmd_plan(args):
    exp = cat_mod.load_experiment(args.experiment, args.arm)
    plan = cat_mod.plan(exp, args.shards)
    if args.github_output:
        with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
            out.write(f"specimens={json.dumps(plan['specimens'])}\n")
            out.write(f"builds={json.dumps(plan['builds'])}\n")
            out.write(f"runs={json.dumps(plan['runs'])}\n")
            out.write(f"name={exp['name']}\n")
            out.write(f"retain_evidence={str(bool(exp.get('retain_evidence'))).lower()}\n")
            out.write(f"max_parallel={exp.get('resource_budget', {}).get('max_parallel_jobs', 20)}\n")
            out.write(f"processes={exp.get('resource_budget', {}).get('processes_per_job', '')}\n")
    print(json.dumps({'experiment': exp['name'], 'issue': cat_mod.issue_of(exp), 'cells': plan['cells'],
                      'builds': len(plan['specimens']), 'run_jobs': len(plan['runs'])}))


def cmd_build(args):
    manifest = harness.build(args.specimen, args.harness, args.out, source=args.source, engine=args.engine, toolkit=args.toolkit,
                             worlds_source=args.worlds_source)
    print(json.dumps({'specimen': args.specimen, 'binary_sha256': manifest['binary_sha256'],
                      'compiler': manifest['compiler']}))


def cmd_run(args):
    cat = cat_mod.catalogue()
    exp = cat_mod.load_experiment(args.experiment, args.arm, cat)
    mine = cat_mod.shard(cat_mod.cells(exp, cat), args.specimen, args.shard, args.shards)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    if exp.get('game_date'):
        gamedate.install(exp['game_date'], f'{args.work}-game-date')

    def one(cell):
        keep = args.keep or exp.get('retain_evidence', False)
        record = harness.run_cell(cell, args.build, args.harness, args.work, cat, keep=keep, source=args.source, toolkit=args.toolkit,
                                  game_date=exp.get('game_date'))
        applied, requested = cat_mod.resolve_profile(cat, cell)
        record['requested_profile_settings'] = requested.get('settings', {})
        directory = Path(args.work) / cat_mod.cell_key(cell)
        configuration.capture(record, directory, out.parent / 'configurations')
        if exp.get('ccw_census'):
            from . import town_ccw
            record['ccw_census'] = town_ccw.collect(directory, record.get('specimen_ref'))
        if exp.get('retain_evidence'):
            evidence.attach(record, directory)
        print(json.dumps({k: record[k] for k in ('specimen', 'profile', 'seed', 'outcome', 'wall_seconds')}),
              flush=True)
        return record

    if exp.get('retain_evidence'):
        # A job timeout must not erase all already completed lives in its shard.
        if out.exists():
            raise ValueError(f'retained output already exists: {out}')
        collisions = [Path(args.work) / cat_mod.cell_key(cell) for cell in mine
                      if (Path(args.work) / cat_mod.cell_key(cell)).exists()]
        if collisions:
            raise ValueError(f'retained attempt already exists: {collisions[0]}')
    # Write each completed cell before waiting for any other cell. Retaining raw
    # evidence must not determine whether timeout recovery preserves results.
    death_root = Path(args.deaths) if args.deaths and deaths.enabled(exp) else None
    provenance = deaths.provenance_from_env(exp)
    keep = args.keep or exp.get('retain_evidence', False)
    index = None
    if death_root is not None:
        # Opened before play, one flushed line per finished bundle: an
        # interrupted shard still uploads an index for every bundle it
        # finished, and a shard without deaths an empty one (RULES 13).
        death_root.mkdir(parents=True, exist_ok=True)
        index = (death_root / deaths.INDEX).open('a')
    with out.open('x') as stream, ThreadPoolExecutor(max_workers=args.jobs) as pool:
        # Cells are fed to the pool as workers free up, not queued all at
        # once, so a death's replay starts soon after the death instead of
        # after every other cell: a shard cut short keeps its bundles too.
        queue = list(mine)
        cells, bundles, records, waiting, indexed = {}, {}, [], set(), {}

        def feed():
            while queue and len(waiting) < args.jobs:
                cell = queue.pop(0)
                future = pool.submit(one, cell)
                cells[future] = cell
                waiting.add(future)
        feed()
        while waiting:
            done, waiting = wait(waiting, return_when=FIRST_COMPLETED)
            for future in done:
                if future in bundles:
                    try:
                        entry = future.result()
                    except Exception as exc:  # reported per death, never dropped
                        entry = {'schema': deaths.SCHEMA, 'cell': cat_mod.cell_key(bundles[future]),
                                 'status': 'error', 'error': str(exc)}
                    index.write(json.dumps(entry, sort_keys=True) + '\n')
                    index.flush()
                    indexed[entry.get('status')] = indexed.get(entry.get('status'), 0) + 1
                    print(json.dumps({k: entry.get(k) for k in ('cell', 'status', 'error')}), flush=True)
                    continue
                try:
                    record = future.result()
                except Exception as exc:
                    cell = cells[future]
                    record = {'schema': 'borg-zoo/cell@1', **cell,
                              'harness_kind': cat['specimens']['specimens'][cell['specimen']].get('kind', 'better-borg-c'),
                              'boundary': cat_mod.boundary(cat['specimens']['specimens'][cell['specimen']]),
                              'outcome': 'harness_failure', 'error': repr(exc),
                              'cap': cat['suites'][cell['suite']]['cap'],
                              'final': {}, 'first_turn_at_depth': {}, 'wall_seconds': None}
                    if exp.get('retain_evidence'):
                        evidence.attach(record, Path(args.work) / cat_mod.cell_key(cell))
                records.append(record)
                stream.write(json.dumps(record, sort_keys=True) + '\n')
                stream.flush()
                if index is not None and deaths.wanted(record):
                    # Natural deaths are replayed with full logs into death
                    # bundles for the cemetery (borg-zoo#176), after their
                    # records are written.
                    bundle = pool.submit(deaths.bundle, record, cells[future], args.build, cat,
                                         death_root, provenance, keep=keep)
                    bundles[bundle] = cells[future]
                    waiting.add(bundle)
            feed()
    if index is not None:
        index.close()
    summary = ', '.join(f'{n} {status}' for status, n in sorted(indexed.items())) or 'none'
    print(f'{len(records)} cells -> {out}' + (f'; death bundles indexed in {death_root}: {summary}' if index else ''))


def cmd_collect(args):
    cat = cat_mod.catalogue()
    exp = cat_mod.load_experiment(args.experiment, args.arm, cat)
    expected = {cat_mod.cell_key(c) for c in cat_mod.cells(exp, cat)}
    records = {}
    for path in sorted(Path(args.cells).rglob('*.jsonl')):
        for line in path.read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                records[cat_mod.cell_key(r)] = r
    missing = sorted(expected - set(records))
    for key in missing:
        suite, specimen, profile, seed = key.split('/')
        records[key] = {'schema': 'borg-zoo/cell@1', 'suite': suite, 'specimen': specimen,
                        'profile': profile, 'seed': int(seed),
                        'harness_kind': cat['specimens']['specimens'][specimen].get('kind', 'better-borg-c'),
                        'boundary': cat_mod.boundary(cat['specimens']['specimens'][specimen]),
                        'command_stream_profile': cat['specimens']['specimens'][specimen].get('command_stream_profile'),
                        'outcome': 'harness_failure',
                        'error': 'no record collected (job failed or was cancelled)',
                        'final': {}, 'first_turn_at_depth': {}, 'cap': cat['suites'][suite]['cap']}
    from . import borgrs
    checked = {name for name in exp['specimens'] if borgrs.loop_checks(cat['specimens']['specimens'][name])}
    if checked:
        borgrs.flag_key_outliers([r for r in records.values() if r.get('specimen') in checked])
    target = Path(args.results) / exp['name'] / args.run_id
    target.mkdir(parents=True, exist_ok=False)
    configuration.collect(records.values(), args.cells, target)
    with (target / 'cells.jsonl').open('w') as f:
        for key in sorted(records, key=lambda k: (k.split('/')[0], exp['specimens'].index(k.split('/')[1]),
                                                   exp['profiles'].index(k.split('/')[2]), int(k.split('/')[3]))):
            f.write(json.dumps(records[key], sort_keys=True) + '\n')
    used = {
        'harness': cat['specimens']['harness'],
        'specimens': {k: cat['specimens']['specimens'][k] for k in exp['specimens']},
        'profiles': {k: {**cat['profiles'][k], 'sha256': cat_mod.profile_sha256(cat['profiles'][k])}
                     for k in exp['profiles']},
        'suites': {k: cat['suites'][k] for k in exp['suites']},
    }
    env = {'compilers': sorted({r.get('compiler') for r in records.values() if r.get('compiler')}),
           'platforms': sorted({r.get('platform') for r in records.values() if r.get('platform')}),
           # Parametrized-Borg #855: an `ltr` build plays other games from the same seed; absent = built before the key.
           'arg_orders': sorted({r.get('arg_order') for r in records.values() if r.get('arg_order')})}
    meta = {'schema': 'borg-zoo/run@1', 'run_id': args.run_id, 'run_url': args.run_url,
            'completed': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M UTC'),
            'zoo_commit': args.zoo_commit, 'experiment': exp, 'catalogue': used,
            'environment': env, 'missing_cells': len(missing)}
    (target / 'meta.json').write_text(json.dumps(meta, indent=2, sort_keys=True) + '\n')
    if exp.get('retain_evidence'):
        evidence.write_indexes(target, list(records.values()))
    if exp.get('ccw_census'):
        from . import town_ccw
        town_ccw.publish(target, records.values())
    print(json.dumps({'run': str(target), 'cells': len(records), 'missing': len(missing)}))


def cmd_site(args):
    n = site.build_site(args.results, args.out)
    print(f'{n} runs -> {args.out}')


def main(argv=None):
    import sys
    args_in = sys.argv[1:] if argv is None else list(argv)
    if args_in[:1] == ['define']:
        from . import define
        return define.main(args_in[1:])
    if args_in[:1] == ['autopilot']:
        from . import autopilot
        return autopilot.main(args_in[1:])
    if args_in[:1] == ['ci']:
        from . import ci
        return ci.main(args_in[1:])
    p = argparse.ArgumentParser(prog='python -m zoo', description=__doc__)
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('define', help='generate or check experiment files from YAML')
    s = sub.add_parser('arms', help='list the arms of an experiment, one SPECIMEN:PROFILE per line')
    s.add_argument('--experiment', required=True)
    s = sub.add_parser('preflight', help='validate the experiment and required pinned inputs')
    s.add_argument('--experiment', required=True)
    s.add_argument('--arm', default='', help='SPECIMEN:PROFILE, as for plan')
    s = sub.add_parser('plan', help='expand an experiment into build and shard jobs')
    s.add_argument('--experiment', required=True)
    s.add_argument('--shards', type=int, default=4, help='default number of run shards per specimen')
    s.add_argument('--arm', default='', help='run one arm only, SPECIMEN:PROFILE; the experiment name stays its tag')
    s.add_argument('--github-output', action='store_true')
    s = sub.add_parser('build')
    s.add_argument('--specimen', required=True)
    s.add_argument('--harness', default=None, help='better-borg-c checkout at the pinned harness commit')
    s.add_argument('--source', default=None, help='borg-rs or Mandos checkout at the specimen ref')
    s.add_argument('--out', required=True)
    s.add_argument('--worlds-source', default=None, help='checkout at the specimen\'s worlds_from ref (borg-zoo#945)')
    s.add_argument('--engine', default=None, help='official Neo engine checkout for neo-original')
    s.add_argument('--toolkit', default=None, help='pinned original-Neo measurement toolkit checkout')
    s = sub.add_parser('run')
    s.add_argument('--experiment', required=True)
    s.add_argument('--specimen', required=True)
    s.add_argument('--shard', type=int, default=0)
    s.add_argument('--shards', type=int, default=1)
    s.add_argument('--build', required=True)
    s.add_argument('--harness', default=None)
    s.add_argument('--work', required=True)
    s.add_argument('--out', required=True)
    s.add_argument('--jobs', type=int, default=os.cpu_count() or 1)
    s.add_argument('--arm', default='', help='SPECIMEN:PROFILE, as for plan')
    s.add_argument('--keep', action='store_true',
                   help='keep local attempt logs; retain_evidence controls Actions raw artifacts')
    s.add_argument('--deaths', default=None,
                   help='replay natural deaths with full logs into cemetery death bundles here (borg-zoo#176)')
    s.add_argument('--source', default=None, help='installed Mandos checkout at the specimen ref (Mandos specimens)')
    s.add_argument('--toolkit', default=None, help='pinned original-Neo measurement toolkit checkout')
    s = sub.add_parser('collect', help='archive collected cells and record missing attempts')
    s.add_argument('--experiment', required=True)
    s.add_argument('--cells', required=True)
    s.add_argument('--results', required=True)
    s.add_argument('--run-id', required=True)
    s.add_argument('--arm', default='', help='SPECIMEN:PROFILE, as for plan')
    s.add_argument('--run-url', default='')
    s.add_argument('--zoo-commit', default='')
    s = sub.add_parser('site')
    s.add_argument('--results', required=True)
    s.add_argument('--out', required=True)
    args = p.parse_args(argv)
    return {'arms': cmd_arms, 'preflight': cmd_preflight, 'plan': cmd_plan, 'build': cmd_build, 'run': cmd_run, 'collect': cmd_collect, 'site': cmd_site}[args.cmd](args)


if __name__ == '__main__':
    sys.exit(main())
