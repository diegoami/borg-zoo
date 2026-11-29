"""Link to recent experiment findings and preserve existing report URLs."""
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
    index_path = READOUTS / 'findings-index.json'
    for path in READOUTS.glob('*.json'):
        if path == index_path:
            continue
        study = json.loads(path.read_text())
        completed = datetime.fromisoformat(study['completed'])
        report_name = f'{path.stem}.html'
        report = (f'<h1>Borg zoo</h1>{nav(INDEX_PATH, "../")}'
                  + study_section(study, completed, '../'))
        (archive / report_name).write_text(page(study['title'], report, base='../'))
    findings = json.loads(index_path.read_text())
    recent = []
    for finding in findings:
        completed = datetime.fromisoformat(finding['completed']).astimezone(timezone.utc)
        if cutoff <= completed <= now:
            recent.append((completed, finding))
    recent.sort(key=lambda entry: entry[0], reverse=True)

    parts = [
        f'<h1>Borg zoo</h1>{nav(INDEX_PATH)}',
        '<h2>Other experiments</h2>',
        '<p class="lead">Findings from the last 14 days.</p>',
    ]
    if recent:
        parts.append('<ul>')
        for completed, finding in recent:
            parts.append(f'<li><a href="{esc(finding["comment"])}">{esc(finding["title"])}</a>'
                         f' <span class="muted">· {completed:%Y-%m-%d} UTC</span></li>')
        parts.append('</ul>')
    else:
        parts.append('<p class="muted">No findings from the last 14 days.</p>')
    parts.append('<p><a href="scenarios/index.html">Saved and synthetic scenario archive</a></p>')
    (out / INDEX_PATH).write_text(page('Other experiments · borg-zoo', ''.join(parts)))
