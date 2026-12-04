"""borg-rs worlds (borg-zoo#482, Parametrized-Borg #704): pinned world configs,
the world's data made per cell, and the borg_world key kept from the Borg."""
import tempfile
import unittest
from pathlib import Path

from zoo import borgrs

# A stand-in for scripts/make-world.py: makes the four data directories from
# --lib and prints a SHA-256, as the real tool does.
FAKE_TOOL = '''import argparse, hashlib, pathlib, shutil
p = argparse.ArgumentParser(); p.add_argument('--config'); p.add_argument('--lib'); p.add_argument('--out')
a = p.parse_args()
out = pathlib.Path(a.out)
for d in ('gamedata', 'customize', 'help', 'screens'):
    (out / d).mkdir(parents=True)
(out / 'gamedata/world.txt').write_text(pathlib.Path(a.config).read_text())
print(hashlib.sha256(pathlib.Path(a.config).read_bytes()).hexdigest())
'''


class WorldTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.build = root / 'build'
        (self.build / 'game/lib').mkdir(parents=True)
        (self.build / 'worlds').mkdir()
        (self.build / 'tools').mkdir()
        (self.build / 'worlds/breeders-x4.txt').write_text('breeder_weight = 4\n')
        (self.build / 'tools/make-world.py').write_text(FAKE_TOOL)
        self.cell = root / 'cell'
        self.cell.mkdir()
        pin = borgrs.sha256(self.build / 'worlds/breeders-x4.txt')
        self.spec = {'ref': 'abc', 'worlds': {'breeders-x4': pin}}
        self.manifest = {'worlds': {'breeders-x4': pin},
                         'world_tool_sha256': borgrs.sha256(self.build / 'tools/make-world.py')}

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_world_is_made_and_passed_as_the_four_data_directories(self):
        record, root = borgrs.make_world(self.spec, self.manifest, self.build, self.cell, 'breeders-x4')
        self.assertEqual(record['name'], 'breeders-x4')
        self.assertEqual(record['sha256'], self.spec['worlds']['breeders-x4'])
        self.assertRegex(record['data_sha256'], '^[0-9a-f]{64}$')
        argv = borgrs.command(Path('/game/angband'), self.cell, {'seed': 1}, 0, 0, {'cap': 10}, {}, data_root=root)
        data = [a for a in argv[:argv.index('--')] if a.startswith(('-dgamedata=', '-dpref=', '-dhelp=', '-dscreens='))]
        self.assertEqual(data, [f'-dgamedata={root / "gamedata"}', f'-dpref={root / "customize"}',
                                f'-dhelp={root / "help"}', f'-dscreens={root / "screens"}'])

    def test_a_world_the_build_does_not_carry_at_its_pin_is_refused(self):
        (self.build / 'worlds/breeders-x4.txt').write_text('breeder_weight = 8\n')
        with self.assertRaises(ValueError):
            borgrs.make_world(self.spec, self.manifest, self.build, self.cell, 'breeders-x4')
        with self.assertRaises(ValueError):
            borgrs.make_world(self.spec, self.manifest, self.build, self.cell, 'breeders-x8')

    def test_the_world_key_never_reaches_the_borg(self):
        (self.build / 'borg.txt').write_text('borg_respawn_race = 0\nborg_world = none\nborg_x = 1\n')
        profile = {'settings': {'borg_world': 'breeders-x4'}}
        text = borgrs.config_text(self.build, profile)
        self.assertNotIn('borg_world', text)
        self.assertIn('borg_x = 1', text)
        self.assertNotIn('borg_world', borgrs.borg_txt_settings(profile))

    def test_the_world_comes_from_the_profile_else_the_shipped_line(self):
        self.assertEqual(borgrs.world_name({'settings': {'borg_world': 'breeders-x4'}}, 'borg_world = none\n'),
                         'breeders-x4')
        self.assertIsNone(borgrs.world_name({'settings': {}}, 'borg_world = none\n'))
        self.assertIsNone(borgrs.world_name({'settings': {'borg_world': 'none'}}, ''))
        self.assertEqual(borgrs.world_name({'settings': {}}, 'borg_world = breeders-x8\n'), 'breeders-x8')


if __name__ == '__main__':
    unittest.main()


class WorldsFromTest(unittest.TestCase):
    """A specimen can take its worlds and world tool from another commit (borg-zoo#945)."""

    def git_repo(self, path, files):
        import subprocess
        path.mkdir(parents=True)
        for rel, text in files.items():
            (path / rel).parent.mkdir(parents=True, exist_ok=True)
            (path / rel).write_text(text)
        env = {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't',
               'GIT_COMMITTER_EMAIL': 't@t', 'PATH': __import__('os').environ['PATH'], 'HOME': str(path)}
        for cmd in (['init', '-q'], ['add', '-A'], ['commit', '-q', '-m', 'x']):
            subprocess.run(['git', *cmd], cwd=path, env=env, check=True)
        return subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=path, text=True).strip()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.own = self.root / 'own'
        self.own.mkdir()
        self.worlds = self.root / 'worlds-source'
        self.ref = self.git_repo(self.worlds, {'harness/worlds/tele-x8.txt': 'trap_favour_weight = 8\n',
                                               'scripts/make-world.py': FAKE_TOOL})
        self.pin = borgrs.sha256(self.worlds / 'harness/worlds/tele-x8.txt')
        self.spec = {'ref': 'abc', 'worlds': {'tele-x8': self.pin},
                     'worlds_from': {'repository': 'o/r', 'ref': self.ref}}
        self.out = self.root / 'out'
        self.out.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_world_and_tool_come_from_the_pinned_commit_not_the_specimens_own_checkout(self):
        worlds, tool = borgrs.copy_worlds(self.spec, self.own, self.out, self.worlds)
        self.assertEqual(worlds, {'tele-x8': self.pin})
        self.assertEqual((self.out / 'worlds/tele-x8.txt').read_text(), 'trap_favour_weight = 8\n')
        self.assertEqual(tool, borgrs.sha256(self.worlds / 'scripts/make-world.py'))
        self.assertTrue((self.out / 'tools/make-world.py').is_file())

    def test_without_worlds_from_the_specimens_own_checkout_is_used_as_before(self):
        spec = {k: v for k, v in self.spec.items() if k != 'worlds_from'}
        with self.assertRaises(ValueError):
            borgrs.copy_worlds(spec, self.own, self.out)
        worlds, _ = borgrs.copy_worlds(spec, self.worlds, self.out)
        self.assertEqual(worlds, {'tele-x8': self.pin})

    def test_a_worlds_checkout_at_another_commit_is_refused(self):
        spec = {**self.spec, 'worlds_from': {'repository': 'o/r', 'ref': '0' * 40}}
        with self.assertRaises(ValueError) as caught:
            borgrs.copy_worlds(spec, self.own, self.out, self.worlds)
        self.assertIn('worlds checkout is at', str(caught.exception))

    def test_a_missing_worlds_checkout_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            borgrs.copy_worlds(self.spec, self.own, self.out, None)
        self.assertIn('--worlds-source', str(caught.exception))
        with self.assertRaises(ValueError):
            borgrs.copy_worlds(self.spec, self.own, self.out, self.root / 'nowhere')

    def test_a_malformed_pin_is_refused(self):
        for pin in ({'repository': 'o/r', 'ref': 'main'}, {'ref': self.ref}, 'abc', {'repository': '', 'ref': self.ref}):
            with self.assertRaises(ValueError):
                borgrs.copy_worlds({**self.spec, 'worlds_from': pin}, self.own, self.out, self.worlds)

    def test_a_world_whose_config_differs_from_the_catalogue_pin_is_refused(self):
        spec = {**self.spec, 'worlds': {'tele-x8': '1' * 64}}
        with self.assertRaises(ValueError):
            borgrs.copy_worlds(spec, self.own, self.out, self.worlds)


class WorldsFromPlanTest(unittest.TestCase):
    def test_the_plan_gives_only_the_specimen_with_worlds_from_a_second_checkout(self):
        from zoo import catalogue as cat_mod
        cat = cat_mod.catalogue()
        exp = cat_mod.load_experiment('experiments/reborn-stranded-no-upstair-1711-teleport-x8-pilot.json', None, cat)
        builds = {b['specimen']: b for b in cat_mod.plan(exp, 2, cat)['builds']}
        control = builds['4.2.6-reborn-rust-trackp-ea2e855d-tx8']
        candidate = builds['4.2.6-reborn-rust-trackp-1711-9c0a3865']
        self.assertEqual(control['worlds_ref'], candidate['ref'])
        self.assertEqual(control['worlds_repository'], 'diegoami/Parametrized-Borg')
        self.assertEqual((candidate['worlds_repository'], candidate['worlds_ref']), ('', ''))
        specimens = cat['specimens']['specimens']
        self.assertEqual(specimens['4.2.6-reborn-rust-trackp-ea2e855d-tx8']['worlds'],
                         specimens['4.2.6-reborn-rust-trackp-1711-9c0a3865']['worlds'])
