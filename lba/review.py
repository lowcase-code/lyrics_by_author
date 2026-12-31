"""Self-contained, read-only report. Decisions stay in the CLI."""
from __future__ import annotations

import base64
import hashlib
import re
from collections import Counter
from html import escape
from urllib.parse import urlsplit

from .models import RETRYABLE, public_link

LABELS = {
    "needs_review": "Needs review", "matched": "Matched", "no_match": "No match",
    "network_error": "Network error", "rate_limited": "Rate limited", "deferred": "Deferred",
    "blocked": "Blocked", "provider_error": "Provider error", "rejected": "Rejected",
}

CSS = """
*{box-sizing:border-box}
:root{--ink:#182d30;--dim:#526266;--line:#d9e0dd;--green:#14584c;--paper:#f3f5f2}
body{margin:0;background:var(--paper);color:var(--ink);font:15px/1.5 system-ui,sans-serif}
main,header>div{width:min(1160px,92%);margin:auto}
header{background:var(--ink);color:white;padding:35px 0 29px}
.brand{font:700 12px monospace;letter-spacing:.13em;color:#baecc8;text-transform:uppercase}
h1{font-size:clamp(1.9rem,5vw,3.2rem);letter-spacing:-.045em;margin:8px 0 24px;line-height:1.1}
.metrics,.bar,.filters{display:flex;align-items:center;flex-wrap:wrap;gap:8px}
.metrics{gap:12px 32px;font-size:14px;color:#d5e4e0}
.metrics b{color:white;font-size:22px;font-variant-numeric:tabular-nums;margin-right:5px}
.bar{justify-content:space-between;margin:24px 0 16px}
input,button{font:inherit;border:1px solid #bdcac6;background:white;color:inherit;border-radius:7px;padding:10px 14px}
input{flex:1;max-width:480px;min-width:0}
button,summary{cursor:pointer}
button{font-size:14px;padding:6px 12px}
button[aria-pressed=true]{background:var(--green);color:white;border-color:var(--green)}
button:hover{border-color:var(--green)}
:focus-visible{outline:3px solid #4383d1;outline-offset:3px}
summary,a{font-weight:600;color:var(--green)}
details{margin:6px 0}
aside{background:#e5eee8;padding:10px 20px;border-radius:9px;margin:20px 0}
code,.id{font:14px/1.6 ui-monospace,monospace}
code{background:#edf1ef;color:#103b31;padding:4px 8px;display:block;margin:4px 0;white-space:pre-wrap}
table{background:white;width:100%;border-collapse:collapse;border:1px solid var(--line);table-layout:fixed}
th,td{text-align:left;padding:14px 16px;vertical-align:top;border-bottom:1px solid var(--line)}
th{font-size:13px;color:var(--dim);background:#e9eeeb}
th:first-child{width:10%}th:nth-child(2){width:28%}th:nth-child(3){width:22%}
td,h1,code{overflow-wrap:anywhere}
.id,small,.muted{color:var(--dim)}
small{display:block;font-size:13px;margin:5px 0}
.status{display:inline-block;border-radius:5px;font-weight:600;font-size:13px;background:#edeff1;padding:3px 8px}
[data-status=matched] .status{color:#125c42;background:#dcf3e7}
[data-status=needs_review] .status{color:#80400e;background:#ffedd0}
[data-retry=yes] .status{color:#244c90;background:#e6edff}
.changed{color:#982f2f}
ul{padding-left:18px}
footer{padding:20px 0 40px}
[hidden]{display:none!important}
@media(max-width:760px){
thead{display:none}table,tbody,tr,td{display:block;width:auto}
tr{padding:13px 16px;border-bottom:1px solid var(--line)}
td{border:none;padding:4px 0}.id{float:right;margin-left:12px}
input{flex-basis:100%;max-width:none}}
@media print{.bar,.filters,aside,summary{display:none}header{background:white}
header,.brand,.metrics,.metrics b{color:black}tr{break-inside:avoid}}
"""

SCRIPT = """
const rows = Array.from(document.querySelectorAll('tbody tr'));
const buttons = Array.from(document.querySelectorAll('button[data-filter]'));
const query = document.querySelector('#search');
let statusFilter = '';
function update() {
  const term = query.value.trim().normalize('NFKC').toLowerCase();
  let visible = 0;
  for (const row of rows) {
    const matches = statusFilter === 'changed' ? row.dataset.changed === 'yes'
      : !statusFilter || row.dataset.status === statusFilter;
    row.hidden = !matches || !row.dataset.search.normalize('NFKC').toLowerCase().includes(term);
    if (!row.hidden) visible++;
  }
  document.querySelector('#count').textContent = visible + ' of ' + rows.length + ' tracks';
  document.querySelector('#empty').hidden = visible !== 0;
}
for (const button of buttons) {
  button.addEventListener('click', () => {
    statusFilter = button.dataset.filter;
    for (const b of buttons) b.setAttribute('aria-pressed', String(b === button));
    update();
  });
}
query.addEventListener('input', update);
document.querySelector('.bar').hidden = false;
document.querySelector('.filters').hidden = false;
update();
"""


def _e(value):
    return escape(str(value or ""))


def _source(row):
    label = _e(row.get("source"))
    url = public_link(row.get("url") or "")
    if not url or re.search(r"""[<>"']""", url):
        return label
    host = _e(urlsplit(url).hostname)
    return (f'{label} <a href="{_e(url)}" rel="noopener noreferrer" '
            f'target="_blank">{host} ↗</a>')


def _actions(row):
    code = row["code"]
    if not re.fullmatch(r"(?:[0-9]+(?:-v[0-9]+)?|check-[0-9]+)", code):
        return ""
    commands = []
    if row["outcome"] == "needs_review":
        if row.get("can_approve", bool(row.get("candidate"))):
            commands.append(f"lba --out DIR --approve {code}")
        commands.append(f"lba --out DIR --reject {code}")
    if row["outcome"] in RETRYABLE:
        commands.append("lba LIST --out DIR --retry")
    if row["outcome"] != "matched" and row.get("file_state") in ("missing", "absent", "", None):
        commands.append(f"lba --out DIR --attach {code} FILE")
    if not commands:
        return ""
    return ('<details><summary>CLI commands</summary>'
            + "".join(f"<code>{command}</code>" for command in commands) + "</details>")


def _row(row):
    status = row["outcome"]
    candidate = row.get("candidate") or {}
    search = " ".join(str(record.get(k) or "") for record in (row, candidate)
                      for k in ("code", "artist", "title", "source", "album", "filename", "reason"))
    info = ""
    if candidate:
        fields = [_e(candidate.get(key)) for key in ("artist", "title", "album")]
        if candidate.get("duration"):
            fields.append(_e(candidate["duration"]) + " s")
        info = "<small>Candidate · " + " · ".join(filter(None, fields)) + "</small>"
    attempts = row.get("attempts") or []
    if attempts:
        info += f"<details><summary>Attempts ({len(attempts)})</summary><ul>"
        for attempt in attempts:
            info += "<li>" + " · ".join(_e(attempt[k]) for k in ("provider", "outcome", "detail")
                                        if attempt.get(k)) + "</li>"
        info += "</ul></details>"
    changed = ""
    if row.get("changed"):
        previous = row.get("previous_outcome")
        detail = "New entry"
        if previous:
            values = [LABELS.get(previous, previous), row.get("previous_reason"), row.get("previous_file_state")]
            detail = "Previously · " + " · ".join(_e(v).replace("_", " ") for v in values if v)
        changed = f'<small class="changed">{detail}</small>'
    flag = "yes" if changed else "no"
    retry = "yes" if status in RETRYABLE else "no"
    source = _source(candidate) or _source(row)
    return f"""<tr data-status="{_e(status)}" data-retry="{retry}" data-changed="{flag}" data-search="{_e(search)}">
<td class="id">{_e(row["code"])}</td>
<td><strong>{_e(row["title"])}</strong><small>{_e(row.get("filename"))}</small>{source}</td>
<td><span class="status">{_e(LABELS.get(status, status))}</span>
<small>{_e(row.get("file_state")).replace('_', ' ')}</small>{changed}</td>
<td>{_e(row.get("reason")).replace('_', ' ')}{info}{_actions(row)}</td></tr>"""


def render(data: dict) -> str:
    """Escape every metadata field. Only the static filtering script can run."""
    rows = data["tracks"]
    artist = _e(data["artist"])
    counts = Counter(row["outcome"] for row in rows)
    filters = "".join(
        f'<button data-filter="{key}" aria-pressed="false">{label} · {counts[key]}</button>'
        for key, label in LABELS.items() if counts[key]
    )
    changes = sum(bool(row.get("changed")) for row in rows)
    if changes:
        filters = f'<button data-filter="changed" aria-pressed="false">Changed · {changes}</button>' + filters
    digest = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{digest}'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{artist} · Discography review</title><style>{CSS}</style></head>
<body><header><div><div class="brand">Lyrics by Author &nbsp; / &nbsp; Discography review</div>
<h1>{artist}</h1><div class="metrics"><span><b>{len(rows)}</b> Tracks</span>
<span><b>{counts['matched']}</b> Matched</span><span><b>{counts['needs_review']}</b> Needs review</span>
<span><b>{sum(counts[s] for s in RETRYABLE)}</b> Retry later</span></div></div></header>
<main><div class="bar" hidden><input type="search" id="search" aria-label="Search tracks"
placeholder="Search by ID, title, source or reason"><span class="muted" id="count" role="status"></span></div>
<nav class="filters" aria-label="Filter by status" hidden>
<button data-filter="" aria-pressed="true">All · {len(rows)}</button>{filters}</nav>
<aside><details><summary>How to review a track</summary>
<p>Open the source and check the performer, title and version. Expand CLI commands on the row.
Run one command in your terminal. Replace DIR with the report folder, LIST with the original
discography and FILE with your own TXT file. Quote paths that contain spaces.</p>
<p>Approval accepts the existing local file or saves the candidate if there is no file.
Rejection records your decision. Retry processes all eligible
tracks from the original list. Include --all again for alternate versions.</p>
<p>Changed compares the catalog with the previous run or review action. Rebuilding the report
keeps the comparison and checks local file states again. Refresh this page after running a command.</p>
<code>lba --out DIR --report</code></details></aside>
<table aria-label="Discography"><thead><tr><th>ID</th><th>Track and source</th>
<th>Result and file</th><th>Evidence and next steps</th></tr></thead>
<tbody>{''.join(map(_row, rows))}</tbody></table>
<p id="empty" {'hidden' if rows else ''}>No tracks to display. Try another filter or clear your search.</p>
<footer class="muted">Read-only local report · External links open the source website.</footer>
</main><script>{SCRIPT}</script></body></html>"""
