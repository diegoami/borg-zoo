"""Publish recent specialist studies and keep their report URLs available."""
from datetime import datetime, timedelta, timezone
import json

from . import catalogue
from .site import esc, page, table

INDEX_PATH = 'other-experiments.html'
READOUTS = catalogue.ROOT / 'reports' / 'other-experiments'


def study_section(study, completed, base=''):
    issue = int(study['issue'])
    links = []
    for label, url in study['links']:
        href = url if url.startswith('https://') else base + url
        links.append(f'<a href="{esc(href)}">{esc(label)}</a>')
    return (
        f'<section><h3>{esc(study["title"])}</h3>'
        f'<p class="muted">{completed:%Y-%m-%d} UTC · '
        f'<a href="{catalogue.ISSUES_URL}{issue}">#{issue}</a></p>'
        f'<p>{esc(study["question"])}</p>'
        f'<p class="answer">{esc(study["summary"])}</p>'
        + table(study['columns'], [[esc(value) for value in row] for row in study['rows']],
                left=len(study['columns']))
        + '<p>' + ' · '.join(links) + '</p></section>'
    )


def build_site(out, now=None):
    from .landing import nav

    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=14)
    archive = out / 'other-experiments'
    archive.mkdir()
    recent = []
    for path in READOUTS.glob('*.json'):
        study = json.loads(path.read_text())
        completed = datetime.fromisoformat(study['completed'])
        report_name = f'{path.stem}.html'
        report = (f'<h1>Borg zoo</h1>{nav(INDEX_PATH, "../")}'
                  + study_section(study, completed, '../'))
        (archive / report_name).write_text(page(study['title'], report, base='../'))
        if cutoff <= completed <= now:
            recent.append((completed, report_name, study))
    recent.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)

    parts = [
        f'<h1>Borg zoo</h1>{nav(INDEX_PATH)}',
        '<h2>Other experiments</h2>',
        '<p class="lead">Shopping, saved characters, and diagnostics completed in the last 14 days.</p>',
        '<p><a href="scenarios/index.html">Browse the saved and synthetic scenario archive</a></p>',
    ]
    for completed, report_name, study in recent:
        permanent_link = ['Permanent report', f'other-experiments/{report_name}']
        parts.append(study_section({**study, 'links': [*study['links'], permanent_link]}, completed))
    if not recent:
        parts.append('<p class="muted">No other experiments completed in the last 14 days.</p>')
    (out / INDEX_PATH).write_text(page('Other experiments · borg-zoo', ''.join(parts)))
