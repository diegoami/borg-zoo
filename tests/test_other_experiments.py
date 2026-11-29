import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from zoo import landing, other_experiments


class OtherExperimentsTest(unittest.TestCase):
    def test_recent_findings_link_to_comments_and_keep_old_reports_alive(self):
        now = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            readouts = root / 'readouts'
            readouts.mkdir()
            findings = []
            for slug, completed, column in [
                ('aged-out', '2026-11-15T11:59:59Z', 'Stall reason'),
                ('at-cutoff', '2026-11-15T12:00:00Z', 'Scrolls bought'),
                ('recent', '2026-11-29T10:00:00Z', 'Departure method'),
            ]:
                study = dict(issue=839, title=slug, completed=completed, question='What changed?',
                             summary='One verified case.', columns=[column],
                             rows=[['<script>']], links=[['Evidence', 'runs/example/index.html']])
                (readouts / f'{slug}.json').write_text(json.dumps(study))
                findings.append(dict(title=slug, completed=completed, comment=(
                    f'https://github.com/diegoami/borg-zoo/issues/839#issuecomment-{len(findings) + 1}')))
            (readouts / 'findings-index.json').write_text(json.dumps(findings))
            with patch.object(other_experiments, 'READOUTS', readouts):
                other_experiments.build_site(root, now)
            index = (root / 'other-experiments.html').read_text()
            self.assertIn(f'href="{findings[2]["comment"]}">recent</a>', index)
            self.assertIn(f'href="{findings[1]["comment"]}">at-cutoff</a>', index)
            self.assertLess(index.index('>recent</a>'), index.index('>at-cutoff</a>'))
            self.assertNotIn('aged-out', index)
            self.assertNotIn('Departure method', index)
            self.assertFalse((root / 'other-experiments' / 'findings-index.html').exists())
            older = (root / 'other-experiments' / 'aged-out.html').read_text()
            self.assertIn('&lt;script&gt;', older)
            self.assertIn('Stall reason', older)
            self.assertIn('href="../runs/example/index.html"', older)
        self.assertIn('href="other-experiments.html">Other experiments', landing.nav('index.html'))
        self.assertIn('href="../other-experiments.html">Other experiments',
                      landing.nav('deaths/index.html', '../'))
