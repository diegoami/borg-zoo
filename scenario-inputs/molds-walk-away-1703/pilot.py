"""Measure borg-reborn-rs #1703 (walk away from never-moving monsters) and
#1705 (the stair bounce) on original higher-level dungeon saves in a world of
molds."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import runpy
import subprocess

HERE = Path(__file__).resolve().parent
RUNNER = runpy.run_path(str(HERE.parent/'later-inventory-paired'/'run.py'))
NATIVE = RUNNER['REPLAY']
UNLISTED = 'caution_walk_away_unlisted'
WALK_AWAY = 'caution_walk_away_immobile'
BOUNCE = 'stairs_bounce_without_upstair'
BEFORE_LIST = HERE/'before'/'scary_monsters.txt'
BEFORE_LIST_SHA256 = 'f35bfc49af22ee19a1ea0270d2ed471595bf3104813fc69891312d0fccece75c'
# ship: the PR as shipped (the four molds listed, unlisted never-movers, the bounce).
# nobounce: as shipped without the stair bounce (#1705).
# listonly: the molds listed, no unlisted rule (the bounce on).
# before: the play of track-p 3916bf7f (its list, no unlisted rule, no bounce).
ARMS = {
    'ship': {'set': {}, 'list': None},
    'nobounce': {'set': {BOUNCE: 0}, 'list': None},
    'listonly': {'set': {UNLISTED: 0}, 'list': None},
    'before': {'set': {UNLISTED: 0, BOUNCE: 0}, 'list': BEFORE_LIST},
}


def replay(source, output, case, cap, saved, gold, arm, env):
    spec = ARMS[arm]
    expected = spec['set'].get(UNLISTED, 1)
    cell_env = dict(env)
    if spec['set']:
        cell_env['PBORG_SET'] = ';'.join(f'borg_param_{key}={value}' for key, value in spec['set'].items())
    if spec['list'] is not None:
        cell_env['BORG_SCARY_LIST'] = str(spec['list'])
    case_dir = output/arm/case['id']
    case_dir.mkdir(parents=True)
    # The shared runner checks the unlisted switch's native value for every arm.
    result = RUNNER['run_cell'](source, output/arm, case, 'ship', saved, gold,
                                {'parameter': UNLISTED, 'ship': expected, 'turn_budget': cap}, cell_env)
    trace = case_dir/'ship'/'run'
    result.update(arm=arm, trace=str(trace.relative_to(output)))
    if 'error' in result:
        return result
    params = {row['name']: row['value'] for row in NATIVE['read_json'](trace/'params-core.json')}
    result['walk_away_settings'] = {key: params.get(key) for key in (WALK_AWAY, UNLISTED, BOUNCE)}
    if result['walk_away_settings'] != {WALK_AWAY: 1, UNLISTED: expected, BOUNCE: spec['set'].get(BOUNCE, 1)}:
        result['error'] = 'observed native walk-away settings differ'
        return result
    config = dict(line.split('=', 1) for line in (trace/'config.txt').read_text().splitlines() if '=' in line)
    shipped_list = NATIVE['digest'](source/'harness'/'scary_monsters.txt')
    want_list = BEFORE_LIST_SHA256 if spec['list'] is not None else shipped_list
    result['scary_list_sha256'] = config.get('borg_scary_list_sha256')
    if result['scary_list_sha256'] != want_list:
        result['error'] = 'observed scary list differs'
        return result
    world = Path(env['BORG_WORLD'])
    result['world'] = {key: config.get(key) for key in
                       ('borg_world', 'borg_world_sha256', 'borg_world_data_sha256')}
    if (result['world']['borg_world'] != world.stem
            or result['world']['borg_world_sha256'] != NATIVE['digest'](world)
            or not result['world']['borg_world_data_sha256']):
        result['error'] = 'observed native world differs'
        return result
    messages = trace/'messages.log'
    text = messages.read_text(errors='replace') if messages.exists() else ''
    result['notes'] = {
        'walk_away_steps': text.count('# Walk-away step from the '),
        'walk_away_stairs': text.count(' on a staircase, leaving '),
        'walk_away_cornered': text.count('with no square out of its reach'),
        'held_cure_immobile_confuser': text.count('Not fixing Confusion next to an immobile confuser'),
        'stair_bounces': text.count('# No up stairs known: down and straight back up'),
        'stair_bounces_back': text.count('# Stair bounce: back up'),
        'molds_created': sum(text.count(f"# Creating a monster '{name}'") for name in (
            'grey mold', 'yellow mold', 'brown mold', 'green mold', 'disenchanter mold', 'hairy mold',
            'red mold', 'shimmering mold', 'death mold')),
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('shard', type=int)
    parser.add_argument('--shards', type=int, default=2)
    parser.add_argument('--cohort', default='cohort.json')
    parser.add_argument('--arms', default=','.join(ARMS))
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--world', type=Path, required=True)
    parser.add_argument('--world-sha256', required=True)
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    study = NATIVE['read_json'](HERE/args.cohort)
    arms = args.arms.split(',')
    if not set(arms) <= set(ARMS) or not 0 <= args.shard < args.shards:
        raise ValueError('unknown arm or shard')
    if subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=source, text=True).strip() != study['source']:
        raise ValueError('wrong specimen checkout')
    if NATIVE['digest'](BEFORE_LIST) != BEFORE_LIST_SHA256:
        raise ValueError('the before arm\'s scary list differs')
    world = args.world.resolve()
    if NATIVE['digest'](world) != args.world_sha256:
        raise ValueError('world config differs from the requested hash')
    output.mkdir()
    env = NATIVE['build_environment'](source, output)
    env.update(RUN_TIMEOUT_SECONDS='1050', STALL_TIMEOUT_SECONDS='120', BORG_WORLD=str(world))
    failures = []
    with (output/'cells.jsonl').open('x') as ledger, ThreadPoolExecutor(max_workers=2) as pool:
        futures = {}
        for case in study['cases'][args.shard::args.shards]:
            saved = output/f'{case["id"]}.save'
            gold = RUNNER['download'](case, saved)
            for arm in arms:
                job = pool.submit(replay, source, output, case, study['turn_budget'], saved, gold, arm, env)
                futures[job] = case, arm
        for future in as_completed(futures):
            case, arm = futures[future]
            try:
                result = future.result()
            except (OSError, ValueError, KeyError) as error:
                result = {'case': case, 'arm': arm, 'error': str(error)}
            ledger.write(json.dumps(result)+'\n')
            ledger.flush()
            if 'error' in result:
                failures.append(f'{case["id"]}/{arm}')
            print(case['id'], arm, result.get('error', (result.get('process') or {}).get('status')), flush=True)
    if failures:
        raise SystemExit(f'Unqualified cells: {", ".join(failures)}')


if __name__ == '__main__':
    main()
