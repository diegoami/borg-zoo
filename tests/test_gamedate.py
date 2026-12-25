import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zoo import catalogue, gamedate

PROBE = '''#include <stdio.h>
#include <time.h>
int main(void) { printf("%lld\\n", (long long)time(NULL)); time(NULL); return 0; }
'''


class GameDateTest(unittest.TestCase):
    def test_only_the_game_sees_the_fixed_date(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {'TZ': 'UTC'}):
            os.environ.pop('LD_PRELOAD', None)
            (Path(tmp) / 'probe.c').write_text(PROBE)
            for name in ('angband', 'other'):
                subprocess.run(['cc', '-o', f'{tmp}/{name}', f'{tmp}/probe.c'], check=True)
            gamedate.install('2026-12-11', f'{tmp}/lib')
            game = subprocess.run([f'{tmp}/angband'], capture_output=True, text=True, check=True)
            other = subprocess.run([f'{tmp}/other'], capture_output=True, text=True, check=True)
        self.assertEqual(int(game.stdout), gamedate.timestamp('2026-12-11'))
        self.assertEqual(game.stderr, 'ZOO_GAME_DATE 2026-12-11\n')
        self.assertNotEqual(int(other.stdout), gamedate.timestamp('2026-12-11'))
        self.assertEqual(other.stderr, '')

    def test_a_game_must_report_the_requested_date(self):
        self.assertIsNone(gamedate.problem('2026-12-11', 'x\nZOO_GAME_DATE 2026-12-11\ny\n'))
        self.assertIn('no date', gamedate.problem('2026-12-11', 'nothing'))
        self.assertIn('2026-12-25', gamedate.problem('2026-12-11', 'ZOO_GAME_DATE 2026-12-25\n'))

    def test_bad_dates_are_refused(self):
        for value in ('2026-13-01', '11 December', 20261211, None):
            with self.assertRaises(ValueError):
                gamedate.parse(value)

    def test_only_native_c_experiments_take_a_date(self):
        path = catalogue.ROOT / 'experiments/bbc-carries-0156-0170-modes-pilot-dated.json'
        cat = catalogue.catalogue()
        exp = catalogue.experiment(path, cat)
        self.assertEqual(exp['game_date'], '2026-12-11')
        rust = next(n for n, s in cat['specimens']['specimens'].items()
                    if s.get('kind') == 'borg-rs' and not s.get('pending'))
        with mock.patch.object(catalogue, '_load', return_value={**exp, 'specimens': [rust]}):
            with self.assertRaisesRegex(ValueError, 'better-borg-c'):
                catalogue.experiment(path, cat)


if __name__ == '__main__':
    unittest.main()
