import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from zoo import landing, other_experiments


class OtherExperimentsTest(unittest.TestCase):
    def test_recent_reports_use_their_own_columns_and_keep_old_links_alive(self):
        now = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            readouts = root / 'readouts'
            readouts.mkdir()
            for slug, completed, column in [
                ('aged-out', '2026-11-15T11:59:59Z', 'Stall reason'),
                ('at-cutoff', '2026-11-15T12:00:00Z', 'Scrolls bought'),
                ('recent', '2026-11-29T10:00:00Z', 'Departure method'),
            ]:
                study = dict(issue=839, title=slug, completed=completed, question='What changed?',
                             summary='One verified case.', columns=[column],
                             rows=[['<script>']], links=[['Evidence', 'runs/example/index.html']])
                (readouts / f'{slug}.json').write_text(json.dumps(study))
            with patch.object(other_experiments, 'READOUTS', readouts):
                other_experiments.build_site(root, now)
            index = (root / 'other-experiments.html').read_text()
            self.assertIn('href="other-experiments/recent.html"', index)
            self.assertIn('Departure method', index)
            self.assertIn('Scrolls bought', index)
            self.assertLess(index.index('recent</h3>'), index.index('at-cutoff</h3>'))
            self.assertNotIn('aged-out', index)
            self.assertIn('&lt;script&gt;', index)
            older = (root / 'other-experiments' / 'aged-out.html').read_text()
            self.assertIn('Stall reason', older)
            self.assertIn('href="../runs/example/index.html"', older)
        self.assertIn('href="other-experiments.html">Other experiments', landing.nav('index.html'))
        self.assertIn('href="../other-experiments.html">Other experiments',
                      landing.nav('deaths/index.html', '../'))
