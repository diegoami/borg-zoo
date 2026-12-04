import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zoo import catalogue as cat_mod  # noqa: E402
from zoo import borgrs, harness, landing, mandos, neo_original, site, stall, stats  # noqa: E402
from zoo.__main__ import main  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def cell(specimen, seed, outcome, max_depth=3, turn=20000, profile='default', trace=None,
         cap=20000):
    return {'schema': 'borg-zoo/cell@1', 'suite': 'smoke', 'specimen': specimen, 'profile': profile,
            'seed': seed, 'outcome': outcome, 'cap': cap,
            'final': {'turn': turn, 'max_depth': max_depth, 'max_level': 5},
            'first_turn_at_depth': {'2': 1000} if max_depth >= 2 else {},
            'trace_sha256': trace}


class CatalogueTest(unittest.TestCase):
    def test_every_experiment_validates(self):
        cat = cat_mod.catalogue()  # once: loading it per experiment took ten minutes (borg-zoo#826)
        for path in [*(ROOT / 'experiments').glob('*.json'), *(ROOT / 'smoke').glob('*.json')]:
            exp = cat_mod.experiment(path, cat)
            self.assertTrue(cat_mod.cells(exp, cat))

    def test_specimen_refs_are_full_shas(self):
        cat = cat_mod.catalogue()
        self.assertEqual(len(cat['specimens']['harness']['commit']), 40)
        for spec in cat['specimens']['specimens'].values():
            self.assertEqual(len(spec['ref']), 40)

    def test_profile_text_and_expected_options(self):
        profile = {'settings': {'borg_plays_risky': True, 'borg_uses_swaps': False, 'borg_enchant_limit': 9}}
        self.assertEqual(cat_mod.profile_text(profile),
                         'borg_enchant_limit = 9\nborg_plays_risky = TRUE\nborg_uses_swaps = FALSE\n')
        self.assertEqual(cat_mod.expected_options(profile),
                         {'borg_plays_risky': 1, 'borg_uses_swaps': 0, 'borg_enchant_limit': 9})
        self.assertNotEqual(cat_mod.profile_sha256(profile), cat_mod.profile_sha256({'settings': {}}))

    def test_shards_partition_each_specimen(self):
        exp = cat_mod.experiment(ROOT / 'experiments/switches-early.json')
        cells = cat_mod.cells(exp)
        for specimen in exp['specimens']:
            mine = [c for c in cells if c['specimen'] == specimen]
            dealt = [c for i in range(4) for c in cat_mod.shard(cells, specimen, i, 4)]
            self.assertEqual(sorted(map(cat_mod.cell_key, dealt)), sorted(map(cat_mod.cell_key, mine)))

    def test_unknown_names_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / 'bad.json'
            bad.write_text(json.dumps({'name': 'x', 'specimens': ['nope'], 'profiles': ['default'],
                                       'suites': ['smoke'], 'control': 'nope'}))
            with self.assertRaises(ValueError):
                cat_mod.experiment(bad)


class ShippedBaseTest(unittest.TestCase):
    SHIPPED = ('# comment borg_uses_swaps = TRUE\nborg_uses_swaps = TRUE\nborg_plays_risky = FALSE\n\n'
               '[BEGIN FORMULA SECTION]\nPower\n[\n]\n[END FORMULA SECTION]\n')

    def test_shipped_overrides_and_inserts_before_formulas(self):
        profile = {'base': 'shipped', 'settings': {'borg_uses_swaps': False, 'borg_uses_dynamic_calcs': True}}
        text = cat_mod.profile_text(profile, self.SHIPPED)
        self.assertIn('\nborg_uses_swaps = FALSE\n', text)
        self.assertIn('# comment borg_uses_swaps = TRUE', text)
        self.assertLess(text.index('borg_uses_dynamic_calcs = TRUE'), text.index('[BEGIN FORMULA SECTION]'))
        self.assertIn('[END FORMULA SECTION]', text)

    def test_shipped_requires_the_file(self):
        with self.assertRaises(ValueError):
            cat_mod.profile_text({'base': 'shipped', 'settings': {}})

    def test_shipped_profile_without_settings_is_the_file(self):
        self.assertEqual(cat_mod.profile_text({'base': 'shipped', 'settings': {}}, self.SHIPPED), self.SHIPPED)


class SeedSetTest(unittest.TestCase):
    def test_rule_suites_are_deterministic_disjoint_and_in_range(self):
        a, b = cat_mod.catalogue()['suites'], cat_mod.catalogue()['suites']
        self.assertEqual(a['dev-2000']['seeds'], b['dev-2000']['seeds'])
        owner = {}
        for name, suite in a.items():
            self.assertEqual(len(suite['seeds']), len(set(suite['seeds'])), name)
            for seed in suite['seeds']:
                self.assertTrue(1 <= seed <= cat_mod.SEED_MAX, (name, seed))
                if 'seed_rule' in suite:
                    self.assertNotIn(seed, owner, (name, seed, owner.get(seed)))
                owner.setdefault(seed, name)
        self.assertEqual(len(a['dev-2000']['seeds']), 2000)

    def test_classes_1800_200k_doubles_the_cap_on_fresh_disjoint_seeds(self):
        suites = cat_mod.catalogue()['suites']
        base, deep = suites['classes-1800'], suites['classes-1800-200k']
        self.assertEqual(deep['cap'], base['cap'] * 2)
        self.assertEqual(len(deep['seeds']), len(base['seeds']))
        self.assertEqual(deep['characters'], base['characters'])
        self.assertFalse(set(deep['seeds']) & set(base['seeds']))  # rule suites never overlap
        exp = cat_mod.experiment(ROOT / 'experiments/classes-200k-best.json')
        self.assertEqual(exp['specimens'], ['4.2.6'])  # the recommended mix is measured separately: see below
        self.assertEqual(len(cat_mod.cells(exp)), 3600)
        exp = cat_mod.experiment(ROOT / 'experiments/classes-200k-recommended.json')
        self.assertEqual(exp['profiles'], ['munchkin-class'])  # renamed from default at the mode cutoff (#54): same game here
        self.assertEqual(len(cat_mod.cells(exp)), 1800)

    def test_every_suite_declares_a_role(self):
        for name, suite in cat_mod.catalogue()['suites'].items():
            self.assertIn(suite.get('role'), ('pilot', 'development', 'confirmation', 'sealed'), name)

    def test_sealed_suite_needs_the_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'x.json'
            exp = {'name': 'x', 'specimens': ['4.2.6'], 'profiles': ['default'],
                   'suites': ['sealed-2000'], 'control': '4.2.6'}
            path.write_text(json.dumps(exp))
            with self.assertRaises(ValueError):
                cat_mod.experiment(path)
            path.write_text(json.dumps({**exp, 'unsealed_by_owner': '2026-12-01: final claim on X'}))
            self.assertTrue(cat_mod.experiment(path))


class CharacterTest(unittest.TestCase):
    class FakeRunner:
        @staticmethod
        def birth_keys(random_birth=False):
            return 'key space\nkey a\nkey a\nkey a\nkey enter\nkey enter\nkey C-z\n'

    def test_assigned_suite_covers_every_class_and_race(self):
        suite = cat_mod.catalogue()['suites']['classes-1800']
        chars = [cat_mod.character(suite, seed) for seed in suite['seeds']]
        classes = {c for _, c in chars}
        self.assertEqual(classes, set(cat_mod.CLASSES))
        for cls in cat_mod.CLASSES:
            mine = [r for r, c in chars if c == cls]
            self.assertEqual(len(mine), 200)
            self.assertEqual({*mine}, set(cat_mod.RACES))

    def test_birth_input_double_taps(self):
        keys = harness.birth_input(self.FakeRunner, 'Dwarf', 'Priest')
        self.assertTrue(keys.startswith('key space\nkey f\nkey f\nkey d\nkey d\nkey a\nkey enter\n'))
        self.assertEqual(harness.birth_input(self.FakeRunner, 'Human', 'Warrior'), self.FakeRunner.birth_keys())
        self.assertIn('key o\nkey o\nkey m\nkey m\n', harness.birth_input(self.FakeRunner, 'Kobold', 'Blackguard'))

    def test_wrong_character_is_a_config_error(self):
        rec = harness.summarise({'specimen': 's', 'profile': 'p', 'suite': 'x', 'seed': 1,
                                 'race': 'Dwarf', 'class': 'Priest'},
                                {'outcome': 'turn_cap', 'states': [{'kind': 'turn_cap', 'turn': 9}]},
                                'CHARACTER Measure Human Warrior\nBORG_OPTIONS borg_x=0\n', {'settings': {}},
                                {'ref': 'a' * 40}, {'cap': 9, 'birth': 'assigned'}, {})
        self.assertEqual(rec['outcome'], 'config_error')
        self.assertEqual((rec['played_race'], rec['played_class']), ('Human', 'Warrior'))

    def test_by_class_table(self):
        exp = {'suites': ['s'], 'specimens': ['a'], 'profiles': ['p']}
        cells = [{'suite': 's', 'specimen': 'a', 'profile': 'p', 'played_class': k, 'outcome': o}
                 for k, o in (('Mage', 'death'), ('Mage', 'turn_cap'), ('Warrior', 'turn_cap'))]
        rows = stats.by_character(exp, cells, 'class')['s']
        self.assertEqual([(r['value'], r['arms'][0]['deaths'], r['arms'][0]['n']) for r in rows],
                         [('Mage', 1, 2), ('Warrior', 0, 1)])


class HarnessParsingTest(unittest.TestCase):
    def test_options_mismatch_becomes_config_error(self):
        trace = 'CHARACTER x\nBORG_OPTIONS borg_plays_risky=0 borg_uses_swaps=1\n'
        profile = {'settings': {'borg_plays_risky': True}}
        spec = {'ref': 'a' * 40}
        suite = {'cap': 20000, 'birth': 'fixed'}
        result = {'outcome': 'turn_cap', 'states': [{'kind': 'turn_cap', 'turn': 20000, 'max_depth': 2}]}
        rec = harness.summarise({'specimen': 's', 'profile': 'p', 'suite': 'smoke', 'seed': 1},
                                result, trace, profile, spec, suite, {})
        self.assertEqual(rec['outcome'], 'config_error')
        self.assertIn('borg_plays_risky', rec['config_error'])

    def test_matching_options_keep_outcome_and_depth_marks(self):
        trace = 'BORG_OPTIONS borg_plays_risky=1\n'
        states = [{'kind': 'progress', 'turn': 500, 'max_depth': 1},
                  {'kind': 'progress', 'turn': 900, 'max_depth': 3},
                  {'kind': 'death', 'turn': 1200, 'max_depth': 3}]
        rec = harness.summarise({'specimen': 's', 'profile': 'p', 'suite': 'smoke', 'seed': 1},
                                {'outcome': 'death', 'states': states}, trace,
                                {'settings': {'borg_plays_risky': True}}, {'ref': 'a' * 40},
                                {'cap': 20000, 'birth': 'fixed'}, {})
        self.assertEqual(rec['outcome'], 'death')
        self.assertEqual(rec['first_turn_at_depth'], {'1': 500, '2': 900, '3': 900})
        self.assertEqual(rec['boundary'], 'exact')

    def test_milestones_uses_the_last_sampled_state(self):
        states = [{'turn': 2000, 'max_depth': 1, 'level': 2, 'max_level': 2},
                  {'turn': 4000, 'max_depth': 2, 'level': 4, 'max_level': 4},
                  {'turn': 8000, 'max_depth': 2, 'level': 6, 'max_level': 7}]
        rows = harness.milestones(states, cap=8000, fractions=(0.5, 1.0))
        self.assertEqual(rows, [{'turn': 4000, 'level': 4, 'max_depth': 2},
                                {'turn': 8000, 'level': 7, 'max_depth': 2}])
        self.assertEqual(harness.milestones([], cap=8000, fractions=(0.5,)),
                         [{'turn': 4000, 'level': None, 'max_depth': None}])


class PlayHashTest(unittest.TestCase):
    def test_config_lines_do_not_change_the_play_hash(self):
        a = 'CHARACTER x\nBORG_OPTIONS borg_plays_risky=0\nACTIVE_OPTIONS a=1\nSTATE progress turn=5\n'
        b = 'CHARACTER x\nBORG_OPTIONS borg_plays_risky=1\nACTIVE_OPTIONS a=1\nSTATE progress turn=5\n'
        c = 'CHARACTER x\nBORG_OPTIONS borg_plays_risky=1\nACTIVE_OPTIONS a=1\nSTATE progress turn=6\n'
        self.assertEqual(harness.play_sha256(a), harness.play_sha256(b))
        self.assertNotEqual(harness.play_sha256(b), harness.play_sha256(c))
        self.assertTrue(stats.same_play({'play_sha256': 'p', 'trace_sha256': 'x'},
                                        {'play_sha256': 'p', 'trace_sha256': 'y'}))


class BorgRsTest(unittest.TestCase):
    def test_modern_borg_settings_must_really_be_enabled(self):
        profile = {'settings': {'borg_town_plan': 1, 'borg_trip_policy': 1, 'borg_town_risk': 2000}}
        self.assertIsNone(borgrs.check_effective({'effective_settings': dict(profile['settings'])}, profile))
        self.assertIn('borg_town_plan', borgrs.check_effective(
            {'effective_settings': profile['settings'] | {'borg_town_plan': 0}}, profile))
        self.assertIn('borg_trip_policy', borgrs.check_effective(
            {'effective_settings': {'borg_town_plan': 1, 'borg_town_risk': 2000}}, profile))
        self.assertIn('no effective_settings', borgrs.check_effective({}, profile))

    def test_config_text_sets_birth_and_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'borg.txt').write_text('borg_respawn_race = -1\nborg_respawn_class = -1\n'
                                                'borg_cheat_death = FALSE\nborg_munchkin_start = FALSE\n'
                                                'borg_munchkin_depth = 16\n')
            profile = {'settings': {'borg_munchkin_start': True, 'borg_munchkin_depth': 6}}
            text = borgrs.config_text(tmp, profile)
            self.assertIn('borg_respawn_race = 0\n', text)
            self.assertIn('borg_munchkin_start = TRUE\n', text)
            self.assertIn('borg_munchkin_depth = 6\n', text)
            self.assertIsNone(borgrs.check_config(text, profile))
            self.assertIsNotNone(borgrs.check_config('borg_munchkin_start = FALSE\n', profile))

    def test_exact_turns_and_statelog_are_opt_in_per_specimen(self):
        suite = {'cap': 20000}
        cmd = borgrs.command('/g/angband', Path('/w'), {'seed': 1}, 0, 0, suite, {})
        self.assertNotIn('-exact-turns', cmd)
        self.assertNotIn('-statelog', cmd)
        cmd = borgrs.command('/g/angband', Path('/w'), {'seed': 1}, 0, 0, suite,
                             {'exact_turns': True, 'depth_stream': True})
        self.assertIn('-exact-turns', cmd)
        self.assertEqual(cmd[cmd.index('-statelog') + 1], '/w/state.log')

    def test_reborn_specimens_declare_exact_turns_and_depth_stream(self):
        specs = cat_mod.catalogue()['specimens']['specimens']
        for name in ('4.2.6-reborn-rust', '4.2.6-reborn-c-pristine', '4.2.6-reborn-c-bbc-m7'):
            self.assertEqual(specs[name]['kind'], 'borg-rs')
            self.assertTrue(specs[name]['exact_turns'])
            self.assertTrue(specs[name]['depth_stream'])
        # Existing borg-rs specimens keep their meaning: no opt-in flags.
        self.assertNotIn('exact_turns', specs['4.2.6-rs-m0'])
        self.assertNotIn('depth_stream', specs['4.2.6-rs-m0'])

    def test_state_log_parsing_and_milestones(self):
        text = ('100 5,5 d- -\n'  # no player state yet: skipped
                '100 5,5 d0/0 hp10/10 sp0/0 f5000 au50 xp0 lv1 t- o- p0 e0 r0\n'
                '2000 6,6 d1/1 hp15/15 sp0/0 f4500 au150 xp40 lv2 t- o- p0 e0 r0\n'
                '5000 6,6 d2/2 hp20/20 sp0/0 f4000 au300 xp120 lv3 t- o- p0 e0 r0\n'
                '10000 7,7 d3/3 hp30/30 sp0/0 f3000 au900 xp500 lv5 t1:3 o- p0 e0 r0\n')
        states = borgrs.parse_state_log(text)
        self.assertEqual(len(states), 4)
        self.assertEqual(states[-1], {'turn': 10000, 'depth': 3, 'max_depth': 3, 'hp': 30, 'max_hp': 30, 'gold': 900, 'xp': 500, 'level': 5})
        self.assertEqual(borgrs.first_turns_at_depth(states, marks=(1, 2, 3)), {'1': 2000, '2': 5000, '3': 10000})
        rows = borgrs.milestones(states, cap=10000, fractions=(0.5, 1.0))
        self.assertEqual(rows, [{'turn': 5000, 'level': 3, 'max_depth': 2, 'gold': 300},
                                {'turn': 10000, 'level': 5, 'max_depth': 3, 'gold': 900}])
        self.assertEqual(borgrs.milestones([], cap=10000, fractions=(0.5,)),
                         [{'turn': 5000, 'level': None, 'max_depth': None, 'gold': None}])

    def test_level_and_hp_exposure_fields(self):
        # borg-zoo#718: first turn at a level, time at (level, depth), first turn at a max HP.
        text = ('100 5,5 d0/0 hp10/10 sp0/0 f5000 au50 xp0 lv1 t- o- p0 e0 r0\n'
                '2000 6,6 d1/1 hp15/18 sp0/0 f4500 au150 xp40 lv2 t- o- p0 e0 r0\n'
                '5000 6,6 d1/2 hp9/22 sp0/0 f4000 au300 xp120 lv3 t- o- p0 e0 r0\n'
                '8000 7,7 d0/2 hp22/22 sp0/0 f3000 au900 xp500 lv3 t- o- p0 e0 r0\n')
        states = borgrs.parse_state_log(text)
        self.assertEqual(borgrs.first_turns_at_level(states, marks=(2, 3, 4)), {'2': 2000, '3': 5000})
        self.assertEqual(borgrs.first_turns_at_max_hp(states, marks=(15, 20, 25)), {'15': 2000, '20': 5000})
        self.assertEqual(borgrs.turns_at_level_depth(states, end_turn=9000),
                         {'1,0': 1900, '2,1': 3000, '3,1': 3000, '3,0': 1000})
        # Without an end turn the last line adds nothing; a negative current HP still parses.
        self.assertEqual(borgrs.turns_at_level_depth(states), {'1,0': 1900, '2,1': 3000, '3,1': 3000})
        dying = borgrs.parse_state_log('300 1,1 d1/1 hp-3/20 sp0/0 f0 au0 xp0 lv1 t- o- p0 e0 r0\n')
        self.assertEqual((dying[0]['hp'], dying[0]['max_hp']), (-3, 20))
        self.assertEqual((borgrs.first_turns_at_level([]), borgrs.turns_at_level_depth([]),
                          borgrs.first_turns_at_max_hp([])), ({}, {}, {}))

    def test_borg_rs_specimens_reject_random_birth(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / 'bad.json'
            bad.write_text(json.dumps({'name': 'x', 'specimens': ['4.2.6-rs-m0'], 'profiles': ['default'],
                                       'suites': ['early-50-random'], 'control': '4.2.6-rs-m0'}))
            with self.assertRaises(ValueError):
                cat_mod.experiment(bad)

    def test_plan_carries_build_kind(self):
        exp = cat_mod.experiment(ROOT / 'smoke/rs-smoke.json')
        plan = cat_mod.plan(exp, 2)
        kinds = {b['specimen']: b['kind'] for b in plan['builds']}
        self.assertEqual(kinds, {'4.2.6-rs-m0-c': 'borg-rs', '4.2.6-rs-m0': 'borg-rs', '4.2.6': 'better-borg-c'})
        self.assertTrue(all('kind' in r and 'ref' in r for r in plan['runs']))

    def test_rs_m7_m8_m9_and_m10_specimens_share_their_tagged_commit_and_carries(self):
        specs = cat_mod.catalogue()['specimens']['specimens']
        for name_rust, name_c, tag, carries in (('4.2.6-rs-m7', '4.2.6-rs-m7-c', '4.2.6-impact-v7', 76),
                                                 ('4.2.6-rs-m8', '4.2.6-rs-m8-c', '4.2.6-impact-v8', 88),
                                                 ('4.2.6-rs-m9', '4.2.6-rs-m9-c', '4.2.6-impact-v9', 98),
                                                 ('4.2.6-rs-m10', '4.2.6-rs-m10-c', '4.2.6-impact-v10', 98)):
            rust, c = specs[name_rust], specs[name_c]
            self.assertEqual(rust['ref'], c['ref'])
            self.assertEqual((rust['tag'], c['tag']), (tag, tag))
            self.assertEqual((rust['carries'], c['carries']), (carries, carries))
            self.assertEqual((rust['impl'], c['impl']), ('rust', 'c'))
        self.assertNotEqual(specs['4.2.6-rs-m7']['ref'], specs['4.2.6-rs-m8']['ref'])
        self.assertNotEqual(specs['4.2.6-rs-m8']['ref'], specs['4.2.6-rs-m9']['ref'])
        self.assertNotEqual(specs['4.2.6-rs-m9']['ref'], specs['4.2.6-rs-m10']['ref'])
        for name in ('rs-m7-smoke', 'rs-m8-smoke', 'rs-m9-smoke', 'rs-m10-smoke'):
            exp = cat_mod.experiment(ROOT / f'smoke/{name}.json')
            self.assertTrue(cat_mod.cells(exp))

    def test_bbc_m8_matches_rs_m8s_tag_and_carries(self):
        specs = cat_mod.catalogue()['specimens']['specimens']
        bbc, rs = specs['4.2.6-bbc-m8'], specs['4.2.6-rs-m8']
        self.assertEqual((bbc['tag'], bbc['carries']), ('4.2.6-impact-v8', 88))
        self.assertEqual((bbc['tag'], bbc['carries']), (rs['tag'], rs['carries']))
        self.assertNotEqual(bbc['ref'], rs['ref'])  # same milestone, different repositories
        exp = cat_mod.experiment(ROOT / 'smoke/m8-smoke.json')
        self.assertTrue(cat_mod.cells(exp))
        exp = cat_mod.experiment(ROOT / 'experiments/classes-m8-munchkin.json')
        self.assertEqual(exp['profiles'], ['munchkin-class'])  # renamed from default at the mode cutoff (#54): same game on M8
        self.assertEqual(len(cat_mod.cells(exp)), 3600)

    def test_bbc_m9_carries_ten_more_than_m8(self):
        specs = cat_mod.catalogue()['specimens']['specimens']
        m8, m9 = specs['4.2.6-bbc-m8'], specs['4.2.6-bbc-m9']
        self.assertEqual((m9['tag'], m9['carries']), ('4.2.6-impact-v9', 98))
        self.assertEqual(m9['carries'] - m8['carries'], 10)
        exp = cat_mod.experiment(ROOT / 'smoke/m9-smoke.json')
        self.assertTrue(cat_mod.cells(exp))

    def test_bbc_m10_carries_no_new_tracker_fix(self):
        # M10 is the first milestone with zero new carries: local-only improvement units
        # and a correction to an already-carried patch, never a tracker fix of their own.
        specs = cat_mod.catalogue()['specimens']['specimens']
        m9, m10 = specs['4.2.6-bbc-m9'], specs['4.2.6-bbc-m10']
        self.assertEqual((m10['tag'], m10['carries']), ('4.2.6-impact-v10', 98))
        self.assertEqual(m10['carries'], m9['carries'])
        self.assertNotEqual(m10['ref'], m9['ref'])
        exp = cat_mod.experiment(ROOT / 'smoke/m10-smoke.json')
        self.assertTrue(cat_mod.cells(exp))

    def test_m9_m10_munchkin_is_a_confirmed_no_op_so_classes_comparison_skips_it(self):
        exp = cat_mod.experiment(ROOT / 'smoke/m9-m10-munchkin-smoke.json')
        self.assertEqual(exp['profiles'], ['munchkin-class', 'munchkin-wdr'])
        exp = cat_mod.experiment(ROOT / 'experiments/classes-m9-m10.json')
        self.assertEqual(exp['profiles'], ['default'])
        self.assertTrue(exp['pre_cutoff'].startswith('2026-11-10'))
        self.assertEqual(exp['specimens'], ['4.2.6', '4.2.6-bbc-m9', '4.2.6-bbc-m10'])
        self.assertEqual(len(cat_mod.cells(exp)), 5400)

    def test_bbc_m9_matches_rs_m9s_tag_and_carries(self):
        specs = cat_mod.catalogue()['specimens']['specimens']
        bbc, rs = specs['4.2.6-bbc-m9'], specs['4.2.6-rs-m9']
        self.assertEqual((bbc['tag'], bbc['carries']), ('4.2.6-impact-v9', 98))
        self.assertEqual((bbc['tag'], bbc['carries']), (rs['tag'], rs['carries']))
        self.assertNotEqual(bbc['ref'], rs['ref'])  # same milestone, different repositories
        exp = cat_mod.experiment(ROOT / 'smoke/rs-m9-smoke.json')
        self.assertTrue(cat_mod.cells(exp))

    def test_bbc_m10_matches_rs_m10s_tag_and_carries(self):
        specs = cat_mod.catalogue()['specimens']['specimens']
        bbc, rs = specs['4.2.6-bbc-m10'], specs['4.2.6-rs-m10']
        self.assertEqual((bbc['tag'], bbc['carries']), ('4.2.6-impact-v10', 98))
        self.assertEqual((bbc['tag'], bbc['carries']), (rs['tag'], rs['carries']))
        self.assertNotEqual(bbc['ref'], rs['ref'])  # same milestone, different repositories
        exp = cat_mod.experiment(ROOT / 'smoke/rs-m10-smoke.json')
        self.assertTrue(cat_mod.cells(exp))

    def test_no_pairing_across_harnesses(self):
        exp = cat_mod.experiment(ROOT / 'smoke/rs-smoke.json')
        cells = []
        for s in exp['specimens']:
            for seed in (11, 29):
                c = cell(s, seed, 'turn_cap')
                c['harness_kind'] = 'better-borg-c' if s == '4.2.6' else 'borg-rs'
                cells.append(c)
        rows = {r['specimen']: r for r in stats.analyse(exp, cells)['smoke'] if r['profile'] == 'default'}
        self.assertIsNotNone(rows['4.2.6-rs-m0']['vs_version'])
        self.assertIsNone(rows['4.2.6']['vs_version'])


class ModeCutoffTest(unittest.TestCase):
    """The mode cutoff (borg-zoo#54): better-borg-c fd683ced (PR 302) made
    borg_munchkin_by_class default TRUE, so the same profile name is a
    different game across it. Sides, the plan guard, and what the statistics
    and the site do about it."""

    def test_every_bbc_specimen_declares_its_cutoff_side(self):
        specs = cat_mod.catalogue()['specimens']['specimens']
        for name, s in specs.items():
            if s.get('repository') == 'diegoami/patched-borg-c' or name in ('angband-e473-original', 'angband-42cd156-original', 'angband-574b618-original'):
                self.assertIn(s.get('mode_side'), ('pre', 'post'), name)
            else:
                self.assertNotIn('mode_side', s, name)
        # Planning and presentation share the same classification, including
        # separate reborn trees and newer single-mode builds.
        for name, spec in specs.items():
            self.assertEqual(landing.specimen_side(spec), cat_mod.mode_side(spec), name)
        # the declared side agrees with what the commit-set fallback would
        # derive for better-borg-c specimens: the field wins in mode_side(),
        # so silent drift here would change which comparisons get excluded
        for name, s in specs.items():
            derived = cat_mod.mode_side({k: v for k, v in s.items() if k != 'mode_side'})
            if s.get('repository') == 'diegoami/patched-borg-c':
                self.assertEqual(s['mode_side'], derived, name)
            elif name == 'angband-e473-original':
                self.assertEqual(derived, None)  # the field is its only source
        # the harness pin is the new specimen's ref, and both are post-cutoff
        self.assertEqual(cat_mod.catalogue()['specimens']['harness']['commit'],
                         specs['4.2.6-bbc-9ca98661']['ref'])
        self.assertEqual(cat_mod.mode_side(specs['4.2.6-bbc-9ca98661']), 'post')

    def test_mode_side_falls_back_to_the_commit_set_for_old_snapshots(self):
        specs = cat_mod.catalogue()['specimens']['specimens']
        stripped = {name: {k: v for k, v in s.items() if k != 'mode_side'} for name, s in specs.items()}
        self.assertEqual(cat_mod.mode_side(stripped['4.2.6-bbc-m7']), 'pre')
        self.assertEqual(cat_mod.mode_side(stripped['4.2.6-bbc-m8']), 'post')
        self.assertEqual(cat_mod.mode_side(stripped['4.2.6-bbc-9ca98661']), 'post')

    def test_rust_mode_guard_covers_ports_but_not_other_engines(self):
        cat = cat_mod.catalogue()
        cases = [('4.2.6-rs-m0', 'pre'), ('4.2.6-rs-m7', 'pre'),
                 ('4.2.6-rs-m8', 'post'), ('4.2.6-rs-m11', 'post'),
                 ('4.2.6-rs-m13', 'post'), ('4.2.6-rs-family-buying', 'post'),
                 ('4.2.6-rs-town', 'post'), ('4.2.6-reborn-rust', None),
                 ('4.2.6-reborn-rust-g1-on', None), ('4.2.6-rs-joint-m12-d9a56f4', None)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'probe.json'
            for name, side in cases:
                spec = cat['specimens']['specimens'][name]
                self.assertEqual(cat_mod.mode_side(spec), side, name)
                exp = {'name': 'probe', 'specimens': [name], 'profiles': ['default'],
                       'suites': ['smoke'], 'control': name}
                path.write_text(json.dumps(exp))
                if side == 'post':
                    with self.assertRaisesRegex(ValueError, 'leaves the modes unnamed'):
                        cat_mod.experiment(path, cat)
                    exp['profiles'] = ['normal', 'munchkin-class']
                    path.write_text(json.dumps(exp))
                    self.assertTrue(cat_mod.experiment(path, cat))
                    exp.update(profiles=['default'], pre_cutoff='Recorded historical comparison')
                    path.write_text(json.dumps(exp))
                    self.assertTrue(cat_mod.experiment(path, cat))
                else:
                    self.assertTrue(cat_mod.experiment(path, cat))
        unknown = {'kind': 'borg-rs', 'repository': 'diegoami/borg-rs', 'ref': 'future'}
        self.assertEqual(cat_mod.mode_side(unknown), 'post')
        self.assertEqual(cat_mod.mode_side(dict(unknown, mode_side='pre')), 'pre')
        self.assertIsNone(cat_mod.mode_side(dict(unknown, play_mode='single')))

    def test_rust_cross_cutoff_pairs_are_excluded_but_same_side_pairs_remain(self):
        specs = cat_mod.catalogue()['specimens']['specimens']
        exp = {'name': 'historical-rust', 'specimens': ['4.2.6-rs-m7', '4.2.6-rs-m8'],
               'profiles': ['default'], 'control': '4.2.6-rs-m7', 'suites': ['smoke']}
        cells = [dict(cell(s, seed, 'turn_cap'), harness_kind='borg-rs')
                 for s in exp['specimens'] for seed in (11, 29)]
        rows = stats.analyse(exp, cells, specs)['smoke']
        self.assertIsNone(rows[1]['vs_version'])
        self.assertTrue(site.run_cutoff(exp, specs, '2026-11-15')[1])
        exp.update(specimens=['4.2.6-rs-m8', '4.2.6-rs-m9'], control='4.2.6-rs-m8')
        cells = [dict(cell(s, seed, 'turn_cap'), harness_kind='borg-rs')
                 for s in exp['specimens'] for seed in (11, 29)]
        self.assertIsNotNone(stats.analyse(exp, cells, specs)['smoke'][1]['vs_version'])

    def test_munchkin_class_names_only_the_class_rule(self):
        # the class rule forces the munchkin start for WDR classes: naming
        # borg_munchkin_start FALSE next to it read as a config_error on every
        # Warrior cell of bbc-explicit-smoke run 42841000338
        profile = cat_mod.catalogue()['profiles']['munchkin-class']
        self.assertEqual(profile['settings'], {'borg_munchkin_by_class': True})
        # the fixed profile plans clean, and the contradictory shape is
        # rejected at plan time
        with tempfile.TemporaryDirectory() as tmp:
            ok = Path(tmp) / 'ok.json'
            ok.write_text(json.dumps({'name': 'x', 'specimens': ['4.2.6-bbc-9ca98661'],
                                      'profiles': ['munchkin-class'], 'suites': ['smoke'],
                                      'control': '4.2.6-bbc-9ca98661'}))
            self.assertTrue(cat_mod.cells(cat_mod.experiment(ok)))
            cat = cat_mod.catalogue()
            cat['profiles']['contradictory'] = {'description': 'x',
                                                'settings': {'borg_munchkin_start': False,
                                                             'borg_munchkin_by_class': True}}
            bad = Path(tmp) / 'bad.json'
            bad.write_text(json.dumps({'name': 'x', 'specimens': ['4.2.6-bbc-9ca98661'],
                                       'profiles': ['contradictory'], 'suites': ['smoke'],
                                       'control': '4.2.6-bbc-9ca98661'}))
            with self.assertRaises(ValueError) as cm:
                cat_mod.experiment(bad, cat)
            self.assertIn('forces it for Warrior', str(cm.exception))

    def test_a_post_cutoff_experiment_must_name_a_mode_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / 'bad.json'
            bad.write_text(json.dumps({'name': 'x', 'specimens': ['4.2.6-bbc-m10'], 'profiles': ['default'],
                                       'suites': ['smoke'], 'control': '4.2.6-bbc-m10'}))
            with self.assertRaises(ValueError):
                cat_mod.experiment(bad)
            good = Path(tmp) / 'good.json'
            good.write_text(json.dumps({'name': 'x', 'specimens': ['4.2.6-bbc-m10'],
                                        'profiles': ['munchkin-class', 'normal'], 'suites': ['smoke'],
                                        'control': '4.2.6-bbc-m10', 'control_profile': 'munchkin-class'}))
            self.assertTrue(cat_mod.cells(cat_mod.experiment(good)))

    def test_a_pre_cutoff_build_rejects_profiles_naming_the_class_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / 'bad.json'
            bad.write_text(json.dumps({'name': 'x', 'specimens': ['4.2.6'], 'profiles': ['normal'],
                                       'suites': ['smoke'], 'control': '4.2.6', 'control_profile': 'normal'}))
            with self.assertRaises(ValueError) as cm:
                cat_mod.experiment(bad)
            self.assertIn('predates the mode cutoff', str(cm.exception))

    def test_the_pre_cutoff_marker_keeps_recorded_arms(self):
        exp = cat_mod.experiment(ROOT / 'experiments/classes-m9-m10.json')
        self.assertTrue(exp['pre_cutoff'])
        with tempfile.TemporaryDirectory() as tmp:
            marked = Path(tmp) / 'marked.json'
            marked.write_text(json.dumps({'name': 'x', 'specimens': ['4.2.6-bbc-m10'], 'profiles': ['default'],
                                          'suites': ['smoke'], 'control': '4.2.6-bbc-m10',
                                          'pre_cutoff': '2026-11-10 (borg-zoo#54): recorded before the cutoff'}))
            self.assertTrue(cat_mod.cells(cat_mod.experiment(marked)))

    def test_the_restarted_experiments_read_explicit_modes(self):
        for name in ('smoke/m8-smoke', 'smoke/m10-smoke', 'smoke/bbc-explicit-smoke', 'experiments/classes-explicit'):
            exp = cat_mod.experiment(ROOT / f'{name}.json')
            self.assertEqual(set(exp['profiles']), {'munchkin-class', 'normal'}, name)
            for p in exp['profiles']:
                self.assertTrue(cat_mod.mode_explicit(cat_mod.catalogue()['profiles'][p]), name)
            self.assertEqual(exp['specimens'], ['4.2.6-bbc-9ca98661'] if name.startswith(('bbc', 'classes')) else exp['specimens'])

    def test_straddling_version_pairings_are_excluded(self):
        exp = cat_mod.experiment(ROOT / 'experiments/classes-m9-m10.json')
        specs = cat_mod.catalogue()['specimens']['specimens']
        cells = [dict(cell(s, seed, 'turn_cap'), suite='classes-1800')
                 for s in exp['specimens'] for seed in (11, 29)]
        rows = {r['specimen']: r for r in stats.analyse(exp, cells, specs)['classes-1800']}
        # 4.2.6 (pre) is the control; the M9/M10 arms (post) pair nothing across the cutoff
        self.assertIsNone(rows['4.2.6-bbc-m9']['vs_version'])
        self.assertIsNone(rows['4.2.6-bbc-m10']['vs_version'])
        # an old snapshot without the mode_side field still excludes, via the commit set
        stripped = {name: {k: v for k, v in s.items() if k != 'mode_side'} for name, s in specs.items()}
        rows = {r['specimen']: r for r in stats.analyse(exp, cells, stripped)['classes-1800']}
        self.assertIsNone(rows['4.2.6-bbc-m9']['vs_version'])
        # same-side arms still pair: M9 against M10 under munchkin-class,
        # and the profiles against each other on each specimen
        exp2 = cat_mod.experiment(ROOT / 'smoke/m10-smoke.json')
        cells2 = [dict(cell(s, seed, 'turn_cap'), profile=p)
                  for s in exp2['specimens'] for p in exp2['profiles'] for seed in (11, 29)]
        rows2 = {(r['specimen'], r['profile']): r for r in stats.analyse(exp2, cells2, specs)['smoke']}
        self.assertIsNotNone(rows2[('4.2.6-bbc-m10', 'munchkin-class')]['vs_version'])
        self.assertIsNotNone(rows2[('4.2.6-bbc-m10', 'normal')]['vs_profile'])
        self.assertIsNone(rows2[('4.2.6-bbc-m9', 'munchkin-class')]['vs_version'])  # the control arm

    def test_the_site_labels_and_explains_the_cutoff(self):
        exp = cat_mod.experiment(ROOT / 'experiments/classes-m9-m10.json')
        specs = cat_mod.catalogue()['specimens']['specimens']
        pre = site.cutoff_note(exp, specs, '2026-11-08 00:00 UTC')
        self.assertIn('pre-cutoff', pre)
        self.assertIn(cat_mod.MODE_CUTOFF[:9], pre)
        # the run recorded on the cutoff date itself, on the old harness pin, is pre-cutoff too
        pre, straddles = site.run_cutoff(exp, specs, cat_mod.MODE_CUTOFF_DATE + ' 14:32 UTC', 'fc9d97cb' + '0' * 31)
        self.assertTrue(pre)
        self.assertTrue(straddles)  # the original (pre) against M9/M10 (post)
        pre, _ = site.run_cutoff(exp, specs, cat_mod.MODE_CUTOFF_DATE + ' 14:32 UTC', cat_mod.MODE_CUTOFF_HARNESS)
        self.assertTrue(pre)  # the experiment's own pre_cutoff marker forces the label
        grid = cat_mod.experiment(ROOT / 'experiments/classes-explicit.json')
        pre, straddles = site.run_cutoff(grid, specs, cat_mod.MODE_CUTOFF_DATE + ' 15:00 UTC',
                                         cat_mod.MODE_CUTOFF_HARNESS)
        self.assertFalse(pre)  # same day, new harness pin, no marker: post-cutoff
        self.assertFalse(straddles)  # one specimen, one side
        # a post-cutoff run of a same-side experiment says nothing
        exp2 = cat_mod.experiment(ROOT / 'smoke/bbc-explicit-smoke.json')
        self.assertEqual(site.cutoff_note(exp2, specs, '2026-11-11 00:00 UTC', cat_mod.MODE_CUTOFF_HARNESS), '')
        # a pre-cutoff marker forces the label regardless of the date
        exp3 = dict(exp2, pre_cutoff='2026-11-10 (borg-zoo#54): recorded before the cutoff')
        self.assertIn('pre-cutoff', site.cutoff_note(exp3, specs, '2026-11-11 00:00 UTC',
                                                     cat_mod.MODE_CUTOFF_HARNESS))


class StallTest(unittest.TestCase):
    def test_level_cycle_without_time(self):
        states = [{'kind': 'progress', 'turn': 59800, 'decisions': 16000, 'energy': 5000, 'depth': 2},
                  {'kind': 'progress', 'turn': 59893, 'decisions': 16100, 'energy': 6000, 'depth': 2},
                  {'kind': 'progress', 'turn': 59893, 'decisions': 16200, 'energy': 16000, 'depth': 1},
                  {'kind': 'progress', 'turn': 59893, 'decisions': 16300, 'energy': 26000, 'depth': 2}]
        trace = ('BORG 59893 # Munchkin Mode.  Power Climb. \n'
                 'BORG 59893 # Munchkin Mode.  Power Diving. \n'
                 'BORG 59893 # Munchkin Mode.  Power Climb. \n')
        st = stall.observer(states, trace)
        self.assertEqual(st['kind'], 'level_cycle')
        self.assertEqual((st['states_at_last_turn'], st['decisions_delta'], st['energy_delta'], st['depth_changes']),
                         (3, 200, 20000, 2))
        self.assertEqual(st['top_notes_at_last_turn'][0], ('# Munchkin Mode.  Power Climb. ', 2))

    def test_aliased_cycle_is_found_from_level_feelings(self):
        states = [{'turn': 9, 'decisions': 0, 'energy': 0, 'depth': 2},
                  {'turn': 9, 'decisions': 100, 'energy': 10000, 'depth': 2}]
        self.assertEqual(stall.observer(states, '')['kind'], 'energy_without_time')
        trace = 'BORG 9 # FEELING_DANGER:8 (+)\nBORG 9 # Fleeing level. Munchkin Mode\n'
        st = stall.observer(states, trace)
        self.assertEqual((st['kind'], st['level_feeling_notes_at_last_turn']), ('level_cycle', 1))

    def test_zero_energy_retry_and_no_decisions(self):
        same = [{'turn': 10, 'decisions': 100, 'energy': 50, 'depth': 3},
                {'turn': 10, 'decisions': 200, 'energy': 50, 'depth': 3}]
        self.assertEqual(stall.observer(same, '')['kind'], 'zero_energy_retry')
        stuck = [{'turn': 10, 'decisions': 100, 'energy': 50, 'depth': 3}]
        self.assertEqual(stall.observer(stuck, '')['kind'], 'no_decisions')

    def test_borgh_keys_without_time(self):
        keys = '100 1 3c 0\n120 1 3e 0\n120 1 3c 0\n120 1 3e 0\n'
        st = stall.borgh(keys, {'stop_reason': 'blocked', 'depth': 2})
        self.assertEqual((st['kind'], st['last_turn'], st['keys_at_last_turn']), ('keys_without_time', 120, 3))

    def test_finished_runs_carry_no_stall(self):
        rec = harness.summarise({'specimen': 's', 'profile': 'p', 'suite': 'smoke', 'seed': 1},
                                {'outcome': 'turn_cap', 'states': [{'kind': 'turn_cap', 'turn': 20000}]},
                                'BORG_OPTIONS borg_plays_risky=0\n', {'settings': {}}, {'ref': 'a' * 40},
                                {'cap': 20000, 'birth': 'fixed'}, {})
        self.assertIsNone(rec['stall'])


class LandingTest(unittest.TestCase):
    def test_forest_axis_adapts_and_draws_each_row(self):
        svg = landing.forest([('a', 0.36, (0.30, 0.43), False), ('b', 0.10, (0.07, 0.15), True),
                              ('c', None, (None, None), False)],
                             x_label='Share of runs that died', y_label='Borg version', highlight_label='other')
        self.assertEqual(svg.count('<circle'), 2 + 2)  # two rows, two legend dots
        self.assertIn('>Share of runs that died<', svg)
        self.assertIn('>Borg version<', svg)
        self.assertIn('>95% interval<', svg)
        self.assertIn('>50%<', svg)
        self.assertNotIn('>60%<', svg)

    def test_landing_answers_from_a_milestones_run(self):
        exp = cat_mod.experiment(ROOT / 'experiments/milestones-early.json')
        cells = [dict(cell(s, seed, 'death' if seed % 3 == 0 else 'turn_cap', turn=500 if seed % 3 == 0 else 100000),
                      suite='early-50', cap=100000) for s in exp['specimens'] for seed in range(1001, 1013)]
        meta = {'experiment': exp, 'run_id': 'r1', 'completed': '2026-11-08 00:00 UTC',
                'catalogue': {'specimens': cat_mod.catalogue()['specimens']['specimens'],
                              'suites': cat_mod.catalogue()['suites']}}
        page = landing.landing_page([(meta, cells, None)], [])
        self.assertNotIn('Cross-experiment summaries', page)  # the block is gone (owner, 2026-11-24)
        self.assertNotIn('Do better-borg-c', page)  # no milestone cards either
        self.assertNotIn('Which settings change early survival?', page)
        self.assertNotIn('Borg comparison charts', page)  # and no footer line
        self.assertIn('class="tab active" href="index.html"', page)

    def test_find_arm_prefers_more_seeds_over_newer(self):
        small = [dict(cell('4.2.6', s, 'turn_cap'), profile='default') for s in (1, 2)]
        big = [dict(cell('4.2.6', s, 'death' if s < 30 else 'turn_cap'), profile='default') for s in range(100)]
        newer = {'experiment': {'name': 'smoke'}, 'completed': '2026-11-09 00:00 UTC'}
        older_bigger = {'experiment': {'name': 'classes-1800'}, 'completed': '2026-11-01 00:00 UTC'}
        runs = [(newer, small, None), (older_bigger, big, None)]
        s, meta, _ = landing.find_arm(runs, '4.2.6', 'default', {})
        self.assertEqual(meta['experiment']['name'], 'classes-1800')
        self.assertEqual(s['valid'], 100)

    def test_find_arm_matches_a_specimens_earlier_name(self):
        """Results recorded before the 2026-11-08 rename use the old name (catalogue
        "formerly") - e.g. the real classes-m5 run has 1,800 "bbc-m4" cells, not
        "4.2.6-bbc-m4"; missing that silently drops the only development-scale run."""
        old_named_big = [dict(cell('bbc-m4', s, 'turn_cap'), profile='default') for s in range(1800)]
        new_named_tiny = [dict(cell('4.2.6-bbc-m4', s, 'turn_cap'), profile='default') for s in range(3)]
        runs = [({'experiment': {'name': 'm4-smoke'}, 'completed': '2026-11-09 00:00 UTC'}, new_named_tiny, None),
                ({'experiment': {'name': 'classes-m5'}, 'completed': '2026-11-08 05:05 UTC'}, old_named_big, None)]
        specs = {'4.2.6-bbc-m4': {'formerly': ['bbc-m4']}}
        s, meta, _ = landing.find_arm(runs, '4.2.6-bbc-m4', 'default', specs)
        self.assertEqual(meta['experiment']['name'], 'classes-m5')
        self.assertEqual(s['valid'], 1800)
        # no alias configured: falls back to exact match only, same as before
        self.assertEqual(landing.find_arm(runs, '4.2.6-bbc-m4', 'default', {})[0]['valid'], 3)

    def test_best_exemplar_combines_survivability_and_progress(self):
        """Best is 60% survivability + 40% normalised CL5 attainment. A setup
        stuck at DL1/level 1 is ineligible, and a small progress advantage
        cannot outweigh a large survivability deficit."""
        def arm(specimen, profile, deaths, n, depth, level):
            cells = []
            for s in range(n):
                c = cell(specimen, s, 'death' if s < deaths else 'turn_cap',
                         max_depth=depth, cap=100000, turn=100000)
                c['final']['max_level'] = level
                c['profile'] = profile
                cells.append(c)
            return ({'experiment': {'name': specimen, 'suites': ['classes-1800']},
                     'run_id': 'r1', 'completed': '2026-11-09 00:00 UTC'}, cells, None)

        runs = [arm('4.2.6', 'default', 640, 1600, 2, 5),
                arm('4.2.6-rs-stalled', 'default', 200, 1600, 1, 1),
                arm('4.2.6-rs-progress', 'default', 600, 1600, 2, 5),
                arm('4.2.6-rs-survivor', 'default', 200, 1600, 2, 5)]
        specs = cat_mod.catalogue()['specimens']['specimens']
        specs = dict(specs)
        specs['4.2.6-rs-stalled'] = {'kind': 'borg-rs', 'impl': 'rust', 'ref': 'a' * 40}
        specs['4.2.6-rs-progress'] = {'kind': 'borg-rs', 'impl': 'rust', 'ref': 'b' * 40}
        specs['4.2.6-rs-survivor'] = {'kind': 'borg-rs', 'impl': 'rust', 'ref': 'c' * 40}
        entries = landing.exemplar_entries(runs, specs, landing.DEFAULT_POLICY)
        rust = next(e for e, s, meta, arm in entries if e['specimen'].startswith('4.2.6-rs-'))
        self.assertEqual(rust['specimen'], '4.2.6-rs-survivor')
        self.assertNotIn('4.2.6-rs-stalled', [e['specimen'] for e, s, meta, arm in entries])
        self.assertIn('60% survivability', rust['note'])

    def test_card_exemplars_has_one_point_per_line_under_a_named_policy(self):
        def arm(specimen, profile, deaths, n, completed, classes=(), cap=100000):
            cells = [dict(cell(specimen, s, 'death' if s < deaths else 'turn_cap',
                               max_depth=5 if s % 2 else 1, cap=cap),
                          profile=profile, played_class=classes[s % len(classes)] if classes else None)
                     for s in range(n)]
            return ({'experiment': {'name': specimen + profile, 'suites': ['classes-1800']},
                     'run_id': 'r1', 'completed': completed}, cells, None)

        classes = ('Warrior', 'Mage')
        # the plain policy: pre-cutoff builds play their default, which has no
        # class rule; a post-cutoff default (rs-m8 here) must NOT be used
        runs = [arm('4.2.6', 'default', 640, 1600, '2026-11-09 00:00 UTC', classes),
                arm('4.2.6-bbc-m7', 'default', 480, 1600, '2026-11-09 01:00 UTC', classes),
                arm('4.2.6-rs-m6', 'default', 528, 1600, '2026-11-08 22:00 UTC', classes),
                arm('4.2.6-rs-m8', 'default', 160, 1600, '2026-11-10 22:00 UTC', classes),
                arm('neo-b3-api2-upstream', 'default', 960, 1600, '2026-11-08 20:00 UTC', classes)]
        card = landing.card_exemplars(runs)  # the no-munchkin policy is the default tab
        for name in ('Angband 4.2.6', 'better-borg-c M7 (best C)', 'borg-rs M6 (best Rust)',
                     'Neo Angband (Mandos, upstream)'):
            self.assertIn(name, card)
        cfg = next(iter(landing.chart_configs(card).values()))
        plotted = [d['name'] for d in cfg['series'][0]['data']]
        self.assertEqual(plotted, ['Angband 4.2.6', 'BBC M7', 'RS M6', 'Neo'])
        self.assertNotIn('RS M8', plotted)  # its default forces the class rule: not this tab
        self.assertEqual(cfg['series'][1]['label']['show'], True)  # the label series
        for d in cfg['series'][0]['data']:
            self.assertTrue(d['label']['offset'], d['name'])
        colors = {d['name']: d['itemStyle']['color'] for d in cfg['series'][0]['data']}
        self.assertEqual(len(set(colors.values())), 4)
        # the class pages are prominent, one per class, and named
        self.assertIn('By class', card)
        self.assertIn('class="chip" href="classes/Warrior.html"', card)
        self.assertIn('class="chip" href="classes/Mage.html"', card)
        self.assertNotIn('classes/Druid.html', card)  # no data for it: no empty page
        # every row says which mode policy it was read under
        self.assertIn('Modes', card)
        self.assertIn('munchkin start off for every class', card)
        self.assertIn('not one controlled comparison', card)  # cross-run caveat (#38 S1)
        self.assertIn('classes-1800 · 2026-11-09 00:00 UTC', card)  # run/suite/date per row (S2)
        self.assertIn('most finished cells', card)  # not "newest" (S3)
        self.assertIn('CL5 by 100,000', card)
        self.assertIsNone(landing.card_exemplars([]))

        # the munchkin tab reads the same runs under the explicit munchkin profile
        mk = [arm('4.2.6', 'munchkin-wdr', 400, 1600, '2026-11-08 00:00 UTC', classes),
              arm('4.2.6-bbc-m8', 'munchkin-wdr', 352, 1600, '2026-11-09 02:00 UTC', classes)]
        mcard = landing.card_exemplars(mk, landing.POLICY_BY_SLUG['munchkin'])
        mplotted = [d['name'] for d in
                    next(iter(landing.chart_configs(mcard).values()))['series'][0]['data']]
        self.assertEqual(mplotted, ['Angband 4.2.6', 'BBC M8'])
        self.assertIn('munchkin start for Warrior, Druid and Ranger', mcard)
        self.assertNotIn('Neo', mplotted)  # no munchkin setting on that engine

    def test_chart_configs_extracts_embedded_options_for_the_render_step(self):
        # the render-and-look step (DESIGN.md) pulls each page's chart
        # options out as pure JSON; the extraction must survive the page's
        # other script tags and give the option dict back intact
        runs = [({'experiment': {'name': 'x', 'suites': ['classes-1800']},
                  'run_id': 'r1', 'completed': '2026-11-09 00:00 UTC'},
                 [dict(cell('4.2.6', s, 'turn_cap', cap=100000), profile='default') for s in range(1600)], None)]
        card = landing.card_exemplars(runs)
        cfgs = landing.chart_configs(card)
        self.assertEqual(len(cfgs), 1)
        cfg = next(iter(cfgs.values()))
        self.assertEqual(cfg['series'][0]['data'][0]['name'], 'Angband 4.2.6')
        self.assertEqual(cfg['xAxis']['max'], 110.0)  # survivability 100% -> rate 1.0, auto max 1.1

    def test_every_emitted_chart_init_script_parses_as_js(self):
        # the charts shipped empty on the live site because a hand-built
        # selector produced querySelector("script[data-chart="h"]") - a
        # syntax error, so every init script on the page died silently.
        # Syntax-check the scripts the emitter actually writes.
        runs = [({'experiment': {'name': 'x', 'suites': ['classes-1800']},
                  'run_id': 'r1', 'completed': '2026-11-09 00:00 UTC'},
                 [dict(cell('4.2.6', s, 'turn_cap' if s % 3 else 'death', cap=100000), profile='default')
                  for s in range(1600)], None),
                ({'experiment': {'name': 'y', 'suites': ['classes-1800']},
                  'run_id': 'r2', 'completed': '2026-11-09 01:00 UTC'},
                 [dict(cell('4.2.6', s, 'turn_cap', cap=100000), profile='munchkin-wdr')
                  for s in range(1600)], None)]
        html = landing.card_exemplars(runs)
        scripts = re.findall(r'<script>(window\.addEventListener.*?)</script>', html, re.S)
        self.assertTrue(scripts)
        for script in scripts:
            with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False) as fh:
                fh.write(script)
                path = fh.name
            try:
                done = subprocess.run(['node', '--check', path], capture_output=True, text=True)
            finally:
                Path(path).unlink()
            self.assertEqual(done.returncode, 0, f'{done.stderr}\n--- script ---\n{script}')
        for dom in landing.chart_configs(html):
            self.assertIn(json.dumps(f'script[data-chart="{dom}"]'), html)

    def test_a_smoke_scale_setup_never_becomes_a_dashboard_point(self):
        # a 3-seed smoke run is a build sanity check, not evidence: it gets no
        # dot on the chart, and its legend row says why
        def arm(specimen, n, completed, suite='classes-1800'):
            cells = [dict(cell(specimen, s, 'turn_cap', cap=100000), profile='default')
                     for s in range(n)]
            return ({'experiment': {'name': specimen + suite, 'suites': [suite]},
                     'run_id': 'r1', 'completed': completed}, cells, None)

        runs = [arm('4.2.6', 1600, '2026-11-09 00:00 UTC'),
                arm('4.2.6-bbc-m7', 3, '2026-11-10 15:00 UTC', suite='smoke')]
        card = landing.card_exemplars(runs)
        cfgs = landing.chart_configs(card)
        plotted = [d['name'] for d in next(iter(cfgs.values()))['series'][0]['data']]
        self.assertEqual(plotted, ['Angband 4.2.6'])  # the smoke-scale setup is not among them
        self.assertNotIn('better-borg-c', card)  # and it gets no best-of-line row either
        self.assertEqual(landing.class_pages(runs), [])  # no pages off smoke runs either

    def test_the_exemplars_chart_never_overlaps_its_own_labels(self):
        # the readability guard: every label must sit beside its own dot
        # without covering another label - the failure that made the old
        # shape-coded chart unreadable.
        def arm(specimen, profile, deaths, n):
            cells = [dict(cell(specimen, s, 'death' if s < deaths else 'turn_cap',
                               max_depth=5 if s % 2 else 1, cap=100000), profile=profile)
                     for s in range(n)]
            return ({'experiment': {'name': specimen + profile, 'suites': ['classes-1800']},
                     'run_id': 'r1', 'completed': '2026-11-09 00:00 UTC'}, cells, None)

        runs = [arm('4.2.6', 'default', 640, 1600),
                arm('4.2.6', 'munchkin-wdr', 400, 1600),
                arm('4.2.6-bbc-m8', 'munchkin-wdr', 480, 1600),
                arm('4.2.6-rs-m8', 'munchkin-wdr', 528, 1600),
                arm('neo-b3-api2-upstream', 'default', 960, 1600)]
        card = landing.card_exemplars(runs, landing.POLICY_BY_SLUG['munchkin'])
        cfgs = landing.chart_configs(card)
        self.assertEqual(len(cfgs), 1)
        data = next(iter(cfgs.values()))['series'][0]['data']
        plotted = [d['name'] for d in data]
        self.assertEqual(sorted(plotted), ['4.2.6+munch', 'Angband 4.2.6', 'BBC M8', 'RS M8']
                         if False else ['Angband 4.2.6', 'BBC M8', 'RS M8'])
        self.assertTrue(all(d['label']['offset'] for d in data))
        self.assertTrue(all(d['label']['offset'] != [0, 0] for d in data))
        self.assertEqual(len({d['itemStyle']['color'] for d in data}), len(data))
        self.assertEqual(len({d['name'] for d in data}), len(data))

    def test_turn_snapshots_section_labels_turns_and_skips_arms_without_milestones(self):
        def arm_with_milestones(specimen, profile, n, cap, level, depth):
            cells = []
            for s in range(n):
                c = dict(cell(specimen, s, 'turn_cap', max_depth=depth, turn=cap, cap=cap),
                         profile=profile, cap=cap,
                         milestones=[{'turn': int(cap * f), 'level': level, 'max_depth': depth} for f in
                                     (0.25, 0.5, 0.75, 1.0)])
                cells.append(c)
            return cells

        runs = [({'experiment': {'name': 'classes-1800', 'suites': ['classes-1800']},
                  'run_id': 'r1', 'completed': '2026-11-09 00:00 UTC'},
                 arm_with_milestones('4.2.6', 'default', 1600, 100000, 2, 1) +
                 [dict(cell('4.2.6-rs-m6', s, 'turn_cap', cap=100000), profile='default', cap=100000)
                  for s in range(1600)],  # no milestones: no depth_stream, as the borg-rs arm has none
                 None)]
        specs = cat_mod.catalogue()['specimens']['specimens']
        points, entries = landing.exemplar_points(runs, specs, landing.DEFAULT_POLICY)
        section = landing.turn_snapshots_section(entries)
        self.assertIn('Depth and level over turns', section)
        for turn in ('25,000', '50,000', '75,000', '100,000'):
            self.assertIn(turn, section)
        self.assertIn('class-cell', section)
        cfgs = landing.chart_configs(section)
        self.assertEqual(len(cfgs), 4)
        for cfg in cfgs.values():
            plotted = [d['name'] for d in cfg['series'][0]['data']]
            self.assertEqual(sorted(plotted), ['Angband 4.2.6'])
            self.assertEqual(cfg['series'][0]['label']['show'], False)  # tiles: colors only
        self.assertEqual(landing.turn_snapshots_section([]), '')

    def test_class_pages_show_each_policy_on_a_shared_scale(self):
        def arm(classes_and_outcomes):
            cells = []
            for cls, (deaths, n) in classes_and_outcomes.items():
                cells += [dict(cell('4.2.6', s + hash(cls) % 1000, 'death' if s < deaths else 'turn_cap',
                                    max_depth=5 if s % 2 else 1, cap=100000), profile='default',
                               played_class=cls)
                          for s in range(n)]
            return ({'experiment': {'name': 'classes', 'suites': ['classes-1800']},
                     'run_id': 'r1', 'completed': '2026-11-09 00:00 UTC'}, cells, None)

        runs = [arm({'Warrior': (80, 1600), 'Mage': (1520, 1600)})]
        pages = landing.class_pages(runs)
        self.assertEqual([slug for slug, _, _ in pages], ['Warrior', 'Mage'])
        maxima = []
        for _, _, body in pages:
            self.assertIn('No munchkin start', body)
            cfgs = landing.chart_configs(body)
            self.assertTrue(cfgs)
            cfg = next(iter(cfgs.values()))
            self.assertTrue(cfg['series'][1]['label']['show'])  # full-size: labelled dots
            maxima.append((cfg['xAxis']['max'], cfg['yAxis']['max']))
        self.assertEqual(maxima[0], maxima[1])  # one shared scale, not one each
        self.assertGreater(maxima[0][1], 0)

    def test_overview_page_has_no_milestone_cards(self):
        page = landing.overview_page([])
        self.assertNotIn('class="tab active"', page)  # the charts page is no longer a tab
        self.assertIn('href="index.html">Timed runs</a>', page)
        self.assertNotIn("Do better-borg-c's fixes change early survival?", page)
        self.assertNotIn('How far has the Rust port got?', page)
        self.assertIn('Add your Borg to the zoo', page)
        self.assertIn('issues/30', page)
        self.assertIn('pull/32', page)


    def test_port_status_reads_identity_and_skips(self):
        specs = {'4.2.6': {'carries': 0, 'ref': 'a'}, '4.2.6-bbc-m1': {'carries': 2, 'ref': 'b'},
                 '4.2.6-bbc-m2': {'carries': 7, 'ref': 'c'}, '4.2.6-bbc-m3': {'carries': 34, 'ref': 'd'},
                 '4.2.6-rs-m0-c': {'kind': 'borg-rs', 'impl': 'c', 'ref': 'r0'},
                 '4.2.6-rs-m0': {'kind': 'borg-rs', 'impl': 'rust', 'ref': 'r0', 'formerly': ['rs-rust']},
                 '4.2.6-rs-m2-c': {'kind': 'borg-rs', 'impl': 'c', 'ref': 'r2'},
                 '4.2.6-rs-m2': {'kind': 'borg-rs', 'impl': 'rust', 'ref': 'r2'}}
        old = [dict(cell(s, seed, 'turn_cap'), play_sha256=f'k{seed}') for s in ('4.2.6-rs-m0-c', 'rs-rust') for seed in (1, 2)]
        new = [dict(cell(s, seed, 'turn_cap'), play_sha256=f'k{seed}{s[-1] if seed == 2 else ""}')
               for s in ('4.2.6-rs-m2-c', '4.2.6-rs-m2') for seed in (1, 2)]
        runs = [({'experiment': {'specimens': ['4.2.6-rs-m0-c', 'rs-rust']}}, old, None),
                ({'experiment': {'specimens': ['4.2.6-rs-m2-c', '4.2.6-rs-m2']}}, new, None)]
        cols = {c['n']: c for c in landing.port_status(runs, specs)}
        self.assertEqual((cols[0]['state'], cols[0]['rust']['same'], cols[0]['rust']['pairs']), ('identical', 2, 2))
        self.assertEqual(cols[1]['state'], 'skipped')
        self.assertEqual((cols[2]['state'], cols[2]['rust']['same']), ('differs', 1))
        self.assertEqual(cols[3]['state'], 'not_yet')
        self.assertIn('games identical', landing.port_diagram(list(cols.values())))


class ClassProfileTest(unittest.TestCase):
    def test_a_class_dependent_profile_resolves_per_seed(self):
        cat = cat_mod.catalogue()
        suite = cat['suites']['classes-1800']
        by_class = {}
        for seed in suite['seeds'][:18]:
            cls = cat_mod.character(suite, seed)[1]
            by_class[cls] = cat_mod.resolve_profile(cat, {'suite': 'classes-1800', 'profile': 'munchkin-wdr',
                                                          'seed': seed})[0]
        self.assertEqual(by_class['Warrior'], 'munchkin-d6')
        self.assertEqual(by_class['Ranger'], 'munchkin-d6')
        self.assertEqual(by_class['Mage'], 'default')
        self.assertEqual(cat_mod.resolve_profile(cat, {'suite': 'smoke', 'profile': 'munchkin-wdr', 'seed': 11})[0],
                         'munchkin-d6')  # fixed birth is a Warrior
        self.assertEqual(cat_mod.profile_parts(cat, 'munchkin-wdr'), ['default', 'munchkin-d6'])

    def test_a_class_dependent_profile_needs_a_known_class(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'x.json'
            path.write_text(json.dumps({'name': 'x', 'specimens': ['4.2.6'], 'profiles': ['munchkin-wdr'],
                                        'suites': ['early-50-random'], 'control': '4.2.6'}))
            with self.assertRaisesRegex(ValueError, 'random birth'):
                cat_mod.experiment(path)
def mandos_record(outcome='turn_cap', turn=100004, race='Dwarf', cls='Warrior', settings=None, **extra):
    flags = {f: False for f in mandos.FLAGS.values()}
    flags['borg.selfScum'] = True
    flags.update(settings or {})
    rec = {'schema': 'mandos/zoo-run@1', 'outcome': outcome, 'turn': turn, 'depth': 2, 'maxDepth': 3,
           'level': 6, 'maxLevel': 7, 'hp': 40, 'maxHp': 60, 'energy': 50, 'decisions': 900, 'attempts': 905,
           'loopCalls': 905, 'noCommandReplies': 5, 'causeOfDeath': 'a soldier' if outcome == 'death' else None,
           'birth': {'race': race, 'class': cls, 'raceSelection': 'assigned', 'classSelection': 'assigned'},
           'settings': flags, 'cfg': {}, 'firstDepthTurns': {'0': 0, '1': 30, '3': 5000},
           'turnCap': {'requested': 100000, 'actual': turn, 'overshoot': turn - 100000, 'exact': turn == 100000,
                       'unit': 'core_game_tick'},
           'playSha256': 'ab' * 32, 'provenance': {'bundleSha256': 'cd' * 32, 'runtime': {'node': 'v22.23.4'}},
           'metadata': {'wallTimeMs': 1000.0}, 'stall': None, 'stopped': None}
    rec.update(extra)
    return rec


class MandosTest(unittest.TestCase):
    def setUp(self):
        self.cat = cat_mod.catalogue()
        self.spec = self.cat['specimens']['specimens']['neo-b3-mandos']
        self.suite = dict(self.cat['suites']['classes-18'])
        self.cell = {'suite': 'classes-18', 'specimen': 'neo-b3-mandos', 'profile': 'default', 'seed': 42}

    def summary(self, record, profile='default', states=(), error=None):
        return mandos.summarise(dict(self.cell, profile=profile), self.spec, self.cat['profiles'][profile],
                                self.suite, record, list(states), ('Dwarf', 'Warrior'), error, 1.0)

    def test_command_names_birth_cap_settings_and_fresh_outputs(self):
        cmd = mandos.command('/src', '/b/bundle', self.cell, 'Dwarf', 'Warrior', 100000, Path('/w/run'),
                             Path('/w/settings.json'))
        self.assertEqual(cmd[:2], ['node', '/src/tools/zoo-run.mjs'])
        for flag, value in (('--bundle', '/b/bundle'), ('--seed', '42'), ('--turns', '100000'), ('--race', 'Dwarf'),
                            ('--class', 'Warrior'), ('--out', '/w/run/run.json'), ('--settings', '/w/settings.json')):
            self.assertEqual(cmd[cmd.index(flag) + 1], value)
        self.assertEqual(mandos.flags(self.cat['profiles']['plays-risky']), {'borg.playsRisky': True})

    def test_all_six_outcomes(self):
        expected = {'death': 'death', 'turn_cap': 'turn_cap', 'stalled': 'stalled', 'borg_stopped': 'borg_stopped',
                    'decision_cap': 'decision_cap', 'harness_failure': 'harness_failure'}
        for raw, zoo in expected.items():
            turn = 5000 if raw == 'death' else 100004
            rec = mandos_record(raw, turn=turn, stall={'kind': 'repeat', 'command': {'code': 'walk'}}
                                if raw == 'stalled' else None, error={'message': 'boom'} if raw == 'harness_failure'
                                else None)
            self.assertEqual(self.summary(rec)['outcome'], zoo, raw)
        self.assertEqual(self.summary(mandos_record('death', turn=5000))['cause'], 'a soldier')

    def test_missing_or_foreign_record_is_a_harness_failure(self):
        self.assertEqual(self.summary(None, error='no run.json (exit code 1)')['outcome'], 'harness_failure')
        self.assertEqual(self.summary({'schema': 'other@1', 'outcome': 'death'})['outcome'], 'harness_failure')

    def test_overshoot_is_kept_and_a_death_after_the_cap_is_alive_at_the_cap(self):
        c = self.summary(mandos_record('turn_cap', turn=101016))
        self.assertEqual((c['turn_cap']['requested'], c['turn_cap']['actual'], c['turn_cap']['overshoot']),
                         (100000, 101016, 1016))
        late = self.summary(mandos_record('death', turn=100300))
        self.assertEqual(late['outcome'], 'turn_cap')
        self.assertEqual(late['died_after_cap'], {'turn': 100300, 'cause': 'a soldier'})

    def test_effective_settings_and_character_are_checked(self):
        ok = self.summary(mandos_record(settings={'borg.playsRisky': True}), profile='plays-risky')
        self.assertIsNone(ok['config_error'])
        self.assertEqual(ok['settings_effective']['borg.playsRisky'], True)
        bad = self.summary(mandos_record(), profile='plays-risky')
        self.assertEqual(bad['outcome'], 'config_error')
        self.assertEqual(self.summary(mandos_record(race='Human'))['outcome'], 'config_error')

    def test_provenance_states_and_play_hash(self):
        c = self.summary(mandos_record())
        self.assertEqual(c['play_sha256'], 'ab' * 32)
        self.assertEqual(c['binary_sha256'], 'cd' * 32)
        self.assertEqual(c['first_turn_at_depth'], {'0': 0, '1': 30, '3': 5000})
        self.assertEqual(c['boundary'], 'after-key')
        self.assertEqual(c['final']['loop_calls'], 905)
        states = [{'kind': 'periodic', 'turn': 900, 'decisions': 100, 'depth': 1, 'energy': 0},
                  {'kind': 'periodic', 'turn': 900, 'decisions': 200, 'depth': 2, 'energy': 300}]
        st = self.summary(mandos_record('stalled', stall={'kind': 'repeat', 'command': {'code': 'walk'}}),
                          states=states)['stall']
        self.assertEqual((st['kind'], st['decisions_delta'], st['energy_delta'], st['depth_changes']),
                         ('repeat', 100, 300, 1))

    def test_unfinished_runs_are_never_deaths(self):
        cells = [dict(self.summary(mandos_record(o, turn=5000 if o == 'death' else 100004)), seed=i)
                 for i, o in enumerate(['death', 'stalled', 'borg_stopped', 'decision_cap', 'harness_failure'])]
        s = stats.arm_summary(cells)
        self.assertEqual((s['deaths'], s['valid']), (1, 1))

    def test_experiments_reject_what_mandos_cannot_do(self):
        with tempfile.TemporaryDirectory() as tmp:
            for exp, message in (({'specimens': ['neo-b3-mandos'], 'profiles': ['default'], 'suites': ['early-50-random']},
                                  'no random birth'),
                                 ({'specimens': ['neo-b3-mandos'], 'profiles': ['money-scum-5k'], 'suites': ['smoke']},
                                  'cannot apply'),
                                 ({'specimens': ['neo-b3-borg-1.4.0-beta.4'], 'profiles': ['default'],
                                   'suites': ['smoke']}, 'cannot be measured yet')):
                path = Path(tmp) / 'x.json'
                path.write_text(json.dumps({'name': 'x', 'control': exp['specimens'][0], **exp}))
                with self.assertRaisesRegex(ValueError, message):
                    cat_mod.experiment(path, self.cat)

    def test_neo_runs_are_never_paired_with_c_runs(self):
        exp = {'name': 'mixed', 'specimens': ['4.2.6', 'neo-b3-mandos'], 'profiles': ['default'],
               'suites': ['smoke'], 'control': '4.2.6'}
        cells = [dict(cell('4.2.6', s, 'death'), harness_kind='better-borg-c') for s in (11, 29, 47)]
        cells += [dict(self.summary(mandos_record('turn_cap')), suite='smoke', seed=s, specimen='neo-b3-mandos')
                  for s in (11, 29, 47)]
        rows = {r['specimen']: r for r in stats.analyse(exp, cells)['smoke']}
        self.assertIsNone(rows['neo-b3-mandos']['vs_version'])


def api2_record(specimen, outcome='turn_cap', **extra):
    lane = {'upstream': 'upstream', 'port-only': 'port-only'}
    rec = mandos_record(outcome, controllerProfile='api2-plugin', commandStreamProfile='api2-intents-v1',
                        acceptedCommands=899, commandStreamEvents=901, hostReads={'worldReads': 900},
                        crossModFlags={'bugfix.borgFixes': True}, profileLimits={'stores': 'Core'})
    rec['provenance'] = dict(rec['provenance'], commit=specimen['ref'],
                             lane={'name': lane[specimen['lane']], 'includesCTranslations': False})
    rec.update(extra)
    return rec


class NeoOriginalTest(unittest.TestCase):
    def test_boundary_and_died_after_cap(self):
        spec = {'ref': 'b' * 40, 'engine_ref': 'e' * 40, 'toolkit_ref': 't' * 40}
        suite = {'cap': 1000, 'birth': 'assigned'}
        cell = {'suite': 's', 'specimen': 'x', 'profile': 'default', 'seed': 1, 'race': 'Human', 'class': 'Warrior'}
        record = {'schema': 'neo-original/run@1', 'outcome': 'death', 'turn': 1200, 'causeOfDeath': 'a rat',
                  'provenance': {'engine': {'commit': 'e' * 40}, 'borg': {'commit': 'b' * 40}},
                  'birth': {'race': 'Human', 'class': 'Warrior'}}
        rec = neo_original.summarise(cell, spec, suite, record, None, 1.0)
        self.assertEqual(rec['boundary'], 'after-key')
        self.assertEqual(rec['outcome'], 'turn_cap')
        self.assertEqual(rec['died_after_cap'], {'turn': 1200, 'cause': 'a rat'})


class MandosApi2LaneTest(unittest.TestCase):
    def setUp(self):
        self.cat = cat_mod.catalogue()
        self.specs = self.cat['specimens']['specimens']
        self.suite = dict(self.cat['suites']['smoke'])

    def summary(self, name, record, seed=11):
        cell = {'suite': 'smoke', 'specimen': name, 'profile': 'default', 'seed': seed}
        return mandos.summarise(cell, self.specs[name], self.cat['profiles']['default'], self.suite, record, [],
                                ('Dwarf', 'Warrior'), None, 1.0)

    def test_lanes_are_exact_tag_snapshots_with_the_same_profiles(self):
        up, port = self.specs['neo-b3-api2-upstream'], self.specs['neo-b3-api2-port.2']
        self.assertEqual((up['ref'], port['ref']), ('45dee074117d8b4ef49b4b28cd26f118b167ac49',
                                                    'ca659c519de769b6eb42ef62cb0bf088d57f9772'))
        for spec in (up, port):
            self.assertEqual((spec['controller_profile'], spec['command_stream_profile']),
                             ('api2-plugin', 'api2-intents-v1'))
            self.assertNotIn('pending', spec)
        self.assertEqual(self.specs['neo-b3-mandos']['command_stream_profile'], mandos.LEGACY_STREAM)

    def test_profiles_lane_and_counters_are_kept(self):
        spec = self.specs['neo-b3-api2-port.2']
        c = self.summary('neo-b3-api2-port.2', api2_record(spec))
        self.assertEqual(c['outcome'], 'turn_cap')
        self.assertEqual((c['controller_profile'], c['command_stream_profile']), ('api2-plugin', 'api2-intents-v1'))
        self.assertEqual(c['lane']['name'], 'port-only')
        self.assertEqual((c['final']['accepted_commands'], c['final']['command_stream_events']), (899, 901))
        self.assertEqual(c['cross_mod_flags'], {'bugfix.borgFixes': True})

    def test_a_record_of_another_profile_or_commit_is_a_harness_failure(self):
        spec = self.specs['neo-b3-api2-upstream']
        legacy = mandos_record()  # no profile fields: the legacy play-session runner
        c = self.summary('neo-b3-api2-upstream', legacy)
        self.assertEqual(c['outcome'], 'harness_failure')
        self.assertIn('commandStreamProfile', c['error'])
        moved = api2_record(spec)
        moved['provenance']['commit'] = '0' * 40
        self.assertEqual(self.summary('neo-b3-api2-upstream', moved)['outcome'], 'harness_failure')
        # The legacy specimen still accepts its own records.
        self.assertEqual(mandos.profile_errors(self.specs['neo-b3-mandos'], legacy), [])
        self.assertTrue(mandos.profile_errors(self.specs['neo-b3-mandos'], api2_record(spec)))

    def test_the_lanes_pair_with_each_other_but_not_with_legacy_mandos(self):
        up, port = self.specs['neo-b3-api2-upstream'], self.specs['neo-b3-api2-port.2']
        cells = []
        for s in (11, 29, 47):
            cells.append(dict(self.summary('neo-b3-api2-upstream', api2_record(up, 'death', turn=5000), s)))
            cells.append(dict(self.summary('neo-b3-api2-port.2', api2_record(port), s)))
            legacy_spec = self.specs['neo-b3-mandos']
            cells.append(dict(mandos.summarise({'suite': 'smoke', 'specimen': 'neo-b3-mandos', 'profile': 'default',
                                                'seed': s}, legacy_spec, self.cat['profiles']['default'],
                                               self.suite, mandos_record(), [], ('Dwarf', 'Warrior'), None, 1.0)))
        exp = {'name': 'lanes', 'specimens': ['neo-b3-api2-upstream', 'neo-b3-api2-port.2', 'neo-b3-mandos'],
               'profiles': ['default'], 'suites': ['smoke'], 'control': 'neo-b3-api2-upstream'}
        rows = {r['specimen']: r for r in stats.analyse(exp, cells)['smoke']}
        self.assertEqual(rows['neo-b3-api2-port.2']['vs_version']['rescued'], 3)
        self.assertIsNone(rows['neo-b3-mandos']['vs_version'])
        # Equal hashes under different stream profiles are not identical play.
        a, b = cells[1], cells[2]
        self.assertEqual(a['play_sha256'], b['play_sha256'])
        self.assertFalse(stats.same_play(a, b))
        self.assertTrue(stats.same_play(a, dict(a)))


class SubsetSuiteTest(unittest.TestCase):
    def test_subset_keeps_the_parent_assignment(self):
        cat = cat_mod.catalogue()
        sub, parent = cat['suites']['classes-1800-warriors'], cat['suites']['classes-1800']
        self.assertEqual(len(sub['seeds']), 200)
        for seed in sub['seeds']:
            self.assertEqual(cat_mod.character(sub, seed), cat_mod.character(parent, seed))
            self.assertEqual(cat_mod.character(sub, seed)[1], 'Warrior')

    def test_seed_list_subset_keeps_parent_order_and_characters(self):
        cat = cat_mod.catalogue()
        parent = cat['suites']['classes-1800']
        chosen = [parent['seeds'][7], parent['seeds'][2], parent['seeds'][40]]
        suites = {name: s for name, s in cat_mod._load(cat_mod.ROOT / 'catalogue/suites.json')['suites'].items()
                  if name in ('classes-1800',)}
        suites['picked'] = {'description': 't', 'role': 'development', 'cap': 100000,
                            'subset': {'suite': 'classes-1800', 'seeds': chosen}}
        out = cat_mod.expand_suites(suites)
        self.assertEqual(out['picked']['seeds'], [parent['seeds'][2], parent['seeds'][7], parent['seeds'][40]])
        for seed in chosen:
            self.assertEqual(cat_mod.character(out['picked'], seed), cat_mod.character(parent, seed))

    def test_seed_list_subset_refuses_unknown_or_repeated_seeds(self):
        cat = cat_mod.catalogue()
        base = {name: s for name, s in cat_mod._load(cat_mod.ROOT / 'catalogue/suites.json')['suites'].items()
                if name in ('classes-1800',)}
        first = cat['suites']['classes-1800']['seeds'][0]
        for bad in ([1], [first, first]):
            suites = dict(base, bad={'description': 't', 'role': 'development', 'cap': 100000,
                                     'subset': {'suite': 'classes-1800', 'seeds': bad}})
            with self.assertRaises(ValueError):
                cat_mod.expand_suites(suites)

    def test_warrior_confirmation_seeds_are_fresh(self):
        cat = cat_mod.catalogue()
        mine = set(cat['suites']['warriors-600']['seeds'])
        others = {s for name, suite in cat['suites'].items() if name != 'warriors-600' for s in suite['seeds']}
        self.assertEqual(len(mine), 600)
        self.assertFalse(mine & others)

    def test_rule_suites_keep_their_frozen_seeds(self):
        # borg-zoo#532 listed a custom suite whose seeds collided with classes-1800's; the rule generator skipped them
        # and every later classes-1800 start (and the big and full tiers) changed class. Frozen at b258d945.
        import hashlib
        import json
        cat = cat_mod.catalogue()
        for name, digest in (
                ('classes-1800', '490cc72f165721710cfc1dbf2170314c999b3be005caee544158dea0971f1a78'),
                ('classes-1800-200k', 'f356979ba868866b342ccbff71f94c8276693a2069eabe06fce9408c38c5a9d5'),
                ('classes-18', 'debebef2f4fde5a74af95f64fe98affeb2e6a69c1f6cd4c4fb2a9ef2751ba347')):
            self.assertEqual(hashlib.sha256(json.dumps(cat['suites'][name]['seeds']).encode()).hexdigest(), digest, name)

    def test_external_suite_reserves_no_seeds(self):
        rule = {'description': 't', 'role': 'development', 'birth': 'assigned', 'cap': 1,
                'seed_rule': {'generator': 'sha256-v1', 'count': 5},
                'characters': {'classes': ['Warrior'], 'races': ['Human']}}
        alone = cat_mod.expand_suites({'rule': dict(rule)})['rule']['seeds']
        ext = {'description': 't', 'role': 'pilot', 'birth': 'assigned', 'cap': 1, 'seeds': [alone[0]],
               'characters': {'classes': ['Warrior'], 'races': ['Human']}}
        self.assertNotEqual(cat_mod.expand_suites({'ext': dict(ext), 'rule': dict(rule)})['rule']['seeds'], alone)
        ext['external'] = True
        self.assertEqual(cat_mod.expand_suites({'ext': dict(ext), 'rule': dict(rule)})['rule']['seeds'], alone)


class StatsTest(unittest.TestCase):
    def test_progress_score_is_the_median_of_the_combined_figure_not_two_medians(self):
        cells = [cell('a', 1, 'turn_cap', max_depth=1), cell('a', 2, 'turn_cap', max_depth=5),
                 cell('a', 3, 'turn_cap', max_depth=9)]
        cells[0]['final']['max_level'] = 20  # score 21: high level, low depth
        cells[1]['final']['max_level'] = 1   # score 6
        cells[2]['final']['max_level'] = 1   # score 10
        # sum of separate medians would be median(depth)=5 + median(level)=1 = 6; the real,
        # per-cell-then-medianed figure is different: scores sorted are 6, 10, 21 -> median 10.
        self.assertEqual(stats.progress_score(cells), 10)
        # A death still counts (how far it got, not whether it survived) - DESIGN.md "Open questions" #1.
        dead = dict(cell('a', 4, 'death'), final={'turn': 10, 'max_depth': 50, 'max_level': 50})  # score 100
        self.assertEqual(stats.progress_score(cells + [dead]), 15.5)  # scores 6,10,21,100 -> (10+21)/2
        self.assertIsNone(stats.progress_score([cell('a', 1, 'stalled')]))  # operational: excluded

    def test_milestone_progress_score_combines_per_cell_and_excludes_early_deaths(self):
        def with_milestones(c, rows):
            return dict(c, milestones=rows)

        cells = [
            with_milestones(cell('a', 1, 'turn_cap'), [{'turn': 50, 'level': 1, 'max_depth': 20}]),  # score 21
            with_milestones(cell('a', 2, 'turn_cap'), [{'turn': 50, 'level': 1, 'max_depth': 1}]),    # score 2
            with_milestones(cell('a', 3, 'death', turn=70),
                            [{'turn': 50, 'level': 3, 'max_depth': 3}]),  # died after turn 50: score 6
            with_milestones(cell('a', 4, 'death', turn=10),
                            [{'turn': 50, 'level': 9, 'max_depth': 9}]),  # died before: excluded
        ]
        rows = stats.milestone_progress_score(cells, fractions=(1.0,))
        self.assertEqual(rows, [{'fraction': 1.0, 'turn': 50, 'n': 3, 'score': 6}])  # sorted 2,6,21 -> median 6
        self.assertEqual(stats.milestone_progress_score([cell('a', 1, 'turn_cap')], fractions=(1.0,)),
                         [{'fraction': 1.0, 'turn': None, 'n': 0, 'score': None}])

    def test_cl5_uses_evidence_at_the_cutoff_and_records_unknowns(self):
        at_cap = cell('a', 1, 'turn_cap', turn=100_000, cap=100_000)
        early_death = cell('a', 2, 'death', turn=30_000)
        early_death['final']['max_level'] = 4
        later_death = dict(cell('a', 3, 'death', turn=90_000),
                           first_turn_at_level={'5': 50_000})
        after_cap = dict(cell('a', 4, 'turn_cap', turn=200_000, cap=200_000),
                         first_turn_at_level={'5': 100_001})
        timeout = dict(cell('a', 5, 'wall_timeout', turn=40_000),
                       first_turn_at_level={'5': 10_000})
        short = cell('a', 6, 'turn_cap', turn=20_000)
        short['final']['max_level'] = 4
        drained = dict(at_cap, harness_kind='borg-rs', final={'turn': 100_000, 'max_level': 4})
        after_key = dict(at_cap, final={'turn': 100_005, 'max_level': 5})
        self.assertEqual([stats.cl5_reached(c) for c in
                          (at_cap, early_death, later_death, after_cap, timeout, short,
                           drained, after_key)],
                         [True, False, True, False, True, None, None, None])
        self.assertTrue(stats.cl5_reached(dict(drained, first_turn_at_level={'5': 100_000})))
        self.assertIs(stats.cl5_reached(dict(drained, first_turn_at_level={},
                                             turns_at_level_depth={'1,1': 100_000})), False)
        self.assertIsNone(stats.cl5_reached(dict(at_cap, outcome='config_error')))
        summary = stats.arm_summary([at_cap, early_death, later_death, timeout, short])
        self.assertEqual((summary['cl5_reached'], summary['cl5_known'], summary['cl5_alive']),
                         (3, 4, 1))
        paired = stats.paired([dict(timeout, seed=1), dict(short, seed=2)],
                              [at_cap, early_death])
        self.assertEqual((paired['pairs'], paired['cl5_pairs'], paired['cl5_gained']), (1, 1, 0))

    def test_wilson_and_mcnemar(self):
        lo, hi = stats.wilson(0, 10)
        self.assertEqual(lo, 0.0)
        self.assertAlmostEqual(hi, 0.2775, places=3)
        self.assertEqual(stats.mcnemar_exact(0, 0), None)
        self.assertAlmostEqual(stats.mcnemar_exact(0, 6), 0.03125)
        self.assertEqual(stats.mcnemar_exact(3, 3), 1.0)

    def test_paired_counts(self):
        control = [cell('a', 1, 'death', turn=500), cell('a', 2, 'turn_cap', trace='x'),
                   cell('a', 3, 'death', turn=900), cell('a', 4, 'stalled')]
        arm = [cell('b', 1, 'turn_cap', max_depth=5), cell('b', 2, 'turn_cap', trace='x'),
               cell('b', 3, 'turn_cap'), cell('b', 4, 'turn_cap')]
        v = stats.paired(control, arm)
        self.assertEqual((v['pairs'], v['rescued'], v['newly_killed'], v['identical_traces']), (3, 2, 0, 1))
        self.assertEqual(v['goal_gained'], 1)

    def test_operational_outcomes_are_not_deaths(self):
        s = stats.arm_summary([cell('a', 1, 'stalled'), cell('a', 2, 'death', turn=10), cell('a', 3, 'turn_cap')])
        self.assertEqual((s['valid'], s['deaths'], s['counts']['stalled']), (2, 1, 1))

    def test_milestone_table_excludes_deaths_before_the_milestone_turn(self):
        """A death's last state is its death state. A cell that died at turn 666 on a
        20,000-turn cap must not contribute that death to the 20,000-turn row just
        because milestones() always fills all four fractions (review finding on #33:
        milestone_table counted every death at every later milestone)."""
        def with_milestones(c, rows):
            return dict(c, milestones=rows)

        cells = [
            with_milestones(cell('a', 1, 'turn_cap'), [{'turn': 50, 'level': 4, 'max_depth': 1, 'gold': 100}]),
            with_milestones(cell('a', 2, 'turn_cap'), [{'turn': 50, 'level': 6, 'max_depth': 2, 'gold': 300}]),
            with_milestones(cell('a', 3, 'death', turn=70),
                            [{'turn': 50, 'level': 2, 'max_depth': 1}]),  # died after turn 50: still counts
            with_milestones(cell('a', 4, 'death', turn=10),
                            [{'turn': 50, 'level': 1, 'max_depth': 0, 'gold': 999}]),  # died before: excluded
            dict(cell('a', 5, 'stalled'), milestones=None),  # operational: excluded
        ]
        rows = stats.milestone_table(cells, fractions=(1.0,))
        self.assertEqual(rows, [{'fraction': 1.0, 'turn': 50, 'n': 3,
                                 'median_level': 4, 'median_max_depth': 1, 'median_gold': 200}])
        self.assertEqual(stats.milestone_table([cell('a', 1, 'turn_cap')], fractions=(1.0,)),
                         [{'fraction': 1.0, 'turn': None, 'n': 0,
                           'median_level': None, 'median_max_depth': None, 'median_gold': None}])


class EndToEndTest(unittest.TestCase):
    def test_experiment_brief_uses_recorded_design_and_keeps_plan(self):
        exp = cat_mod.experiment(ROOT / 'experiments/reborn-g1-classes-1800.json')
        cat = cat_mod.catalogue()
        snapshot = {key: cat[key] for key in ('specimens', 'profiles', 'suites')}
        snapshot['specimens'] = cat['specimens']['specimens']
        snapshot['harness'] = cat['specimens']['harness']
        meta = {'experiment': exp, 'catalogue': snapshot, 'run_id': 'brief-test'}
        brief = site.experiment_brief(meta)
        self.assertIn('reach dungeon level 5', brief)
        self.assertIn('100,000 turns per game', brief)
        self.assertIn('1,800 seeds', brief)
        self.assertIn('Same settings profile; versions vary.', brief)
        self.assertIn('Build defaults (can differ between versions)', brief)
        self.assertIn('Builds compared', brief)
        self.assertIn('Repository', brief)
        self.assertIn('Exact commit', brief)
        # A historical snapshot, not today's catalogue, defines the conditions.
        snapshot['suites'] = {s: dict(cat['suites'][s], cap=12345) for s in exp['suites']}
        page = site.run_page(meta, [])
        self.assertIn('12,345 turns per game', page)
        self.assertLess(page.index('What is being tested?'), page.index('Background and study plan'))
        self.assertIn(site.esc(exp['prespecified']), page)
        self.assertIn(site.esc(exp['description']), page)
        self.assertIn('Builds compared and environment', page)
        self.assertIn('https://github.com/diegoami/Parametrized-Borg/tree/', page)

    def test_every_existing_experiment_has_an_editorial_question(self):
        from zoo.briefs import QUESTIONS, question
        for path in (ROOT / 'experiments').glob('*.json'):
            if not json.loads(path.read_text()).get('question'):  # YAML definitions carry their own
                self.assertIn(path.stem, QUESTIONS)
        self.assertEqual(question({'name': '<future>', 'specimens': ['a'], 'profiles': ['a', 'b']}),
                         'How do these settings change survival and progress for this Borg version?')

    def test_collect_and_site(self):
        exp = cat_mod.experiment(ROOT / 'smoke/milestones-smoke.json')
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / 'cells').mkdir()
            records = [cell(s, seed, 'death' if (s == '4.2.6' and seed == 11) else 'turn_cap')
                       for s in exp['specimens'] for seed in (11, 29)]
            (tmp / 'cells/a.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in records))
            main(['collect', '--experiment', str(ROOT / 'smoke/milestones-smoke.json'),
                  '--cells', str(tmp / 'cells'), '--results', str(tmp / 'results'), '--run-id', 't-1'])
            run = tmp / 'results/milestones-smoke/t-1'
            cells = [json.loads(x) for x in (run / 'cells.jsonl').read_text().splitlines()]
            self.assertEqual(len(cells), 15)
            self.assertEqual(sum(c['outcome'] == 'harness_failure' for c in cells), 5)
            self.assertEqual(json.loads((run / 'meta.json').read_text())['missing_cells'], 5)
            self.assertEqual(site.build_site(tmp / 'results', tmp / 'site'), 1)
            runs_index = (tmp / 'site/runs/index.html').read_text()
            self.assertIn('Browse all experiment reports', runs_index)
            self.assertIn('../detailed.html', runs_index)
            page = (tmp / 'site/runs/milestones-smoke/t-1/index.html').read_text()
            # Raw cells stay on the results branch, linked, not copied into Pages (#114 T0).
            self.assertFalse((tmp / 'site/runs/milestones-smoke/t-1/cells.jsonl').exists())
            self.assertTrue((tmp / 'site/runs/milestones-smoke/t-1/meta.json').exists())
            self.assertIn(site.RESULTS_RAW + '/milestones-smoke/t-1/cells.jsonl', page)
            self.assertIn('Paired against 4.2.6, same profile', page)
            self.assertIn('Rescued', page)
            self.assertNotIn('same version', page)

    def test_site_renders_milestones_when_present(self):
        exp = cat_mod.experiment(ROOT / 'smoke/milestones-smoke.json')
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / 'cells').mkdir()
            records = [dict(cell(s, seed, 'turn_cap'), milestones=[{'turn': 5000, 'level': 10, 'max_depth': 4}])
                       for s in exp['specimens'] for seed in (11, 29)]
            (tmp / 'cells/a.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in records))
            main(['collect', '--experiment', str(ROOT / 'smoke/milestones-smoke.json'),
                  '--cells', str(tmp / 'cells'), '--results', str(tmp / 'results'), '--run-id', 't-1'])
            self.assertEqual(site.build_site(tmp / 'results', tmp / 'site'), 1)
            page = (tmp / 'site/runs/milestones-smoke/t-1/index.html').read_text()
            self.assertIn('Level, max depth and gold by engine turn', page)
            self.assertIn('lv 10', page)

    def test_two_paired_views(self):
        exp = {"name": "two-views", "specimens": ["4.2.6", "4.2.6-bbc-m4"], "profiles": ["default", "shipped", "dynamic-calcs"], "suites": ["early-50"], "control": "4.2.6", "control_profile": "default"}
        cells = [dict(cell(s, seed, 'turn_cap', profile=p), suite='early-50')
                 for s in exp['specimens'] for p in exp['profiles'] for seed in (1, 2)]
        rows = stats.analyse(exp, cells)['early-50']
        by = {(r['specimen'], r['profile']): r for r in rows}
        self.assertIsNone(by[('4.2.6', 'default')]['vs_version'])
        self.assertIsNone(by[('4.2.6', 'default')]['vs_profile'])
        self.assertIsNotNone(by[('4.2.6', 'dynamic-calcs')]['vs_profile'])
        self.assertIsNone(by[('4.2.6', 'dynamic-calcs')]['vs_version'])
        self.assertIsNotNone(by[('4.2.6-bbc-m4', 'dynamic-calcs')]['vs_version'])
        self.assertIsNotNone(by[('4.2.6-bbc-m4', 'dynamic-calcs')]['vs_profile'])


if __name__ == '__main__':
    unittest.main()


class ArmSplitTest(unittest.TestCase):
    """One arm per workflow run, tagged by the experiment, consolidated by the site."""

    def setUp(self):
        self.path = ROOT / 'experiments/classes-rs-m11.json'

    def test_arms_lists_every_specimen_profile(self):
        exp = cat_mod.experiment(self.path)
        self.assertEqual(cat_mod.arms(exp), [('4.2.6-rs-m11', 'normal'), ('4.2.6-rs-m11', 'munchkin-class')])

    def test_one_arm_keeps_the_tag_and_its_cells(self):
        full = cat_mod.experiment(self.path)
        one = cat_mod.load_experiment(self.path, '4.2.6-rs-m11:munchkin-class')
        self.assertEqual(one['name'], full['name'])
        self.assertEqual(one['profiles'], ['munchkin-class'])
        self.assertEqual(len(cat_mod.cells(one)) * 2, len(cat_mod.cells(full)))
        with self.assertRaises(ValueError):
            cat_mod.load_experiment(self.path, '4.2.6-rs-m11:nope')
        with self.assertRaises(ValueError):
            cat_mod.load_experiment(self.path, 'no-colon')

    def test_lines_position_names_the_stand_of_a_ref_against_a_head(self):
        """borg-zoo#645: the line a specimen is on and how far behind its head it is."""
        from zoo import lines
        answers = {'a...h': {'status': 'ahead', 'ahead_by': 3, 'behind_by': 0},
                   'b...h': {'status': 'behind', 'ahead_by': 0, 'behind_by': 2},
                   'c...h': {'status': 'diverged', 'ahead_by': 4, 'behind_by': 5}}
        original = lines.gh
        lines.gh = lambda path: answers.get(path.split('/compare/')[-1])
        try:
            self.assertEqual(lines.position('h', 'h'), 'at head')
            self.assertEqual(lines.position('a', 'h'), 'behind 3')
            self.assertEqual(lines.position('b', 'h'), 'ahead 2')
            self.assertEqual(lines.position('c', 'h'), 'diverged (+5 / -4)')
            self.assertEqual(lines.position('z', 'h'), 'unknown')
        finally:
            lines.gh = original

    def test_consolidated_note_flags_a_different_argument_order(self):
        """Parametrized-Borg #855: an `ltr` build plays other games from the same seed."""
        from zoo import site
        parts = [{'run_id': 'a', 'run_url': '', 'arm': 'x:y', 'completed': '2026-11-22 00:00 UTC',
                  'harness': 'h' * 40, 'zoo_commit': 'z' * 40}]
        for orders, flagged in ((['rtl'], False), ([], False), (['rtl', 'ltr'], True), (['ltr'], True)):
            meta = {'consolidated_runs': parts, 'environment': {'compilers': ['gcc'], 'platforms': ['x'],
                                                                 'arg_orders': orders}}
            self.assertEqual('argument order' in site.consolidated_note(meta), flagged, orders)

    def test_site_consolidates_arm_runs_into_one_experiment(self):
        from zoo import site
        runs = []
        for i, profile in enumerate(('normal', 'munchkin-class')):
            exp = cat_mod.load_experiment(self.path, f'4.2.6-rs-m11:{profile}')
            cells = [{'specimen': '4.2.6-rs-m11', 'profile': profile, 'suite': 'classes-1800', 'seed': s,
                      'outcome': 'death'} for s in (1, 2)]
            meta = {'run_id': f'r{i}', 'run_url': '', 'completed': f'2026-11-1{i} 00:00 UTC', 'zoo_commit': 'abc',
                    'experiment': exp, 'environment': {'compilers': ['gcc'], 'platforms': ['x']},
                    'catalogue': {'harness': {'commit': 'h' * 40}, 'specimens': {}, 'profiles': {}, 'suites': {}},
                    'missing_cells': 0}
            runs.append((meta, cells, Path('.')))
        runs.append(({'run_id': 'whole', 'experiment': {'name': 'other'}}, [], Path('.')))
        merged = site.consolidate(runs)
        self.assertEqual(len(merged), 2)
        meta, cells, _ = [m for m in merged if m[0]['experiment']['name'] == 'classes-rs-m11'][0]
        self.assertEqual(meta['run_id'], 'r0+r1')
        self.assertEqual(meta['experiment']['profiles'], ['normal', 'munchkin-class'])
        self.assertEqual(meta['experiment']['control_profile'], 'normal')
        self.assertEqual(len(cells), 4)
        self.assertEqual(len(meta['consolidated_runs']), 2)
        self.assertIn('differ in: calendar date', site.consolidated_note(meta))

    def test_consolidated_site_publishes_merged_cells_gzipped_and_links_each_arm(self):
        import gzip
        from zoo import site
        cat = cat_mod.catalogue()
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for i, profile in enumerate(('normal', 'munchkin-class')):
                exp = cat_mod.load_experiment(self.path, f'4.2.6-rs-m11:{profile}')
                cells = [{**c, 'schema': 'borg-zoo/cell@1', 'outcome': 'turn_cap', 'final': {},
                          'first_turn_at_depth': {}, 'cap': 1, 'harness_kind': 'borg-rs'}
                         for c in cat_mod.cells(exp)[:2]]
                d = tmp / 'res' / exp['name'] / f'r{i}'
                d.mkdir(parents=True)
                (d / 'cells.jsonl').write_text(''.join(json.dumps(c) + '\n' for c in cells))
                (d / 'meta.json').write_text(json.dumps({
                    'run_id': f'r{i}', 'run_url': '', 'completed': f'2026-11-1{i} 00:00 UTC', 'zoo_commit': 'abc',
                    'experiment': exp, 'environment': {}, 'missing_cells': 0,
                    'catalogue': {'harness': cat['specimens']['harness'],
                                  'specimens': {k: cat['specimens']['specimens'][k] for k in exp['specimens']},
                                  'profiles': {k: cat['profiles'][k] for k in exp['profiles']},
                                  'suites': {k: cat['suites'][k] for k in exp['suites']}}}))
            site.build_site(tmp / 'res', tmp / 'site')
            target = tmp / 'site/runs/classes-rs-m11/r0+r1'
            self.assertFalse((target / 'cells.jsonl').exists())
            merged = gzip.decompress((target / 'cells.jsonl.gz').read_bytes()).decode().splitlines()
            self.assertEqual(len(merged), 4)
            page = (target / 'index.html').read_text()
            self.assertIn('cells.jsonl.gz', page)
            for run in ('r0', 'r1'):
                self.assertIn(site.RESULTS_RAW + f'/classes-rs-m11/{run}/cells.jsonl', page)


class RunListsTest(unittest.TestCase):
    def test_death_runs_link_to_reports_and_summarize_terminal_data(self):
        names = cat_mod.smoke_names()
        cat = cat_mod.catalogue()
        self.assertIn('rs-smoke', names)
        self.assertNotIn('classes-rs-m11', names)
        with tempfile.TemporaryDirectory() as tmp:
            for name, path in (('rs-smoke', 'smoke/rs-smoke.json'), ('classes-rs-m11', 'experiments/classes-rs-m11.json')):
                exp = cat_mod.experiment(ROOT / path)
                cells = [{**c, 'schema': 'borg-zoo/cell@1', 'outcome': 'turn_cap', 'final': {},
                          'first_turn_at_depth': {}, 'cap': 1, 'harness_kind': 'borg-rs'}
                         for c in cat_mod.cells(exp)[:4]]
                cells[0].update(outcome='death', cause='a <crow>',
                                final={'turn': 10, 'level': 3, 'max_level': 30, 'depth': 0, 'max_depth': 8})
                cells[1].update(outcome='death', cause='<crow>',
                                final={'turn': 11, 'level': 5, 'max_level': 9, 'depth': 2, 'max_depth': 6})
                cells[2].update(outcome='death', cause='poison')
                d = Path(tmp) / 'res' / name / 'r1'
                d.mkdir(parents=True)
                (d / 'cells.jsonl').write_text(''.join(json.dumps(c) + '\n' for c in cells))
                (d / 'meta.json').write_text(json.dumps({
                    'run_id': 'r1', 'completed': '2026-11-11 00:00 UTC', 'experiment': exp,
                    'environment': {}, 'missing_cells': 0,
                    'catalogue': {'harness': cat['specimens']['harness'],
                                  'specimens': {k: cat['specimens']['specimens'][k] for k in exp['specimens']},
                                  'profiles': {k: cat['profiles'][k] for k in exp['profiles']},
                                  'suites': {k: cat['suites'][k] for k in exp['suites']}}}))
            from zoo import site
            out = Path(tmp) / 'site'
            site.build_site(Path(tmp) / 'res', out)
            detailed = (out / 'detailed.html').read_text()
            deaths = (out / 'deaths/index.html').read_text()
            self.assertFalse((out / 'smoke.html').exists())
            self.assertFalse((out / 'settings').exists())
            self.assertNotIn('runs/rs-smoke/', detailed)
            self.assertNotIn('runs/rs-smoke/', deaths)
            self.assertIn('runs/classes-rs-m11/r1/index.html', detailed)
            self.assertIn('<td class="">14.5</td><td class="">9–20</td>', detailed)
            self.assertIn('href="deaths/index.html">Death runs</a>', detailed)
            self.assertIn('href="../index.html">Timed runs</a>', deaths)
            # A 100,000-turn run with deaths stays a timed run (owner, 2026-11-27).
            self.assertNotIn('runs/classes-rs-m11/', deaths)
            self.assertIn('No full-game runs yet.', deaths)
            self.assertTrue((out / 'runs/rs-smoke/r1/index.html').exists())

    def test_full_games_are_death_runs_read_by_level_at_death(self):
        cat = cat_mod.catalogue()
        self.assertTrue(cat_mod.is_full_game(cat['suites']['classes-9-full']))
        self.assertFalse(cat_mod.is_full_game(cat['suites']['classes-1800']))
        exp = cat_mod.experiment(ROOT / 'experiments/reborn-fullgame-a0b73ca9.json')
        cells = [{**c, 'schema': 'borg-zoo/cell@1', 'outcome': 'turn_cap', 'cause': '(alive and well)',
                  'final': {'turn': 1000000, 'level': 22, 'max_level': 22, 'depth': 1, 'max_depth': 13},
                  'first_turn_at_depth': {}, 'first_turn_at_level': {'20': 5}, 'cap': 1000000,
                  'harness_kind': 'borg-rs'} for c in cat_mod.cells(exp)[:3]]
        cells[0].update(outcome='death', cause='a <crow>',
                        final={'turn': 851040, 'level': 14, 'max_level': 14, 'depth': 8, 'max_depth': 9})
        cells[1].update(final={'turn': 1000000, 'level': 10, 'max_level': 10, 'depth': 2, 'max_depth': 3})
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / 'res' / exp['name'] / 'r1'
            d.mkdir(parents=True)
            (d / 'cells.jsonl').write_text(''.join(json.dumps(c) + '\n' for c in cells))
            (d / 'meta.json').write_text(json.dumps({
                'run_id': 'r1', 'completed': '2026-11-27 00:00 UTC', 'experiment': exp,
                'environment': {}, 'missing_cells': 0,
                'catalogue': {'harness': cat['specimens']['harness'],
                              'specimens': {k: cat['specimens']['specimens'][k] for k in exp['specimens']},
                              'profiles': {k: cat['profiles'][k] for k in exp['profiles']},
                              'suites': {k: cat['suites'][k] for k in exp['suites']}}}))
            from zoo import site
            out = Path(tmp) / 'site'
            site.build_site(Path(tmp) / 'res', out)
            timed = (out / 'index.html').read_text()
            deaths = (out / 'deaths/index.html').read_text()
            self.assertNotIn(f'runs/{exp["name"]}/', timed)
            self.assertIn(f'runs/{exp["name"]}/r1/index.html', deaths)
            # Games 3, deaths 1, alive 2, median CL 14 (not capped at 20), range 10-22, deepest 13.
            self.assertIn('<td class="">3</td><td class="">1</td><td class="">2</td><td class="">14</td>'
                          '<td class="">10–22</td><td class="">13</td><td class="">&lt;crow&gt; ×1</td>'
                          '<td class="">851,040</td>', deaths)
            report = (out / 'runs' / exp['name'] / 'r1/index.html').read_text()
            self.assertIn('How far the games got', report)
            self.assertIn('All death runs', report)
            self.assertNotIn('CL5 by 100,000', report)
            # Every game, highest level first: CL22 alive, CL14 died, CL10 alive.
            rows = [report.index(f'<td class="">{o}</td><td class="">{lv}</td>')
                    for o, lv in (('alive at cap', 22), ('died', 14), ('alive at cap', 10))]
            self.assertEqual(rows, sorted(rows))


class DeathCauseTest(unittest.TestCase):
    def cell(self, profile, seed, outcome, cause=None):
        return {'suite': 'smoke', 'specimen': 's', 'profile': profile, 'seed': seed, 'outcome': outcome,
                'cause': cause}

    def test_groups_and_names(self):
        self.assertEqual([stats.cause_group(c) for c in ('poison', 'starvation', 'burning to a cinder in lava',
                                                         'a crow', 'Fang, Farmer Maggot\'s Dog', None)],
                         ['Poison', 'Hunger', 'Lava', 'Monster', 'Monster', 'Monster'])
        self.assertEqual(stats.cause_name('a crow'), 'crow')
        self.assertEqual(stats.cause_name('crow'), 'crow')

    def test_by_cause_pairs_against_the_control(self):
        exp = {'name': 'x', 'suites': ['smoke'], 'specimens': ['s'], 'profiles': ['a', 'b'],
               'control': 's', 'control_profile': 'a'}
        cells = [self.cell('a', 1, 'death', 'a crow'), self.cell('b', 1, 'death', 'poison'),
                 self.cell('a', 2, 'turn_cap'), self.cell('b', 2, 'death', 'poison'),
                 self.cell('a', 3, 'death', 'poison'), self.cell('b', 3, 'turn_cap'),
                 self.cell('a', 4, 'stalled'), self.cell('b', 4, 'death', 'poison')]
        out = stats.by_cause(exp, cells)['smoke']
        arm_b = [r for r in out['per_arm'] if r['arm'][1] == 'b'][0]
        self.assertEqual((arm_b['deaths'], arm_b['groups']['Poison']), (3, 3))
        poison = [r for r in out['paired'] if r['group'] == 'Poison'][0]
        # seeds 1, 2 and 3 were finished by both; seed 4 stalled in the control
        self.assertEqual((poison['pairs'], poison['new'], poison['fewer']), (3, 2, 1))
        self.assertEqual(out['common'][0], 'poison')


class PreflightTest(unittest.TestCase):
    """Problems that would waste a job are found before it starts."""

    def neo(self, **over):
        cat = cat_mod.catalogue()
        spec = dict(cat['specimens']['specimens']['neo-5a9-original'])
        spec.update(over)
        cat['specimens']['specimens']['neo-x'] = spec
        return cat

    def test_a_toolkit_that_hard_codes_other_pins_is_flagged(self):
        from zoo import preflight
        cat = self.neo(engine_ref='1' * 40)
        old = cat['specimens']['specimens']['neo-5a9-original']
        script = f'const pins = ["{old["engine_ref"]}", "{old["ref"]}"];'
        problems = preflight.check({'specimens': ['neo-x']}, cat, fetch=lambda *a: script)
        self.assertEqual(len(problems), 1)
        self.assertIn('hard-codes', problems[0])

    def test_matching_pins_and_unpinned_toolkits_pass(self):
        from zoo import preflight
        cat = self.neo()
        spec = cat['specimens']['specimens']['neo-x']
        script = f'["{spec["engine_ref"]}", "{spec["ref"]}"]'
        self.assertEqual(preflight.check({'specimens': ['neo-x']}, cat, fetch=lambda *a: script), [])
        self.assertEqual(preflight.check({'specimens': ['neo-x']}, cat, fetch=lambda *a: 'no pins here'), [])

    def test_unreadable_toolkit_pending_and_short_refs_are_flagged(self):
        from zoo import preflight
        self.assertIn('cannot read', preflight.check({'specimens': ['neo-x']}, self.neo(),
                                                     fetch=lambda *a: None)[0])
        self.assertIn('pending', preflight.check({'specimens': ['neo-x']}, self.neo(pending='no'),
                                                 fetch=lambda *a: '')[0])
        self.assertIn('not a full commit id', preflight.check({'specimens': ['neo-x']}, self.neo(ref='abc'),
                                                              fetch=lambda *a: '')[0])


class RetiredSmokeTest(unittest.TestCase):
    def test_retired_smoke_checks_keep_their_tab_but_are_not_planned(self):
        self.assertIn('neo-fork-smoke', cat_mod.smoke_names())
        self.assertFalse((ROOT / 'smoke/neo-fork-smoke.json').exists())
        spec = cat_mod.catalogue()['specimens']['specimens']['neo-fork-e731c81']
        self.assertIn('retired', spec['pending'])
        self.assertNotIn('toolkit_pins', spec)


class WordSettingTest(unittest.TestCase):
    """Parametrized-Borg reads words (borg_reborn_core = borg-rs) from borg.txt."""

    def test_words_are_written_as_they_are_and_nothing_else(self):
        self.assertEqual(cat_mod.setting_value('borg-rs'), 'borg-rs')
        self.assertEqual(cat_mod.setting_value('ladder'), 'ladder')
        for bad in ('a b', 'x\ny', '', 'a=b', None, 1.5):
            with self.assertRaises(ValueError):
                cat_mod.setting_value(bad)

    def test_only_borg_rs_specimens_take_words(self):
        exp = cat_mod.experiment(ROOT / 'experiments/reborn-pilot-c-classes-1800.json')
        self.assertEqual(exp['profiles'], ['reborn-core-borgrs', 'reborn-core-ladder'])
        cat = cat_mod.catalogue()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'x.json'
            path.write_text(json.dumps({**exp, 'specimens': ['4.2.6-bbc-m13'], 'control': '4.2.6-bbc-m13'}))
            with self.assertRaises(ValueError) as ctx:
                cat_mod.experiment(path, cat)
            self.assertIn('words', str(ctx.exception))

    def test_the_written_pilot_profile_is_checked_line_by_line(self):
        cat = cat_mod.catalogue()
        prof = cat['profiles']['reborn-core-ladder']
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'borg.txt').write_text('borg_reborn_core = reborn\nborg_reborn_errand = none\n')
            text = borgrs.config_text(tmp, prof)
        self.assertIsNone(borgrs.check_config(text, prof))
        self.assertIn('borg_reborn_errand', borgrs.check_config(text.replace('= ladder', '= none'), prof))
