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


def pull(number, sha, labels=('zoo-pilot',), base='track-p2'):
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
    def test_only_labelled_pulls_into_track_p2_oldest_first(self):
        requests = []

        def api(path):
            requests.append(path)
            return [pull(9, HEAD), pull(3, BASE), pull(5, OTHER, labels=('bug',))]

        self.assertEqual([p['number'] for p in ap.requested_pulls(api, 'zoo-pilot')], [3, 9])
        self.assertEqual(requests, ['repos/diegoami/Parametrized-Borg/pulls?state=open&base=track-p2&per_page=100&page=1'])

    def test_comparison_resolves_the_track_p2_merge_base_for_the_exact_head(self):
        def api(path):
            self.assertEqual(path, f'repos/diegoami/Parametrized-Borg/compare/track-p2...{HEAD}')
            return {'merge_base_commit': {'sha': BASE}}

        self.assertEqual(ap.merge_base(api, HEAD), BASE)

    def test_a_piloted_head_is_not_piloted_again(self):
        pulls = [pull(3, HEAD), pull(4, BASE)]
        branch = ap.branch_name(3, HEAD)
        todo, cancel, room = ap.choose(pulls, {branch}, [], limit=5, ran={branch})
        self.assertEqual([(p['number'], kind) for p, kind in todo], [(4, 'new')])
        self.assertEqual((cancel, room), ([], 5))

    def test_a_pushed_branch_that_never_ran_is_dispatched_again_not_rebuilt(self):
        branch = ap.branch_name(3, HEAD)
        todo, _, _ = ap.choose([pull(3, HEAD)], {branch}, [], limit=1, ran=set())
        self.assertEqual([(p['number'], kind) for p, kind in todo], [(3, 'dispatch')])

    def test_a_new_head_is_piloted_once_and_the_old_run_is_cancelled_but_still_holds_its_slot(self):
        old = {'id': 7, 'branch': ap.branch_name(3, HEAD), 'status': 'in_progress'}
        branches = {ap.branch_name(3, HEAD)}
        todo, cancel, room = ap.choose([pull(3, OTHER)], branches, [old], limit=1, ran=branches)
        self.assertEqual([r['id'] for r in cancel], [7])
        self.assertEqual(room, 0)                       # the old pilot may still be running
        todo, cancel, room = ap.choose([pull(3, OTHER)], branches, [], limit=1, ran=branches)  # next scan
        self.assertEqual(([p['head']['sha'] for p, _ in todo], room), ([OTHER], 1))

    def test_the_room_counts_pilots_in_flight(self):
        running = [{'id': 1, 'branch': ap.branch_name(1, HEAD), 'status': 'queued'}]
        pulls = [pull(1, HEAD), pull(2, BASE), pull(3, OTHER)]
        have = {ap.branch_name(1, HEAD)}
        todo, _, room = ap.choose(pulls, have, running, limit=2, ran=have)
        self.assertEqual(([p['number'] for p, _ in todo], room), ([2, 3], 1))
        self.assertEqual(ap.choose(pulls, have, running, limit=1, ran=have)[2], 0)

    def test_a_run_whose_label_was_removed_is_cancelled(self):
        old = {'id': 7, 'branch': ap.branch_name(3, HEAD), 'status': 'queued'}
        _, cancel, _ = ap.choose([], {ap.branch_name(3, HEAD)}, [old], limit=1, ran=set())
        self.assertEqual([r['id'] for r in cancel], [7])

    def test_a_head_backing_off_is_left_out_and_does_not_cancel_its_run(self):
        branch = ap.branch_name(3, HEAD)
        todo, cancel, _ = ap.choose([pull(3, HEAD), pull(4, BASE)], set(), [], limit=1, skip={branch})
        self.assertEqual([p['number'] for p, _ in todo], [4])

    def test_a_branch_whose_runs_were_all_cancelled_is_dispatched_again(self):
        branch = ap.branch_name(3, HEAD)
        runs = {'cancelled': {'workflow_runs': [{'conclusion': 'cancelled'}]},
                'failed': {'workflow_runs': [{'conclusion': 'cancelled'}, {'conclusion': 'failure'}]},
                'running': {'workflow_runs': [{'conclusion': None}]}, 'none': {'workflow_runs': []}}
        for kind, expected in (('cancelled', set()), ('failed', {branch}), ('running', {branch}), ('none', set())):
            api = Api(**{'repos/diegoami/borg-zoo/actions/workflows/compare.yml/runs?branch=': runs[kind]})
            self.assertEqual(ap.ran_branches(api, {branch}), expected, kind)

    def test_dry_run_reports_and_changes_nothing(self):
        api = Api(**{'repos/diegoami/Parametrized-Borg/pulls': [pull(3, HEAD)],
                     'repos/diegoami/borg-zoo/git/matching-refs': [],
                     'repos/diegoami/borg-zoo/issues?labels': [],
                     'repos/diegoami/borg-zoo/actions/workflows/compare.yml/runs': {'workflow_runs': []}})
        report = ap.run_scan(api, dry_run=True)
        self.assertEqual(report['candidates'], [(3, 'new')])
        self.assertEqual(api.writes, [])

    def scan_api(self, pulls, comments):
        return Api(**{'repos/diegoami/Parametrized-Borg/pulls': pulls,
                      'repos/diegoami/borg-zoo/git/matching-refs': [],
                      'repos/diegoami/borg-zoo/actions/workflows/compare.yml/runs': {'workflow_runs': []},
                      'repos/diegoami/borg-zoo/issues?labels': [{'number': 40}],
                      'repos/diegoami/borg-zoo/issues/40/comments': lambda path: comments})

    def test_a_pull_that_cannot_be_prepared_does_not_block_the_ones_behind_it(self):
        import os
        os.environ['AUTOPILOT_MAX'] = '1'
        self.addCleanup(os.environ.pop, 'AUTOPILOT_MAX')
        comments = []
        api = self.scan_api([pull(3, HEAD), pull(4, BASE), pull(5, OTHER)], comments)

        def start(p, api, shards):
            if p['number'] == 3:
                raise RuntimeError('no harness')
            return {'pull': p['number']}
        report = ap.run_scan(api, start=start)
        self.assertEqual([s['pull'] for s in report['started']], [4])
        self.assertEqual([f['pull'] for f in report['failed']], [3])
        self.assertEqual(report['deferred'], [5])       # the slot is taken by 4, not by the failed attempt
        self.assertEqual(len(api.writes), 1)
        self.assertIn('attempt 1', api.writes[0][2]['body'])
        self.assertIn('Posted by the zoo', api.writes[0][2]['body'])

    def test_an_outside_comment_cannot_use_up_a_heads_attempts(self):
        import datetime
        marker = ap.MARK.format(kind='new-failed', pr=3, head='aaaaaaaa')
        spam = [{'body': marker, 'created_at': '2026-11-28T12:00:00Z', 'user': {'login': 'someone-else'}}] * 6
        api = Api(**{'repos/diegoami/borg-zoo/issues/40/comments': spam + [
            {'body': marker, 'created_at': '2026-11-28T11:00:00Z', 'user': {'login': ap.BOT}}]})
        history = ap.failure_history(api, 40)
        self.assertEqual(len(history[(3, 'aaaaaaaa')]), 1)
        self.assertFalse(ap.already_posted(Api(**{'repos/diegoami/borg-zoo/issues/40/comments': spam}), 40, marker))

    def test_a_failed_notification_does_not_stop_the_queue_and_is_reported(self):
        import os
        os.environ['AUTOPILOT_MAX'] = '1'
        self.addCleanup(os.environ.pop, 'AUTOPILOT_MAX')
        api = self.scan_api([pull(3, HEAD), pull(4, BASE)], [])
        plain = api.__call__

        def broken(path, method='GET', body=None):
            if method == 'POST':
                raise RuntimeError('HTTP 403')
            return plain(path, method, body)

        def start(p, api, shards):
            if p['number'] == 3:
                raise RuntimeError('no harness')
            return {'pull': p['number']}
        report = ap.run_scan(broken, start=start)
        self.assertEqual([s['pull'] for s in report['started']], [4])
        self.assertEqual(len(report['notify_errors']), 1)
        self.assertIn('HTTP 403', report['notify_errors'][0])

    def test_failures_back_off_and_stop_after_the_maximum(self):
        import datetime
        t0 = datetime.datetime(2026, 11, 28, 12, 0, tzinfo=datetime.timezone.utc)
        minutes = lambda n: t0 + datetime.timedelta(minutes=n)  # noqa: E731
        key = (3, 'aaaaaaaa')
        self.assertEqual(ap.backing_off({}, t0), set())
        self.assertEqual(ap.backing_off({key: [t0]}, minutes(10)), {key})
        self.assertEqual(ap.backing_off({key: [t0]}, minutes(31)), set())
        self.assertEqual(ap.backing_off({key: [t0, minutes(31)]}, minutes(31 + 45)), {key})   # now 60 min
        self.assertEqual(ap.backing_off({key: [t0, minutes(31)]}, minutes(31 + 61)), set())
        self.assertEqual(ap.backing_off({key: [t0] * 5}, minutes(100000)), {key})              # given up

    def test_a_failed_head_is_not_tried_again_until_its_back_off_ends(self):
        import datetime
        import os
        os.environ['AUTOPILOT_MAX'] = '1'
        self.addCleanup(os.environ.pop, 'AUTOPILOT_MAX')
        failed_at = datetime.datetime(2026, 11, 28, 12, 0, tzinfo=datetime.timezone.utc)
        comments = [{'body': ap.MARK.format(kind='new-failed', pr=3, head='aaaaaaaa'), 'created_at': '2026-11-28T12:00:00Z',
                     'user': {'login': ap.BOT}}]
        tried = []

        def start(p, api, shards):
            tried.append(p['number'])
            return {'pull': p['number']}
        api = self.scan_api([pull(3, HEAD), pull(4, BASE)], comments)
        ap.run_scan(api, start=start, now=failed_at + datetime.timedelta(minutes=10))
        self.assertEqual(tried, [4])
        tried.clear()
        api = self.scan_api([pull(3, HEAD)], comments)
        ap.run_scan(api, start=start, now=failed_at + datetime.timedelta(minutes=40))
        self.assertEqual(tried, [3])

class ReconcileTest(unittest.TestCase):
    def test_a_branch_without_a_run_is_dispatched_again_and_a_branch_with_one_is_left(self):
        branch3, branch4 = ap.branch_name(3, HEAD), ap.branch_name(4, BASE)
        api = Api(**{'repos/diegoami/Parametrized-Borg/pulls': [pull(3, HEAD), pull(4, BASE)],
                     'repos/diegoami/borg-zoo/git/matching-refs': [{'ref': f'refs/heads/{branch3}', 'object': {'sha': 'x'}},
                                                                    {'ref': f'refs/heads/{branch4}', 'object': {'sha': 'y'}}],
                     'repos/diegoami/borg-zoo/actions/workflows/compare.yml/runs?branch=': (
                         lambda path: {'workflow_runs': [{'conclusion': 'success'}] if branch4 in path else []}),
                     'repos/diegoami/borg-zoo/issues?labels': [{'number': 40}],
                     'repos/diegoami/borg-zoo/issues/40/comments': [],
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


class ReportPendingTest(unittest.TestCase):
    def runs(self):
        return [{'id': 555, 'run_attempt': 1, 'conclusion': 'success', 'head_branch': ap.branch_name(7, HEAD)},
                {'id': 556, 'run_attempt': 1, 'conclusion': 'cancelled', 'head_branch': ap.branch_name(8, BASE)},
                {'id': 557, 'run_attempt': 1, 'conclusion': 'failure', 'head_branch': ap.branch_name(9, OTHER)}]

    def test_only_finished_pilot_branches_are_listed(self):
        api = Api(**{'repos/diegoami/borg-zoo/actions/workflows/compare.yml/runs': {'workflow_runs': self.runs() + [
            {'id': 1, 'run_attempt': 1, 'conclusion': 'success', 'head_branch': 'definition/x'}]}})
        self.assertEqual([r['id'] for r in ap.finished_pilot_runs(api)], [555, 556, 557])

    def test_each_run_is_reported_once_whoever_gets_there_first(self):
        results = ResultTest.results(self)
        comments = []
        api = Api(**{'repos/diegoami/borg-zoo/issues?labels': [{'number': 40}],
                     'repos/diegoami/borg-zoo/issues/40/comments': lambda path: comments})
        done = ap.report_pending(api, results, runs=self.runs())
        self.assertEqual(done, [555, 556, 557])
        bodies = [w[2]['body'] for w in api.writes]
        self.assertEqual(len(bodies), 2)                  # the cancelled run has nothing to say
        self.assertTrue(any('rescued' in b for b in bodies) and any('failure' in b for b in bodies))
        comments.extend({'body': b, 'user': {'login': ap.BOT}} for b in bodies)
        api.writes.clear()
        ap.report_pending(api, results, runs=self.runs())  # the next scan posts nothing again
        self.assertEqual(api.writes, [])

    def test_one_run_failing_to_post_does_not_stop_the_others(self):
        results = ResultTest.results(self)
        calls = []

        def api(path, method='GET', body=None):
            if path.startswith('repos/diegoami/borg-zoo/issues?labels'):
                return [{'number': 40}]
            if path.endswith('/comments?per_page=100&page=1'):
                return []
            calls.append(body['body'])
            if 'failure' in body['body']:
                raise RuntimeError('HTTP 503')
            return {}
        with self.assertRaises(RuntimeError) as got:
            ap.report_pending(api, results, runs=self.runs())
        self.assertIn('run 557', str(got.exception))
        self.assertEqual(len(calls), 2)                    # the success was still tried, before the failure


class WorktreeTest(unittest.TestCase):
    def sh(self, *args, cwd=None):
        return subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=True).stdout

    def test_a_pilot_that_fails_half_way_leaves_nothing_for_the_next_one(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root, origin = Path(tmp.name) / 'root', Path(tmp.name) / 'origin.git'
        for folder in ('catalogue', 'definitions', 'experiments'):
            (root / folder).mkdir(parents=True)
        (root / 'definitions/.keep').write_text('')
        (root / 'experiments/.keep').write_text('')
        (root / 'catalogue/specimens.json').write_text(json.dumps({'harness': {'commit': 'd' * 40}, 'specimens': {
            # the pilot of HEAD collides with a specimen of that name pinned differently: preparation fails
            # after its definition was written
            ap.specimen_name(HEAD): {'repository': ap.SOURCE, 'ref': OTHER, 'kind': 'borg-rs'}}}))
        (root / 'catalogue/profiles.json').write_text(json.dumps({'profiles': {}}))
        (root / 'catalogue/suites.json').write_text(json.dumps({'suites': {
            'classes-1800-verysmall': {'seeds': [1, 2, 3], 'birth': 'fixed', 'cap': 100000}}}))
        self.sh('git', 'init', '-q', cwd=root)
        self.sh('git', 'add', '-A', cwd=root)
        self.sh('git', '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', 'main', cwd=root)
        self.sh('git', 'init', '-q', '--bare', str(origin))
        self.sh('git', 'remote', 'add', 'origin', str(origin), cwd=root)
        dispatched = []
        api = lambda path, method='GET', body=None: {'merge_base_commit': {'sha': BASE}}  # noqa: E731
        inputs = lambda sha: {}  # noqa: E731

        def start(number, head):
            return ap.start_pilot(pull(number, head), api, 3, root=root, inputs_of=inputs,
                                  dispatch=lambda *a: dispatched.append(a))
        with self.assertRaises(RuntimeError):
            start(3, HEAD)
        self.assertEqual(self.sh('git', 'status', '--porcelain', cwd=root), '')       # no catalogue change, no definition
        self.assertEqual(len(self.sh('git', 'worktree', 'list', cwd=root).splitlines()), 1)
        self.assertEqual(dispatched, [])
        started = start(4, OTHER)                                                      # a later pilot is clean
        files = self.sh('git', '--git-dir', str(origin), 'diff-tree', '--no-commit-id', '--name-only', '-r',
                        started['branch']).split()
        self.assertEqual(sorted(files), ['catalogue/profiles.json', 'catalogue/specimens.json',
                                         f'definitions/{ap.experiment_name(4, OTHER)}.yaml',
                                         f'experiments/{ap.experiment_name(4, OTHER)}.json'])
        self.assertEqual(self.sh('git', 'status', '--porcelain', cwd=root), '')
        self.assertEqual(dispatched, [(ap.branch_name(4, OTHER), f'experiments/{ap.experiment_name(4, OTHER)}.json', 3)])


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
        self.assertEqual(exp['auto_pilot']['base_branch'], 'track-p2')
        self.assertEqual(exp['auto_pilot']['merge_base'], BASE)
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
                               'auto_pilot': {'pull_request': 'diegoami/Parametrized-Borg#7', 'head': HEAD, 'merge_base': BASE}}}
        (run / 'meta.json').write_text(json.dumps(meta))
        (run / 'cells.jsonl').write_text(''.join(json.dumps(c) + '\n' for c in cells))
        return tmp.name

    def test_the_result_names_both_builds_and_the_pairing(self):
        loaded = ap.load_result(self.results(), ap.experiment_name(7, HEAD), '555-1')
        text = ap.result_text(*loaded)
        self.assertIn('diegoami/Parametrized-Borg#7', text)
        self.assertIn('`track-p` merge base `bbbbbbbb`', text)
        self.assertIn('rescued 2', text)
        self.assertIn('newly killed 1', text)
        self.assertIn('| head `aaaaaaaa` | 3 | 1 / 3 |', text)
        self.assertIn('| merge base `bbbbbbbb` | 3 | 2 / 3 |', text)

    def test_new_results_name_the_recorded_base_branch(self):
        meta, cells = ap.load_result(self.results(), ap.experiment_name(7, HEAD), '555-1')
        meta['experiment']['auto_pilot']['base_branch'] = 'track-p2'
        self.assertIn('`track-p2` merge base `bbbbbbbb`', ap.result_text(meta, cells))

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

    def pr_report(self, pr_api, comments=()):
        results = self.results()
        api = Api(**{'repos/diegoami/borg-zoo/issues?labels': [{'number': 40}],
                     'repos/diegoami/borg-zoo/issues/40/comments': lambda path: [
                         {'body': 'x', 'user': {'login': ap.BOT}}]})

        class A:
            branch, run_id, attempt, conclusion, dry_run = ap.branch_name(7, HEAD), '555', '1', 'success', False
        A.results = results
        import os
        os.environ['PR_TOKEN'] = 'token'
        self.addCleanup(os.environ.pop, 'PR_TOKEN')
        return A, api

    def test_a_rejected_pr_comment_fails_the_job_and_a_rerun_posts_it_once(self):
        posted, existing = [], []

        def rejecting(path, method='GET', body=None):
            if path == 'user':
                return {'login': 'owner'}
            if method == 'POST':
                raise RuntimeError('HTTP 403')
            return existing
        A, api = self.pr_report(rejecting)
        with self.assertRaises(RuntimeError):
            ap.run_report(A, api, rejecting)

        def working(path, method='GET', body=None):
            if path == 'user':
                return {'login': 'owner'}
            if method == 'POST':
                posted.append(body['body'])
                existing.append({'body': body['body'], 'user': {'login': 'owner'}})
                return {}
            return existing
        ap.run_report(A, api, working)
        ap.run_report(A, api, working)                       # a second rerun posts nothing more
        self.assertEqual(len(posted), 1)
        # a stranger's comment carrying the marker is no record: the owner's own comment is what counts
        existing[:] = [{'body': posted[0], 'user': {'login': 'stranger'}}]
        ap.run_report(A, api, working)
        self.assertEqual(len(posted), 2)

    def test_a_failing_tracking_issue_does_not_stop_the_pull_request_comment_and_vice_versa(self):
        posted = []

        def pr_ok(path, method='GET', body=None):
            if path == 'user':
                return {'login': 'owner'}
            if method == 'POST':
                posted.append(path)
                return {}
            return []

        def pr_broken(path, method='GET', body=None):
            if path == 'user':
                return {'login': 'owner'}
            raise RuntimeError('HTTP 403')

        def tracking_down(path, method='GET', body=None):
            raise RuntimeError('HTTP 503')
        A, _ = self.pr_report(None)
        with self.assertRaises(RuntimeError) as got:
            ap.run_report(A, tracking_down, pr_ok)
        self.assertEqual(posted, [f'repos/diegoami/Parametrized-Borg/issues/7/comments'])   # the PR got its comment
        self.assertIn('tracking issue', str(got.exception))
        self.assertNotIn('Parametrized-Borg#7', str(got.exception))
        tracked = []
        up = Api(**{'repos/diegoami/borg-zoo/issues?labels': [{'number': 40}],
                    'repos/diegoami/borg-zoo/issues/40/comments': []})
        with self.assertRaises(RuntimeError) as got:
            ap.run_report(A, up, pr_broken)
        self.assertEqual(len(up.writes), 1)                                           # the tracking issue got its own
        self.assertIn('Parametrized-Borg#7', str(got.exception))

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
        comments.append({'body': body, 'user': {'login': ap.BOT}})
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
