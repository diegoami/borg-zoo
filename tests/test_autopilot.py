"""zoo autopilot: which pull requests get a pilot, what the pilot is, and the result it posts (borg-zoo#827)."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from zoo import autopilot as ap
from zoo import catalogue as cat_mod

HEAD = 'a' * 40
BASE = 'b' * 40
OTHER = 'c' * 40


def pull(number, sha, labels=('zoo-pilot',), base='track-p'):
    return {'number': number, 'title': f't{number}', 'head': {'sha': sha}, 'base': {'ref': base},
            'labels': [{'name': n} for n in labels]}


class Api:
    """A stand-in for `gh api`: routes by path prefix and records every write."""

    def __init__(self, **routes):
        self.routes, self.writes = routes, []

    def __call__(self, path, method='GET', body=None):
        if method != 'GET':
            self.writes.append((method, path, body))
            return {'number': 99}
        for prefix, value in self.routes.items():
            if path.startswith(prefix):
                return value(path) if callable(value) else value
        raise AssertionError(f'unexpected call {path}')


class NamesTest(unittest.TestCase):
    def test_names_and_branch_round_trip(self):
        self.assertEqual(ap.branch_name(12, HEAD), 'autopilot/pr12-aaaaaaaa')
        self.assertEqual(ap.parse_branch('autopilot/pr12-aaaaaaaa'), (12, 'aaaaaaaa'))
        self.assertIsNone(ap.parse_branch('main'))
        self.assertIsNone(ap.parse_branch('autopilot/pr12-zz'))
        self.assertEqual(ap.experiment_name(12, HEAD), 'autopilot-pr12-aaaaaaaa')


class SelectTest(unittest.TestCase):
    def test_only_labelled_pulls_into_track_p_oldest_first(self):
        api = Api(**{'repos/diegoami/borg-reborn-rs/pulls': [pull(9, HEAD), pull(3, BASE), pull(5, OTHER, labels=('bug',))]})
        self.assertEqual([p['number'] for p in ap.requested_pulls(api, 'zoo-pilot')], [3, 9])

    def test_a_piloted_head_is_not_piloted_again(self):
        pulls = [pull(3, HEAD), pull(4, BASE)]
        branch = ap.branch_name(3, HEAD)
        todo, cancel, deferred = ap.choose(pulls, {branch}, [], limit=5, ran={branch})
        self.assertEqual([(p['number'], kind) for p, kind in todo], [(4, 'new')])
        self.assertEqual((cancel, deferred), ([], []))

    def test_a_pushed_branch_that_never_ran_is_dispatched_again_not_rebuilt(self):
        branch = ap.branch_name(3, HEAD)
        todo, _, _ = ap.choose([pull(3, HEAD)], {branch}, [], limit=1, ran=set())
        self.assertEqual([(p['number'], kind) for p, kind in todo], [(3, 'dispatch')])

    def test_a_new_head_is_piloted_once_and_the_old_run_is_cancelled_but_still_holds_its_slot(self):
        old = {'id': 7, 'branch': ap.branch_name(3, HEAD), 'status': 'in_progress'}
        branches = {ap.branch_name(3, HEAD)}
        todo, cancel, deferred = ap.choose([pull(3, OTHER)], branches, [old], limit=1, ran=branches)
        self.assertEqual([r['id'] for r in cancel], [7])
        self.assertEqual(todo, [])                      # the old pilot may still be running
        self.assertEqual([p['head']['sha'] for p, _ in deferred], [OTHER])
        todo, cancel, _ = ap.choose([pull(3, OTHER)], branches, [], limit=1, ran=branches)  # next scan
        self.assertEqual([p['head']['sha'] for p, _ in todo], [OTHER])

    def test_the_limit_counts_pilots_in_flight_and_defers_the_rest(self):
        running = [{'id': 1, 'branch': ap.branch_name(1, HEAD), 'status': 'queued'}]
        pulls = [pull(1, HEAD), pull(2, BASE), pull(3, OTHER)]
        have = {ap.branch_name(1, HEAD)}
        todo, cancel, deferred = ap.choose(pulls, have, running, limit=2, ran=have)
        self.assertEqual([p['number'] for p, _ in todo], [2])
        self.assertEqual([p['number'] for p, _ in deferred], [3])
        todo, _, deferred = ap.choose(pulls, have, running, limit=1, ran=have)
        self.assertEqual((todo, [p['number'] for p, _ in deferred]), ([], [2, 3]))

    def test_a_run_whose_label_was_removed_is_cancelled(self):
        old = {'id': 7, 'branch': ap.branch_name(3, HEAD), 'status': 'queued'}
        _, cancel, _ = ap.choose([], {ap.branch_name(3, HEAD)}, [old], limit=1, ran=set())
        self.assertEqual([r['id'] for r in cancel], [7])

    def test_dry_run_reports_and_changes_nothing(self):
        api = Api(**{'repos/diegoami/borg-reborn-rs/pulls': [pull(3, HEAD)],
                     'repos/diegoami/borg-zoo/git/matching-refs': [],
                     'repos/diegoami/borg-zoo/actions/workflows/compare.yml/runs': {'workflow_runs': []}})
        report = ap.run_scan(api, dry_run=True)
        self.assertEqual(report['start'], [(3, 'new')])
        self.assertEqual(api.writes, [])

    def test_a_pull_that_cannot_start_is_reported_once_and_does_not_stop_the_rest(self):
        issue = [{'number': 40}]
        comments = []
        api = Api(**{'repos/diegoami/borg-reborn-rs/pulls': [pull(3, HEAD), pull(4, BASE)],
                     'repos/diegoami/borg-zoo/git/matching-refs': [],
                     'repos/diegoami/borg-zoo/actions/workflows/compare.yml/runs': {'workflow_runs': []},
                     'repos/diegoami/borg-zoo/issues?labels': issue,
                     'repos/diegoami/borg-zoo/issues/40/comments': lambda path: comments})

        def start(p, api, shards):
            if p['number'] == 3:
                raise RuntimeError('no harness')
            return {'pull': p['number']}
        import os
        os.environ['AUTOPILOT_MAX'] = '5'
        self.addCleanup(os.environ.pop, 'AUTOPILOT_MAX')
        report = ap.run_scan(api, start=start)
        self.assertEqual([s['pull'] for s in report['started']], [4])
        self.assertEqual([f['pull'] for f in report['failed']], [3])
        self.assertEqual(len(api.writes), 1)
        self.assertIn('could not start', api.writes[0][2]['body'])
        self.assertIn('Posted by the zoo', api.writes[0][2]['body'])
        comments.append({'body': api.writes[0][2]['body']})  # the next run sees it and stays quiet
        api.writes.clear()
        ap.run_scan(api, start=start)
        self.assertEqual(api.writes, [])


class StaleTest(unittest.TestCase):
    def test_only_old_unwanted_idle_branches_go(self):
        import datetime
        now = datetime.datetime(2026, 12, 10, tzinfo=datetime.timezone.utc)
        dates = {'1': '2026-12-01T00:00:00Z', '2': '2026-12-01T00:00:00Z', '3': '2026-12-01T00:00:00Z',
                 '4': '2026-12-09T00:00:00Z'}
        refs = [{'ref': f'refs/heads/autopilot/pr{i}-aaaaaaaa', 'object': {'sha': str(i)}} for i in (1, 2, 3, 4)]
        api = Api(**{'repos/diegoami/borg-zoo/git/matching-refs': refs,
                     'repos/diegoami/borg-zoo/commits/': lambda path: {'commit': {'committer': {'date': dates[path.rsplit('/', 1)[1]]}}}})
        gone = ap.stale_branches(api, {'autopilot/pr1-aaaaaaaa'}, {'autopilot/pr2-aaaaaaaa'}, now)
        self.assertEqual(gone, ['autopilot/pr3-aaaaaaaa'])  # 1 wanted, 2 running, 4 recent


class ReconcileTest(unittest.TestCase):
    def test_a_branch_without_a_run_is_dispatched_again_and_a_branch_with_one_is_left(self):
        branch3, branch4 = ap.branch_name(3, HEAD), ap.branch_name(4, BASE)
        api = Api(**{'repos/diegoami/borg-reborn-rs/pulls': [pull(3, HEAD), pull(4, BASE)],
                     'repos/diegoami/borg-zoo/git/matching-refs': [{'ref': f'refs/heads/{branch3}', 'object': {'sha': 'x'}},
                                                                    {'ref': f'refs/heads/{branch4}', 'object': {'sha': 'y'}}],
                     'repos/diegoami/borg-zoo/actions/workflows/compare.yml/runs?branch=': (
                         lambda path: {'total_count': 1 if branch4 in path else 0}),
                     'repos/diegoami/borg-zoo/actions/workflows/compare.yml/runs?status': {'workflow_runs': []},
                     'repos/diegoami/borg-zoo/commits/': {'commit': {'committer': {'date': '2026-11-28T00:00:00Z'}}}})
        import os
        os.environ['AUTOPILOT_MAX'] = '5'
        self.addCleanup(os.environ.pop, 'AUTOPILOT_MAX')
        built, again = [], []
        report = ap.run_scan(api, start=lambda p, a, s: built.append(p['number']),
                             redo=lambda p, a, s: again.append(p['number']) or {'pull': p['number']})
        self.assertEqual((built, again), ([], [3]))
        self.assertEqual(report['failed'], [])

    def test_a_failing_dispatch_surfaces_so_the_scan_reports_it(self):
        def dispatch(branch, experiment, shards):
            raise RuntimeError('HTTP 502')
        with self.assertRaises(RuntimeError):
            ap.redispatch(pull(3, HEAD), None, 3, dispatch=dispatch)


class InputsTest(unittest.TestCase):
    def reader(self, files):
        return lambda path: files.get(path)

    def test_a_borg_txt_commit_pins_its_scary_list_and_plan(self):
        got = ap.pinned_inputs(self.reader({
            'harness/borg.txt': b'borg_scary_list = scary_monsters.txt\nborg_plan = errands_plan.txt\nx = 1\n',
            'harness/scary_monsters.txt': b'crow\n', 'harness/plans/errands_plan.txt': b'p\n'}))
        self.assertEqual(got['scary_lists'], {'scary_monsters.txt': ap.sha256(b'crow\n')})
        self.assertEqual(got['plans'], {'errands_plan.txt': ap.sha256(b'p\n')})

    def test_a_pborg_yaml_commit_is_read_as_data(self):
        text = b'# c\nborg_stop_king: true\nborg_scary_list: "scary_monsters.txt"   # shipped\nborg_plan: "none"\n'
        got = ap.pinned_inputs(self.reader({'harness/pborg.yaml': text, 'harness/scary_monsters.txt': b'crow\n'}))
        self.assertEqual(got, {'scary_lists': {'scary_monsters.txt': ap.sha256(b'crow\n')}})
        self.assertEqual(ap.parse_settings('borg_a: 5 # n\nborg_b: "x y"\nnot a setting\n'), {'borg_a': '5', 'borg_b': 'x y'})

    def test_no_scary_list_pins_nothing(self):
        self.assertEqual(ap.pinned_inputs(self.reader({'harness/borg.txt': b'borg_scary_list = none\n'})), {})

    def test_a_name_that_leaves_the_folder_or_a_missing_file_is_refused(self):
        for name in ('../../etc/passwd', '.hidden', 'a/b', ''):
            with self.assertRaises(RuntimeError, msg=name):
                ap.pinned_inputs(self.reader({'harness/borg.txt': f'borg_scary_list = {name}\n'.encode(),
                                              'harness/passwd': b'x'}) if name else self.reader({}))
        with self.assertRaises(RuntimeError):
            ap.pinned_inputs(self.reader({'harness/borg.txt': b'borg_scary_list = gone.txt\n'}))

    def test_nothing_of_the_pull_request_is_executed_or_followed(self):
        # a real repository: a script that would write a marker if run, and a symlink as the scary list
        import os
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / 'src', Path(tmp) / 'dst'
            (src / 'harness').mkdir(parents=True)
            dst.mkdir()
            marker = Path(tmp) / 'ran'
            (src / 'harness/pborg-settings.py').write_text(f'open({str(marker)!r}, "w").write("x")\n')
            (src / 'harness/pborg.yaml').write_text('borg_scary_list: "scary_monsters.txt"\n')
            os.symlink('/etc/hostname', src / 'harness/scary_monsters.txt')
            for cmd in (['init', '-q'], ['add', '-A'], ['-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', 'x']):
                subprocess.run(['git', '-C', str(src), *cmd], check=True)
            head = subprocess.run(['git', '-C', str(src), 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()
            subprocess.run(['git', '-C', str(dst), 'init', '-q'], check=True)
            subprocess.run(['git', '-C', str(dst), 'fetch', '-q', str(src), head], check=True)
            self.assertIsNone(ap.read_blob(dst, 'harness/scary_monsters.txt'))        # a symlink is not read
            self.assertEqual(ap.read_blob(dst, 'harness/pborg.yaml'), b'borg_scary_list: "scary_monsters.txt"\n')
            with self.assertRaises(RuntimeError):
                ap.pinned_inputs(lambda path: ap.read_blob(dst, path))
            self.assertFalse(marker.exists())


class GenerateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for folder in ('catalogue', 'definitions', 'experiments'):
            (self.root / folder).mkdir()
        (self.root / 'catalogue/specimens.json').write_text(json.dumps({'harness': {'commit': 'd' * 40}, 'specimens': {}}))
        (self.root / 'catalogue/profiles.json').write_text(json.dumps({'profiles': {}}))
        (self.root / 'catalogue/suites.json').write_text(json.dumps({'suites': {
            'classes-1800-verysmall': {'seeds': [1, 2, 3], 'birth': 'fixed', 'cap': 100000}}}))

    def test_generates_a_checkable_paired_pilot(self):
        scary = {'scary_lists': {'scary_monsters.txt': '1' * 64}}
        path, problems = ap.generate(self.root, 7, HEAD, BASE, scary, scary)
        self.assertEqual(problems, [])
        exp = cat_mod.experiment(path, cat_mod.catalogue(self.root))
        self.assertEqual(exp['specimens'], [ap.specimen_name(BASE), ap.specimen_name(HEAD)])
        self.assertEqual(exp['control'], ap.specimen_name(BASE))
        self.assertEqual(exp['profiles'], ['autopilot-ship'])
        self.assertEqual(exp['suites'], ['classes-1800-verysmall'])
        self.assertTrue(exp['pilot'])
        self.assertEqual(exp['auto_pilot']['head'], HEAD)
        specimens = json.loads((self.root / 'catalogue/specimens.json').read_text())['specimens']
        self.assertEqual(specimens[ap.specimen_name(HEAD)]['scary_lists'], scary['scary_lists'])
        self.assertIn('not a shipped build', specimens[ap.specimen_name(HEAD)]['label'])
        # the generated definition agrees with the catalogue it wrote
        from zoo import define
        _, problems, changes = define.plan(self.root / f'definitions/{exp["name"]}.yaml', self.root)
        self.assertEqual((problems, changes), ([], []))


def cell(specimen, seed, outcome, level=5, turn=100000, cl5=100):
    return {'schema': 'borg-zoo/cell@1', 'suite': 'classes-1800-verysmall', 'specimen': specimen, 'profile': 'autopilot-ship',
            'seed': seed, 'outcome': outcome, 'cap': 100000,
            'final': {'turn': turn, 'max_depth': 3, 'max_level': level},
            'first_turn_at_level': {'5': cl5} if cl5 else {}, 'first_turn_at_depth': {}}


class ResultTest(unittest.TestCase):
    def results(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        name = ap.experiment_name(7, HEAD)
        run = Path(tmp.name) / name / '555-1'
        run.mkdir(parents=True)
        base, head = ap.specimen_name(BASE), ap.specimen_name(HEAD)
        cells = [cell(base, 1, 'death', 3, 5000, None), cell(head, 1, 'turn_cap'),
                 cell(base, 2, 'turn_cap'), cell(head, 2, 'death', 3, 7000, None),
                 cell(base, 3, 'death', 3, 4000, None), cell(head, 3, 'turn_cap')]
        meta = {'run_url': 'https://example/run/555', 'missing_cells': 0,
                'experiment': {'name': name, 'control': base, 'control_profile': 'autopilot-ship',
                               'auto_pilot': {'pull_request': 'diegoami/borg-reborn-rs#7', 'head': HEAD, 'merge_base': BASE}}}
        (run / 'meta.json').write_text(json.dumps(meta))
        (run / 'cells.jsonl').write_text(''.join(json.dumps(c) + '\n' for c in cells))
        return tmp.name

    def test_the_result_names_both_builds_and_the_pairing(self):
        loaded = ap.load_result(self.results(), ap.experiment_name(7, HEAD), '555-1')
        text = ap.result_text(*loaded)
        self.assertIn('diegoami/borg-reborn-rs#7', text)
        self.assertIn('rescued 2', text)
        self.assertIn('newly killed 1', text)
        self.assertIn('| head `aaaaaaaa` | 3 | 1 / 3 |', text)
        self.assertIn('| merge base `bbbbbbbb` | 3 | 2 / 3 |', text)

    def test_only_the_exact_run_and_attempt_is_ever_used(self):
        results = self.results()
        name = ap.experiment_name(7, HEAD)
        self.assertEqual(ap.load_result(results, name, '555-1')[0]['run_url'], 'https://example/run/555')
        for other in ('555-2', '555', '556-1', '55-1'):
            self.assertIsNone(ap.load_result(results, name, other), other)

    def test_identical_results_have_no_p_value_and_still_report(self):
        meta, cells = ap.load_result(self.results(), ap.experiment_name(7, HEAD), '555-1')
        base, head = ap.specimen_name(BASE), ap.specimen_name(HEAD)
        same = [dict(c, specimen=s, outcome='turn_cap') for c in cells[:1] for s in (base, head)]
        text = ap.result_text(meta, same)
        self.assertIn('n/a', text)
        self.assertIn('rescued 0', text)

    def test_missing_cells_are_called_out(self):
        meta, cells = ap.load_result(self.results(), ap.experiment_name(7, HEAD), '555-1')
        meta['missing_cells'] = 4
        self.assertIn('4 cells have no record', ap.result_text(meta, cells))

    def test_report_posts_once_and_skips_cancelled_runs(self):
        results = self.results()
        comments = []
        api = Api(**{'repos/diegoami/borg-zoo/issues?labels': [{'number': 40}],
                     'repos/diegoami/borg-zoo/issues/40/comments': lambda path: comments})

        class A:
            branch, run_id, attempt, conclusion, dry_run = ap.branch_name(7, HEAD), '555', '1', 'success', False
        A.results = results
        self.assertEqual(ap.run_report(A, api), 0)
        self.assertEqual(len(api.writes), 1)
        body = api.writes[0][2]['body']
        self.assertIn('autopilot result pr=7', body)
        comments.append({'body': body})
        api.writes.clear()
        ap.run_report(A, api)
        self.assertEqual(api.writes, [])
        A.conclusion = 'cancelled'
        ap.run_report(A, api)
        self.assertEqual(api.writes, [])
        A.conclusion, A.run_id = 'failure', '556'
        ap.run_report(A, api)
        self.assertIn('failure', api.writes[0][2]['body'])
        api.writes.clear()
        A.conclusion, A.attempt = 'success', '2'      # attempt 2 left nothing: attempt 1's numbers are not used
        A.run_id = '555'
        ap.run_report(A, api)
        self.assertIn('left no result', api.writes[0][2]['body'])
        self.assertNotIn('rescued', api.writes[0][2]['body'])


if __name__ == '__main__':
    unittest.main()
