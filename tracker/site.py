"""Build the two-page deal board for GitHub Pages (docs/).

Page 1 (index.html):      Active deals (you've replied; still being negotiated or underway)
                          and Past accepted deals (completed, or accepted and past their end date).
Page 2 (unanswered.html): Awaiting your reply, Declined, and Went quiet (conversations that stalled).
"""
from __future__ import annotations

from datetime import datetime, timezone
from html import escape
from pathlib import Path

from .store import fmt_comp

UNANSWERED_STATUSES = {"New inquiry", "Awaiting my reply"}
ACCEPTED_STATUSES = {"Agreed", "Contract sent", "In progress", "Completed"}

BADGE = {
    "Verified": "good",
    "Likely legit": "good",
    "Unverified": "warn",
    "Suspicious": "bad",
    "Likely scam": "bad",
}


def classify(r: dict, today: str | None = None) -> str:
    """One of: 'active', 'past', 'unanswered', 'declined', 'quiet'."""
    status = r.get("status")
    today = today or datetime.now(timezone.utc).date().isoformat()
    if status == "Declined":
        return "declined"
    if status in ACCEPTED_STATUSES:
        end = (r.get("end_date") or "")[:10]
        ended = status == "Completed" or (len(end) == 10 and end < today)
        return "past" if ended else "active"
    replied = r.get("i_replied")
    if replied is None:  # records saved before i_replied existed
        replied = status not in UNANSWERED_STATUSES
    if not replied:
        return "unanswered"
    return "quiet" if status == "Went quiet" else "active"


def _e(v) -> str:
    return escape("" if v is None else str(v))


def _score_badge(r: dict) -> str:
    v = r.get("verification", {})
    score, label = v.get("score"), v.get("label") or ""
    cls = "na" if score == "NA" else BADGE.get(label, "warn")
    text = "NA" if score == "NA" else f"{score}"
    title = " ".join(v.get("reasons", []))
    short = "Sender unverified" if score == "NA" else label
    return f'<span class="badge {cls}" title="{_e(title)}">{_e(text)} · {_e(short)}</span>'


def _dates(r: dict) -> str:
    span = " to ".join(x for x in (r.get("start_date"), r.get("end_date")) if x)
    return span or (r.get("deadlines_text") or "")


def _card(r: dict) -> str:
    sub = " · ".join(x for x in (r.get("company_type"), r.get("industry"), r.get("location")) if x)
    rows = [
        ("Deal", r.get("partnership_type")),
        ("Status", r.get("status")),
        ("Deliverables", "<br>".join(_e(d) for d in r.get("deliverables") or []) or None),
        ("Dates", _dates(r)),
        ("Pay", fmt_comp(r)),
    ]
    body = "".join(
        f"<dt>{k}</dt><dd>{v if k == 'Deliverables' else _e(v)}</dd>" for k, v in rows if v
    )
    flags = r.get("red_flags") or []
    flag_html = (f'<p class="flags"><strong>Red flags:</strong> {_e("; ".join(flags))}</p>' if flags else "")
    summary = f'<p class="summary">{_e(r.get("summary"))}</p>' if r.get("summary") else ""
    nxt = f'<p class="next"><strong>Next:</strong> {_e(r.get("next_step"))}</p>' if r.get("next_step") else ""
    v = r.get("verification", {})
    last = (r.get("last_message_date") or "")[:10]
    search = " ".join(str(x) for x in (r.get("brand_name"), sub, r.get("status"), r.get("partnership_type")) if x).lower()
    risky = isinstance(v.get("score"), int) and v["score"] < 40 or bool(flags)
    return f"""
<article class="deal{' risky' if risky else ''}" data-search="{_e(search)}">
  <header><h3>{_e(r.get('brand_name') or 'Unknown brand')}</h3>{_score_badge(r)}</header>
  <p class="sub">{_e(sub)}</p>
  {summary}
  <dl>{body}</dl>
  {flag_html}{nxt}
  <footer><span>From {_e(v.get('sender'))}</span><span>Last email {_e(last)}</span>
  <a href="https://mail.google.com/mail/#all/{_e(r.get('thread_id'))}" target="_blank" rel="noopener">Open in Gmail</a></footer>
</article>"""


def _grid(recs: list[dict], empty: str) -> str:
    if not recs:
        return f'<p class="empty">{_e(empty)}</p>'
    return '<div class="deals">' + "".join(_card(r) for r in recs) + "</div>"


def _page(title: str, active: str, counts: dict, last_sync: str, content: str) -> str:
    nav = "".join(
        f'<a href="{href}"{" class=on" if key == active else ""}>{label} <span>{counts[key]}</span></a>'
        for key, href, label in (
            ("deals", "index.html", "Deals"),
            ("inbox", "unanswered.html", "Unanswered &amp; declined"),
        )
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Partnership Tracker</title>
<link rel="stylesheet" href="style.css">
<script src="bg.js" defer></script>
</head>
<body>
<canvas id="bg" aria-hidden="true"></canvas><div class="grain" aria-hidden="true"></div>
<header class="site">
  <div class="wrap">
    <a class="brand" href="index.html">Partnership Tracker</a>
    <nav class="tabs">{nav}</nav>
  </div>
</header>
<main class="wrap board">
  <div class="board-head">
    <div>
      <h1>{title}</h1>
      <p class="muted">Last synced {_e(last_sync)}. Hover a sender score to see why it was scored that way.</p>
    </div>
    <input id="q" type="search" placeholder="Filter by brand, industry, status..." aria-label="Filter deals">
  </div>
  {content}
</main>
<footer>
  <div class="wrap">
    <a href="privacy.html">Privacy Policy</a>
    <a href="terms.html">Terms of Service</a>
    <a href="https://github.com/coltenmorris/sponsor-tracker">GitHub</a>
    <p>Partnership Tracker scans one Gmail inbox daily for brand sponsorship and collaboration offers, checks that senders really belong to the brand, and keeps deal terms up to date. Sender score: 0 to 100 confidence that the sender's address belongs to the brand; NA when the brand's real domain is unknown.</p>
  </div>
</footer>
<script>
document.getElementById('q').addEventListener('input', function (e) {{
  var q = e.target.value.toLowerCase().trim();
  document.querySelectorAll('.deal').forEach(function (el) {{
    el.style.display = !q || el.dataset.search.indexOf(q) > -1 ? '' : 'none';
  }});
}});
</script>
</body>
</html>
"""


def _section(title: str, recs: list[dict], empty: str) -> str:
    return f'<h2>{title} <span class="count">{len(recs)}</span></h2>' + _grid(recs, empty)


def build_site(records: list[dict], last_run: str | None, out_dir: Path, today: str | None = None) -> dict:
    """Write index.html and unanswered.html; return the counts."""
    groups = {k: [] for k in ("active", "past", "unanswered", "declined", "quiet")}
    for r in sorted(records, key=lambda r: r.get("last_message_date") or "", reverse=True):
        groups[classify(r, today)].append(r)
    n = {k: len(v) for k, v in groups.items()}
    counts = {"deals": n["active"] + n["past"], "inbox": n["unanswered"] + n["declined"] + n["quiet"]}
    try:
        when = datetime.fromisoformat(last_run).astimezone(timezone.utc).strftime("%b %d, %Y at %H:%M UTC")
    except (TypeError, ValueError):
        when = "never"

    page1 = (_section("Active deals", groups["active"], "No active deals right now.")
             + _section("Past accepted deals", groups["past"], "No completed deals yet."))
    page2 = (_section("Awaiting your reply", groups["unanswered"], "You're all caught up.")
             + _section("Declined", groups["declined"], "No declined deals.")
             + _section("Went quiet", groups["quiet"], "No stalled conversations."))
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "index.html").write_text(_page("Deals", "deals", counts, when, page1))
    (out_dir / "unanswered.html").write_text(_page("Unanswered &amp; declined", "inbox", counts, when, page2))
    return {**n, **counts}
