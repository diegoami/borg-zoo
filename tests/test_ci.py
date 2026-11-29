"""zoo ci: what a pull request's sweep covers, and that the sweep still fails on a bad experiment (borg-zoo#826)."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from zoo import catalogue as cat_mod
from zoo import ci

ROOT = Path(__file__).resolve().parents[1]

SPECIMENS = {'schema': 's@1', 'harness': {'commit': 'a' * 40}, 'note': 'n', 'specimens': {
    'sp-a': {'repository': 'o/r', 'ref': 'a' * 40}, 'sp-b': {'repository': 'o/r', 'ref': 'b' * 40}}}
PROFILES = {'schema': 'p@1', 'note': 'n', 'profiles': {
    'default': {'settings': {}}, 'on': {'settings': {'k': 1}}, 'off': {'settings': {'k': 0}},
    'by-class': {'by_class': {'Mage': 'on'}, 'otherwise': 'off'}}}
SUITES = {'schema': 'u@1', 'note': 'n', 'suites': {
    'one': {'seeds': [1, 2, 3], 'birth': 'random', 'cap': 100},
    'two': {'seeds': [4, 5, 6], 'birth': 'random', 'cap': 100}}}


def experiment(name, specimens, profiles, suites):
    return {'name': name, 'specimens': specimens, 'profiles': profiles, 'suites': suites, 'control': specimens[0]}


class Repo:
    """A throwaway git repository with a small catalogue and four experiments."""

    def __init__(self, test):
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for folder in ('catalogue', 'experiments', 'smoke', 'zoo', '.github/workflows'):
            (self.root / folder).mkdir(parents=True)
        self.write('catalogue/specimens.json', SPECIMENS)
        self.write('catalogue/profiles.json', PROFILES)
        self.write('catalogue/suites.json', SUITES)
        self.write('experiments/uses-a.json', experiment('uses-a', ['sp-a'], ['default'], ['one']))
        self.write('experiments/uses-b.json', experiment('uses-b', ['sp-b'], ['default'], ['one']))
        self.write('experiments/uses-on.json', experiment('uses-on', ['sp-a'], ['on'], ['one']))
        self.write('experiments/uses-class.json', experiment('uses-class', ['sp-a'], ['by-class'], ['two']))
        self.write('smoke/small.json', experiment('small', ['sp-a'], ['default'], ['two']))
        (self.root / 'zoo/site.py').write_text('x = 1\n')
        (self.root / 'zoo/catalogue.py').write_text('x = 1\n')
        (self.root / 'zoo/__main__.py').write_text('x = 1\n')
        (self.root / '.github/workflows/test.yml').write_text('a\n')
        self.git('init', '-q')
        self.git('add', '-A')
        self.commit('base')
        self.base = self.git('rev-parse', 'HEAD').strip()

    def write(self, path, data):
        (self.root / path).write_text(json.dumps(data, indent=1))

    def git(self, *args):
        done = subprocess.run(['git', '-C', str(self.root), *args], capture_output=True, text=True, check=True)
        return done.stdout

    def commit(self, message):
        self.git('add', '-A')
        self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', message)

    def selected(self):
        files, reasons, full = ci.select(self.base, self.root)
        return sorted(p.stem for p in files), full


class SelectTest(unittest.TestCase):
    def setUp(self):
        self.repo = Repo(self)

    def test_no_base_is_the_full_sweep(self):
        files, reasons, full = ci.select(None, self.repo.root)
        self.assertTrue(full)
        self.assertEqual(len(files), 5)

    def test_unchanged_tree_sweeps_nothing(self):
        self.assertEqual(self.repo.selected(), ([], False))

    def test_a_changed_experiment_and_a_new_smoke_are_swept_alone(self):
        self.repo.write('experiments/uses-a.json', experiment('uses-a', ['sp-a'], ['default'], ['two']))
        self.repo.write('smoke/new.json', experiment('new', ['sp-b'], ['on'], ['one']))
        self.repo.commit('change')
        self.assertEqual(self.repo.selected(), (['new', 'uses-a'], False))

    def test_a_path_git_would_quote_is_still_swept(self):
        self.repo.git('config', 'core.quotepath', 'true')
        self.repo.write('experiments/caf\u00e9 \u201cx\u201d.json', experiment('cafe', ['sp-b'], ['on'], ['two']))
        self.repo.commit('non-ascii name')
        self.assertEqual(self.repo.selected(), (['caf\u00e9 \u201cx\u201d'], False))

    def test_a_deleted_experiment_is_not_swept(self):
        (self.repo.root / 'experiments/uses-b.json').unlink()
        self.repo.commit('delete')
        self.assertEqual(self.repo.selected(), ([], False))

    def test_a_changed_specimen_sweeps_the_experiments_that_name_it(self):
        specimens = json.loads(json.dumps(SPECIMENS))
        specimens['specimens']['sp-b']['ref'] = 'c' * 40
        self.repo.write('catalogue/specimens.json', specimens)
        self.repo.commit('re-pin')
        self.assertEqual(self.repo.selected(), (['uses-b'], False))

    def test_a_changed_profile_sweeps_its_experiments_and_the_class_profile_built_on_it(self):
        profiles = json.loads(json.dumps(PROFILES))
        profiles['profiles']['on']['settings']['k'] = 2
        self.repo.write('catalogue/profiles.json', profiles)
        self.repo.commit('profile')
        self.assertEqual(self.repo.selected(), (['uses-class', 'uses-on'], False))

    def test_a_changed_suite_sweeps_its_experiments(self):
        suites = json.loads(json.dumps(SUITES))
        suites['suites']['two']['cap'] = 200
        self.repo.write('catalogue/suites.json', suites)
        self.repo.commit('suite')
        self.assertEqual(self.repo.selected(), (['small', 'uses-class'], False))

    def test_a_new_catalogue_entry_changes_no_old_experiment(self):
        profiles = json.loads(json.dumps(PROFILES))
        profiles['profiles']['fresh'] = {'settings': {'k': 5}}
        self.repo.write('catalogue/profiles.json', profiles)
        self.repo.commit('new profile')
        self.assertEqual(self.repo.selected(), ([], False))

    def test_a_note_is_not_a_change(self):
        specimens = dict(SPECIMENS, note='reworded')
        self.repo.write('catalogue/specimens.json', specimens)
        self.repo.commit('prose')
        self.assertEqual(self.repo.selected(), ([], False))

    def test_a_top_level_catalogue_field_is_the_full_sweep(self):
        self.repo.write('catalogue/specimens.json', dict(SPECIMENS, harness={'commit': 'd' * 40}))
        self.repo.commit('harness pin')
        files, full = self.repo.selected()
        self.assertTrue(full)
        self.assertEqual(len(files), 5)

    def test_code_that_planning_uses_is_the_full_sweep(self):
        (self.repo.root / 'zoo/catalogue.py').write_text('x = 2\n')
        self.repo.commit('code')
        self.assertTrue(self.repo.selected()[1])

    def test_code_planning_does_not_use_is_not(self):
        (self.repo.root / 'zoo/site.py').write_text('x = 2\n')
        self.repo.commit('site')
        self.assertEqual(self.repo.selected(), ([], False))

    def test_the_workflow_is_the_full_sweep(self):
        (self.repo.root / '.github/workflows/test.yml').write_text('b\n')
        self.repo.commit('workflow')
        self.assertTrue(self.repo.selected()[1])

    def test_an_unreadable_base_is_the_full_sweep(self):
        files, reasons, full = ci.select('0' * 40, self.repo.root)
        self.assertTrue(full)
        self.assertEqual(len(files), 5)


class PlanningFilesTest(unittest.TestCase):
    def test_the_real_tree(self):
        files = ci.planning_files(ROOT)
        for name in ('catalogue', 'preflight', 'ci', '__main__', '__init__'):
            self.assertIn(f'zoo/{name}.py', files)
        for name in ('site', 'evidence', 'deaths', 'harness', 'define'):
            self.assertNotIn(f'zoo/{name}.py', files)


class SweepTest(unittest.TestCase):
    def setUp(self):
        ci._CATALOGUE = cat_mod.catalogue()
        self.addCleanup(setattr, ci, '_CATALOGUE', None)

    def test_a_real_experiment_passes(self):
        path = sorted((ROOT / 'experiments').glob('*.json'))[0]
        _, problems, _ = ci.check_experiment(path)
        self.assertEqual(problems, [])

    def test_a_bad_experiment_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, change in (('suites', ['no-such-suite']), ('specimens', ['no-such-specimen'])):
                real = json.loads(sorted((ROOT / 'experiments').glob('*.json'))[0].read_text())
                real[name] = change
                path = Path(tmp) / 'experiments' / f'{name}.json'
                path.parent.mkdir(exist_ok=True)
                path.write_text(json.dumps(real))
                _, problems, _ = ci.check_experiment(path)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn('unknown', problems[0])

    def test_every_arm_is_planned_in_an_experiment(self):
        path = next(p for p in sorted((ROOT / 'experiments').glob('*.json'))
                    if len(cat_mod.arms(cat_mod.experiment(p, ci._CATALOGUE))) > 1)
        original = cat_mod.plan
        seen = []
        cat_mod.plan = lambda exp, shards, cat=None: seen.append(exp.get('arm')) or original(exp, shards, cat)
        self.addCleanup(setattr, cat_mod, 'plan', original)
        _, problems, _ = ci.check_experiment(path)
        self.assertEqual(problems, [])
        expected = [f'{s}:{p}' for s, p in cat_mod.arms(cat_mod.experiment(path, ci._CATALOGUE))]
        self.assertEqual(seen, [None, *expected])

    def test_a_failing_specimen_is_reported_once(self):
        cat = {'specimens': {'specimens': {'n': {'kind': 'neo-original', 'ref': 'a' * 40, 'engine_ref': 'b' * 40,
                                                'toolkit_repository': 'o/t', 'toolkit_ref': 'c' * 40,
                                                'toolkit_path': 'x'}}}}
        ci._CATALOGUE = cat
        failing = ci.check_specimens({'n'}, fetch=lambda *a: None)
        self.assertEqual(list(failing), ['n'])
        self.assertEqual(ci.check_specimens({'n'}, fetch=lambda *a: 'no pins here'), {})


if __name__ == '__main__':
    unittest.main()
