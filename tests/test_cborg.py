"""Upstream's C Borg on a combined build: the -cborg arm (borg-zoo#1028)."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from zoo import borgrs, catalogue, deaths

SPECIMEN = 'cborg-test'
PROFILE = 'cborg-test-shipped'
REF = 'a' * 40
# Upstream's src/borg/borg.txt, the lines that matter here.
C_TEMPLATE = ('borg_worships_gold = FALSE\nborg_plays_risky = FALSE\nborg_cheat_death = TRUE\n'
              'borg_respawn_race = -1\nborg_respawn_class = -1\nborg_respawn_winners = TRUE\n'
              '[BEGIN FORMULA SECTION]\nborg_skill_equip = 10\n')


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def fixture_catalogue(settings=None, cborg=True):
    cat = copy.deepcopy(catalogue.catalogue())
    cat['specimens']['specimens'][SPECIMEN] = {
        'kind': 'borg-rs', 'impl': 'rust', 'exact_turns': True, 'depth_stream': True, 'loop_checks': True,
        'repository': 'diegoami/Parametrized-Borg', 'ref': REF, 'cborg': cborg}
    cat['profiles'][PROFILE] = {'settings': dict(settings or {})}
    return cat


def cell():
    return {'suite': 'classes-18', 'specimen': SPECIMEN, 'profile': PROFILE, 'seed': 1548306106}


class CBorgCellTest(unittest.TestCase):
    def build(self, root, spec, template=C_TEMPLATE):
        (root / 'build.json').write_text(json.dumps({
            'source_commit': spec['ref'], 'impl': spec['impl'], 'binary_sha256': 'bin',
            'build_id': {'git_rev': spec['ref'], 'source_sha256': 'src', 'engine_upstream': 'e' * 40},
            'cborg_template_sha256': sha(template)}))
        (root / 'cborg.txt').write_text(template)
        # A combined build also carries the PBorg template. A CBorg cell must not
        # read it, and there is no settings editor here to read it with.
        (root / 'pborg.yaml').write_text('borg_reborn_core: borg-rs\n')

    def play(self, cat, dead=False):
        c = cell()
        spec = cat['specimens']['specimens'][SPECIMEN]
        race, cls = catalogue.character(cat['suites']['classes-18'], c['seed'])
        seen = []

        def run(argv, **kwargs):
            out = Path(argv[argv.index('-keylog') + 1]).parent
            seen.append({'argv': list(argv),
                         'borg.txt': (out / 'user/borg.txt').read_text() if (out / 'user/borg.txt').exists() else None,
                         'pborg.yaml': (out / 'user/pborg.yaml').exists()})
            (out / 'keys.log').write_text('1 k 0 0\n')
            (out / 'summary.json').write_text(json.dumps({
                'race': race, 'class': cls, 'stop_reason': 'death' if dead else 'turns', 'dead': dead,
                'death_cause': 'a crow' if dead else None, 'seed': c['seed'], 'game_turns': 100000,
                'clevel': 3, 'max_clevel': 3, 'depth': 2, 'max_depth': 3, 'keys': 1, 'effective_settings': {}}))
            return type('Result', (), {'returncode': 0})()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.build(root, spec)
            with patch('zoo.borgrs.subprocess.run', side_effect=run), patch('zoo.deaths.subprocess.run', side_effect=run):
                record = borgrs.run_cell(c, root, root / 'work', cat)
                entry, files = None, {}
                if dead:
                    entry = deaths.bundle(record, c, root, cat, root / 'deaths', {'run_id': '1'})
                    out = root / 'deaths' / catalogue.cell_key(c)
                    files = {p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob('*') if p.is_file()}
        return record, seen, entry, files

    def test_the_cell_plays_cborg_with_upstreams_own_settings(self):
        cat = fixture_catalogue()
        record, seen, _, _ = self.play(cat)
        race, cls = catalogue.character(cat['suites']['classes-18'], cell()['seed'])
        argv = seen[0]['argv']
        self.assertIn('-cborg', argv[argv.index('--'):])
        self.assertFalse(seen[0]['pborg.yaml'])
        written = seen[0]['borg.txt']
        self.assertEqual(written, borgrs.text_config(C_TEMPLATE, {'settings': {}},
                                                     catalogue.RACES.index(race), catalogue.CLASSES.index(cls)))
        # The runner's forced lines replace upstream's own; nothing else changes.
        self.assertIn(f'\nborg_respawn_race = {catalogue.RACES.index(race)}\n', '\n' + written)
        self.assertIn('\nborg_respawn_class = ' + str(catalogue.CLASSES.index(cls)) + '\n', '\n' + written)
        self.assertIn('\nborg_cheat_death = FALSE\n', '\n' + written)
        self.assertIn('\nborg_respawn_winners = FALSE\n', '\n' + written)
        self.assertIn('\nborg_plays_risky = FALSE\n', '\n' + written)
        self.assertIn('\nborg_skill_equip = 10\n', '\n' + written)
        self.assertEqual(record['outcome'], 'turn_cap')
        self.assertEqual(record['config_format'], 'borg.txt')
        self.assertTrue(record['cborg'])
        self.assertNotIn('pborg_yaml_sha256', record)
        self.assertIn('C Borg', record['config_checked'])
        self.assertEqual(record['engine_upstream'], 'e' * 40)

    def test_a_setting_the_c_borg_defines_is_overridden(self):
        record, seen, _, _ = self.play(fixture_catalogue({'borg_plays_risky': True}))
        self.assertIn('\nborg_plays_risky = TRUE\n', '\n' + seen[0]['borg.txt'])
        self.assertEqual(record['outcome'], 'turn_cap')

    def test_a_setting_the_c_borg_does_not_define_is_a_config_error(self):
        record, _, _, _ = self.play(fixture_catalogue({'borg_param_town_gold_reserve': 0}))
        self.assertEqual(record['outcome'], 'config_error')
        self.assertIn('borg_param_town_gold_reserve', record['config_error'])
        self.assertIn('does not define', record['config_error'])

    def test_a_rust_only_setting_is_refused_before_play(self):
        for setting in ('borg_plan', 'borg_scary_list', 'borg_scary_list_lines'):
            with self.subTest(setting=setting), self.assertRaisesRegex(ValueError, 'CBorg arm cannot set'):
                self.play(fixture_catalogue({setting: 'x'}))

    def test_a_death_bundle_replays_the_cborg_cell(self):
        record, seen, entry, files = self.play(fixture_catalogue(), dead=True)
        self.assertEqual(entry['status'], 'reproduced')
        self.assertTrue(entry['build']['cborg'])
        self.assertIn('-cborg', seen[1]['argv'][seen[1]['argv'].index('--'):])
        self.assertEqual(files['user/borg.txt'].decode(), seen[0]['borg.txt'])
        self.assertNotIn('user/pborg.yaml', files)
        config = dict(l.split('=', 1) for l in files['config.txt'].decode().splitlines())
        self.assertEqual(config['cborg'], '1')
        self.assertEqual(config['borg_txt_sha256'], sha(seen[0]['borg.txt']))

    def test_the_plan_refuses_rust_only_settings_on_a_cborg_arm(self):
        exp = {'name': 'x', 'specimens': [SPECIMEN], 'profiles': [PROFILE], 'suites': ['classes-18'],
               'control': SPECIMEN, 'control_profile': PROFILE}
        for setting, value in (('borg_scary_list', 'scary_monsters.txt'), ('borg_plan', 'errands_plan.txt'),
                               ('borg_scary_list_lines', ['crow | 0-4'])):
            with self.subTest(setting=setting), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'x.json'
                path.write_text(json.dumps(exp))
                with self.assertRaisesRegex(ValueError, 'plays CBorg'):
                    catalogue.experiment(str(path), fixture_catalogue({setting: value}))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'x.json'
            path.write_text(json.dumps(exp))
            catalogue.experiment(str(path), fixture_catalogue({'borg_plays_risky': True}))

    def test_the_plan_refuses_a_cborg_flag_that_is_not_a_flag(self):
        exp = {'name': 'x', 'specimens': [SPECIMEN], 'profiles': [PROFILE], 'suites': ['classes-18'],
               'control': SPECIMEN, 'control_profile': PROFILE}
        cat = fixture_catalogue()
        cat['specimens']['specimens'][SPECIMEN]['cborg'] = 'yes'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'x.json'
            path.write_text(json.dumps(exp))
            with self.assertRaisesRegex(ValueError, 'cborg must be true or false'):
                catalogue.experiment(str(path), cat)


class CBorgPreflightTest(unittest.TestCase):
    def experiment(self):
        return {'name': 'x', 'specimens': [SPECIMEN], 'profiles': [PROFILE], 'suites': ['classes-18'],
                'control': SPECIMEN, 'control_profile': PROFILE}

    def test_preflight_reads_the_switch_and_the_c_borg_settings_at_the_ref(self):
        from zoo import preflight
        cat = fixture_catalogue()
        files = {'engine/frontend/main-borgh.c': '    } else if (streq(argv[i], "-cborg")) {\n',
                 'engine/angband/src/borg/borg.txt': C_TEMPLATE}
        seen = []

        def fetch(repository, ref, path):
            seen.append((repository, ref, path))
            return files.get(path)
        self.assertEqual(preflight.check(self.experiment(), cat, fetch=fetch), [])
        self.assertEqual({(r, f) for r, f, _ in seen}, {('diegoami/Parametrized-Borg', REF)})
        self.assertEqual({p for _, _, p in seen}, set(files))
        problems = preflight.check(self.experiment(), cat,
                                   fetch=lambda r, f, p: '' if p.endswith('.c') else C_TEMPLATE)
        self.assertEqual(len(problems), 1)
        self.assertIn('no -cborg switch', problems[0])
        problems = preflight.check(self.experiment(), cat, fetch=lambda r, f, p: None)
        self.assertEqual(len(problems), 2)
        self.assertTrue(all('cannot read' in p for p in problems))

    def test_a_rust_specimen_is_not_fetched_for(self):
        from zoo import preflight
        cat = fixture_catalogue(cborg=False)
        self.assertEqual(preflight.check(self.experiment(), cat, fetch=lambda r, f, p: None), [])


class BorgRsBuildTest(unittest.TestCase):
    def source(self, root, frontend='    } else if (streq(argv[i], "-cborg")) {\n'):
        src = root / 'src'
        (src / 'harness').mkdir(parents=True)
        (src / 'harness/pborg.yaml').write_text('borg_reborn_core: borg-rs\n')
        (src / 'harness/pborg-settings.py').write_text('def settings(text):\n    return {}\n')
        (src / 'engine/frontend').mkdir(parents=True)
        (src / 'engine/frontend/main-borgh.c').write_text(frontend)
        (src / 'engine/angband/src/borg').mkdir(parents=True)
        (src / 'engine/angband/src/borg/borg.txt').write_text(C_TEMPLATE)
        (src / 'build/rust/game').mkdir(parents=True)
        (src / 'build/rust/game/angband').write_bytes(b'binary')
        (src / 'build/rust/BUILD_ID').write_text(
            'impl=rust\npborg_config=yaml\nbinary_sha256=' + hashlib.sha256(b'binary').hexdigest() + '\n')
        return src

    def build(self, src, out, **spec):
        spec = {'ref': 'abc', 'impl': 'rust', **spec}
        with patch('zoo.borgrs.subprocess.check_output', return_value='abc\n'), patch('zoo.borgrs.subprocess.run'):
            return borgrs.build(spec, src, out)

    def test_the_build_keeps_upstreams_c_borg_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src, out = self.source(root), root / 'out'
            manifest = self.build(src, out, cborg=True)
            self.assertEqual((out / 'cborg.txt').read_text(), C_TEMPLATE)
            self.assertEqual(manifest['cborg_template_sha256'], sha(C_TEMPLATE))

    def test_a_frontend_without_the_switch_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = self.source(root, frontend='/* no switch here */\n')
            with self.assertRaisesRegex(ValueError, 'no -cborg switch'):
                self.build(src, root / 'out', cborg=True)

    def test_a_tree_without_upstreams_borg_txt_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = self.source(root)
            (src / 'engine/angband/src/borg/borg.txt').unlink()
            with self.assertRaisesRegex(ValueError, 'src/borg/borg.txt is not in its checkout'):
                self.build(src, root / 'out', cborg=True)

    def test_a_rust_specimen_keeps_building_as_before(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src, out = self.source(root), root / 'out'
            manifest = self.build(src, out)
            self.assertNotIn('cborg_template_sha256', manifest)
            self.assertFalse((out / 'cborg.txt').exists())

    def test_track_r_build_uses_the_compiled_profiles_shipped_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = self.source(root)
            (src / 'harness/pborg.yaml').unlink()
            (src / 'harness/borg.txt').write_text('legacy rules\n')
            patched = 'patched rules\n'
            (src / 'harness/borg-patched-v17.txt').write_text(patched)
            for profile in ('patched-v16', 'patched-v17', 'patched-v19'):
                with self.subTest(profile=profile):
                    (src / 'build/rust/BUILD_ID').write_text(
                        f'impl=rust\nrust_profile={profile}\nbinary_sha256={sha("binary")}\n')
                    out = root / profile
                    manifest = self.build(src, out)
                    if profile == 'patched-v16':
                        self.assertEqual((out / 'borg.txt').read_text(), 'legacy rules\n')
                        self.assertNotIn('borg_template_sha256', manifest)
                    else:
                        self.assertEqual((out / 'borg.txt').read_text(), patched)
                        self.assertEqual(manifest['borg_template'], 'harness/borg-patched-v17.txt')
                        self.assertEqual(manifest['borg_template_sha256'], sha(patched))


if __name__ == '__main__':
    unittest.main()
