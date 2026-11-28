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
        todo, cancel, deferred = ap.choose(pulls, {ap.branch_name(3, HEAD)}, [], limit=5)
        self.assertEqual([p['number'] for p in todo], [4])
        self.assertEqual((cancel, deferred), ([], []))

    def test_a_new_head_is_piloted_once_and_the_old_run_is_cancelled(self):
        old = {'id': 7, 'branch': ap.branch_name(3, HEAD), 'status': 'in_progress'}
        todo, cancel, deferred = ap.choose([pull(3, OTHER)], {ap.branch_name(3, HEAD)}, [old], limit=1)
        self.assertEqual([p['head']['sha'] for p in todo], [OTHER])
        self.assertEqual([r['id'] for r in cancel], [7])

    def test_the_limit_counts_pilots_in_flight_and_defers_the_rest(self):
        running = [{'id': 1, 'branch': ap.branch_name(1, HEAD), 'status': 'queued'}]
        pulls = [pull(1, HEAD), pull(2, BASE), pull(3, OTHER)]
        todo, cancel, deferred = ap.choose(pulls, {ap.branch_name(1, HEAD)}, running, limit=2)
        self.assertEqual([p['number'] for p in todo], [2])
        self.assertEqual([p['number'] for p in deferred], [3])
        todo, _, deferred = ap.choose(pulls, {ap.branch_name(1, HEAD)}, running, limit=1)
        self.assertEqual((todo, [p['number'] for p in deferred]), ([], [2, 3]))

    def test_a_run_whose_label_was_removed_is_cancelled(self):
        old = {'id': 7, 'branch': ap.branch_name(3, HEAD), 'status': 'queued'}
        _, cancel, _ = ap.choose([], {ap.branch_name(3, HEAD)}, [old], limit=1)
        self.assertEqual([r['id'] for r in cancel], [7])

    def test_dry_run_reports_and_changes_nothing(self):
        api = Api(**{'repos/diegoami/borg-reborn-rs/pulls': [pull(3, HEAD)],
                     'repos/diegoami/borg-zoo/git/matching-refs': [],
                     'repos/diegoami/borg-zoo/actions/workflows/compare.yml/runs': {'workflow_runs': []}})
        report = ap.run_scan(api, dry_run=True)
        self.assertEqual(report['start'], [3])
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


class InputsTest(unittest.TestCase):
    def tree(self, files):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, text in files.items():
            path = Path(tmp.name) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return tmp.name

    def test_a_borg_txt_commit_pins_its_scary_list_and_plan(self):
        tree = self.tree({'harness/borg.txt': 'borg_scary_list = scary_monsters.txt\nborg_plan = errands_plan.txt\nx = 1\n',
                          'harness/scary_monsters.txt': 'crow\n', 'harness/plans/errands_plan.txt': 'p\n'})
        got = ap.pinned_inputs(tree)
        self.assertEqual(list(got['scary_lists']), ['scary_monsters.txt'])
        self.assertEqual(got['scary_lists']['scary_monsters.txt'], ap.sha256(b'crow\n'))
        self.assertEqual(got['plans']['errands_plan.txt'], ap.sha256(b'p\n'))

    def test_no_scary_list_pins_nothing(self):
        tree = self.tree({'harness/borg.txt': 'borg_scary_list = none\n'})
        self.assertEqual(ap.pinned_inputs(tree), {})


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
        loaded = ap.load_result(self.results(), ap.experiment_name(7, HEAD), '555')
        text = ap.result_text(*loaded)
        self.assertIn('diegoami/borg-reborn-rs#7', text)
        self.assertIn('rescued 2', text)
        self.assertIn('newly killed 1', text)
        self.assertIn('| head `aaaaaaaa` | 3 | 1 / 3 |', text)
        self.assertIn('| merge base `bbbbbbbb` | 3 | 2 / 3 |', text)

    def test_the_run_is_found_by_its_id_with_or_without_the_attempt(self):
        results = self.results()
        run = Path(results) / ap.experiment_name(7, HEAD) / '555-2'
        run.mkdir()
        (run / 'meta.json').write_text(json.dumps({'run_url': 'second', 'experiment': {}}))
        (run / 'cells.jsonl').write_text('')
        name = ap.experiment_name(7, HEAD)
        self.assertEqual(ap.load_result(results, name, '555-1')[0]['run_url'], 'https://example/run/555')
        self.assertEqual(ap.load_result(results, name, '555-2')[0]['run_url'], 'second')
        self.assertEqual(ap.load_result(results, name)[0]['run_url'], 'second')

    def test_identical_results_have_no_p_value_and_still_report(self):
        meta, cells = ap.load_result(self.results(), ap.experiment_name(7, HEAD))
        base, head = ap.specimen_name(BASE), ap.specimen_name(HEAD)
        same = [dict(c, specimen=s, outcome='turn_cap') for c in cells[:1] for s in (base, head)]
        text = ap.result_text(meta, same)
        self.assertIn('n/a', text)
        self.assertIn('rescued 0', text)

    def test_missing_cells_are_called_out(self):
        meta, cells = ap.load_result(self.results(), ap.experiment_name(7, HEAD))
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


if __name__ == '__main__':
    unittest.main()
