"""Build the two-page deal board for GitHub Pages (docs/).

Page 1 (index.html):      summary numbers, an Accepted table and an In discussion table of
                          active + past accepted deals.
Page 2 (unanswered.html): one sortable table with filters for Awaiting reply,
                          Declined, and Went quiet.

Every row is a single line of fixed height; long text is cut with an ellipsis and
shown in full on hover. All email-derived text is HTML-escaped.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from html import escape
from pathlib import Path

UNANSWERED_STATUSES = {"New inquiry", "Awaiting my reply"}
ACCEPTED_STATUSES = {"Agreed", "Contract sent", "In progress", "Completed"}
# Labels the model sometimes invents, mapped onto the ones the site understands.
STATUS_ALIASES = {"Expired": "Went quiet", "Stalled": "Went quiet", "No response": "Went quiet",
                  "Rejected": "Declined", "Accepted": "Agreed", "Done": "Completed"}
TYPE_ALIASES = {"Gifted / product seeding": "Gifting / product seeding", "Gifting": "Gifting / product seeding"}
TYPE_SHORT = {
    "Paid sponsorship": "Paid", "Gifting / product seeding": "Gifting", "Affiliate / commission": "Affiliate",
    "UGC (content for brand)": "UGC", "Event / appearance": "Event", "Ambassador": "Ambassador",
    "Hybrid": "Hybrid", "Other": "Other",
}
STATUS_TONE = {
    "Agreed": "good", "Contract sent": "good", "In progress": "good", "Completed": "good",
    "Negotiating": "info", "Pending": "info", "Waiting on brand": "info", "Awaiting my reply": "warn", "New inquiry": "warn",
    "Declined": "mute", "Went quiet": "mute",
}
STATUS_LABEL = {"Awaiting my reply": "Needs reply", "New inquiry": "New", "Contract sent": "Contract sent"}
# Phone-width labels
STATUS_SHORT = {"In progress": "Active", "Awaiting my reply": "Reply", "Waiting on brand": "Waiting",
                "Negotiating": "Talks", "Contract sent": "Contract", "Completed": "Done", "New inquiry": "New",
                "Went quiet": "Quiet"}
SCORE_TONE = {"Verified": "good", "Likely legit": "good", "Unverified": "warn", "Suspicious": "bad", "Likely scam": "bad"}


def norm_status(r: dict) -> str:
    s = r.get("status") or "Unknown"
    s = STATUS_ALIASES.get(s, s)
    # Whoever sent the newest email decides who the latest deal is waiting on.
    latest = r.get("_deal_i", 0) == r.get("_deal_n", 1) - 1 and not r.get("fixed")
    if latest and s in UNANSWERED_STATUSES and r.get("last_from_me"):
        return "Waiting on brand"
    if latest and s == "Waiting on brand" and r.get("last_from_me") is False:
        return "Awaiting my reply"
    return s


def norm_type(r: dict) -> str:
    t = r.get("partnership_type") or ""
    return TYPE_ALIASES.get(t, t)


def is_accepted(r: dict) -> bool:
    """Creator really agreed to price and deliverables (strict check from the extractor).

    Records from before that check existed fall back to their status until re-read."""
    if "creator_accepted" in r:
        return r.get("creator_accepted") == "Accepted" and norm_status(r) != "Declined"
    return norm_status(r) in ACCEPTED_STATUSES


QUIET_AFTER_DAYS = 21


def unanswered_counteroffer(r: dict, today: str, days: int = QUIET_AFTER_DAYS) -> bool:
    """The brand went quiet: the deal is not accepted, your email (a reply or a counteroffer) is
    still the newest one, and the brand has not answered for `days` days."""
    if r.get("fixed"):
        return False
    if r.get("creator_accepted") in ("Accepted", "Declined") or not r.get("last_from_me"):
        return False
    if r.get("_deal_i", 0) != r.get("_deal_n", 1) - 1:  # only the thread's latest deal
        return False
    last = (r.get("last_message_date") or "")[:10]
    try:
        waited = datetime.strptime(today, "%Y-%m-%d").toordinal() - datetime.strptime(last, "%Y-%m-%d").toordinal()
    except ValueError:
        return False
    return waited >= days


def _days_since_last(r: dict, today: str) -> int | None:
    last = (r.get("last_message_date") or "")[:10]
    try:
        return datetime.strptime(today, "%Y-%m-%d").toordinal() - datetime.strptime(last, "%Y-%m-%d").toordinal()
    except ValueError:
        return None


def stale_needs_reply(r: dict, today: str, days: int = QUIET_AFTER_DAYS) -> bool:
    """The brand's email is the newest one and you have not answered it for `days` days."""
    if r.get("fixed") or r.get("last_from_me") is not False or r.get("_deal_i", 0) != r.get("_deal_n", 1) - 1:
        return False
    waited = _days_since_last(r, today)
    return waited is not None and waited >= days


def classify(r: dict, today: str | None = None, quiet_after_days: int = QUIET_AFTER_DAYS,
             reply_after_days: int = QUIET_AFTER_DAYS) -> str:
    """One of: 'accepted', 'past', 'discussion', 'unanswered', 'declined', 'quiet'."""
    status = norm_status(r)
    today = today or datetime.now(timezone.utc).date().isoformat()
    if status == "Declined" or r.get("creator_accepted") == "Declined":
        return "declined"
    if is_accepted(r):
        end = (r.get("end_date") or "")[:10]
        ended = status == "Completed" or (len(end) == 10 and end < today)
        return "past" if ended else "accepted"
    replied = r.get("i_replied")
    if replied is None:  # records saved before i_replied existed
        replied = status not in UNANSWERED_STATUSES
    if not replied:
        return "unanswered"
    if status == "Went quiet" or unanswered_counteroffer(r, today, quiet_after_days):
        return "quiet"
    if stale_needs_reply(r, today, reply_after_days):
        return "unanswered"
    return "discussion"


# ---------------------------------------------------------------- deals and brands
DEAL_ONLY = {
    "title", "partnership_type", "deliverables", "deliverable_items", "draft_due_date", "post_due_date",
    "start_date", "end_date", "deadlines_text", "compensation_amount", "compensation_currency",
    "compensation_type", "compensation_text", "status", "creator_accepted", "acceptance_evidence", "accepted_date",
}


def deal_rows(record: dict) -> list[dict]:
    """One row per deal. A thread can hold several deals with the same brand; each one
    inherits the brand/thread details and overrides the deal terms. Records saved before
    multi-deal tracking (no "deals" list) are a single deal."""
    deals = [d for d in (record.get("deals") or []) if isinstance(d, dict)]
    if not deals:
        return [{**record, "_deal_i": 0, "_deal_n": 1}]
    # Brand and thread details are shared; deal terms are not, so a deal never shows another
    # deal's pay, dates or status just because it left that field empty.
    base = {k: v for k, v in record.items() if k != "deals" and k not in DEAL_ONLY}
    rows = []
    for i, d in enumerate(deals):
        row = dict(base)
        for k, v in d.items():
            row[k] = v
        row["_deal_i"], row["_deal_n"] = i, len(deals)
        rows.append(row)
    return rows


FIXED_STATUS = {"completed": ("Completed", "Accepted"), "in progress": ("In progress", "Accepted"),
                "agreed": ("Agreed", "Accepted"), "pending": ("Pending", "Not yet"),
                "in discussion": ("Pending", "Not yet"), "declined": ("Declined", "Declined")}


def _name_matches(brand: str, name: str | None) -> bool:
    words = re.findall(r"[a-z0-9]+", (brand or "").lower())
    return bool(words) and bool(re.match(r"\W*" + r"\W*".join(map(re.escape, words)) + r"(?![a-z0-9])",
                                         (name or "").lower()))


def apply_fixed_deals(records: list[dict], fixed: dict | None) -> list[dict]:
    """Replace a brand's deals with the exact ones set in config.yaml (fixed_deals). Only the
    brand's main thread (most emails) is kept; its other threads are outreach and are dropped."""
    if not fixed:
        return records
    out = list(records)
    for brand, deals in fixed.items():
        mine = [r for r in out if _name_matches(brand, r.get("brand_name"))]
        if not mine or not deals:
            continue
        main = max(mine, key=lambda r: (r.get("message_count") or 0, r.get("last_message_date") or ""))
        new = dict(main)
        new_deals = []
        for d in deals:
            st, acc = FIXED_STATUS.get(str(d.get("status") or "").strip().lower(), ("Negotiating", "Not yet"))
            pay = d.get("pay")
            new_deals.append({
                "title": d.get("title"),
                "partnership_type": d.get("type") or "Paid sponsorship",
                "deliverables": list(d.get("deliverables") or []),
                "compensation_amount": float(pay) if pay is not None else None,
                "compensation_currency": d.get("currency") or "USD",
                "compensation_type": "Flat fee" if pay is not None else None,
                "compensation_text": d.get("pay_note"),
                "status": st, "creator_accepted": acc,
                "start_date": str(d["posted"]) if d.get("posted") else None,
                "deliverable_items": d.get("deliverable_items") or [],
                "fixed": True,
            })
        new["deals"] = new_deals
        out = [r for r in out if r not in mine] + [new]
    return out


def brand_key(r: dict) -> str:
    """Groups repeat deals from the same brand, even across separate email threads."""
    dom = (r.get("official_domain") or "").lower().strip()
    if dom:
        return "d:" + dom
    words = re.findall(r"[a-z0-9]+", (r.get("brand_name") or "").lower())
    words = [w for w in words if w not in {"inc", "llc", "ltd", "co", "the", "official", "team", "brand"}]
    return "n:" + ("".join(words) or (r.get("thread_id") or "?"))


def deal_label(r: dict) -> str:
    title = (r.get("title") or "").strip()
    if r.get("fixed") and title:
        return title
    start = (r.get("start_date") or r.get("accepted_date") or "")[:7]
    when = ""
    if len(start) == 7:
        try:
            d = datetime.strptime(start, "%Y-%m")
            when = f"{d:%b} {d.year}"
        except ValueError:
            pass
    parts = [title or f"Deal {r.get('_deal_i', 0) + 1}", when]
    return " · ".join(p for p in parts if p)


# ---------------------------------------------------------------- formatting
def _e(v) -> str:
    return escape("" if v is None else str(v))


def _money(amount, currency) -> str:
    cur = (currency or "USD").upper()
    if cur == "%":
        return f"{amount:g}% commission"
    sym = {"USD": "$", "EUR": "€", "GBP": "£", "CAD": "CA$", "AUD": "A$"}.get(cur)
    num = f"{amount:,.0f}" if float(amount).is_integer() else f"{amount:,.2f}"
    return f"{sym}{num}" if sym else f"{num} {cur}"


def pay_short(r: dict) -> tuple[str, float]:
    """(short label, numeric sort key) for the Pay column."""
    amt = r.get("compensation_amount")
    if amt is not None:
        try:
            amt = float(amt)
            pct = (r.get("compensation_currency") or "") == "%"
            return _money(amt, r.get("compensation_currency")), (0 if pct else amt)
        except (TypeError, ValueError):
            pass
    t = r.get("compensation_type") or ""
    label = {"Product only": "Product", "Commission": "Commission", "To be negotiated": "TBD",
             "Flat fee": "Fee TBD", "Per deliverable": "Fee TBD",
             "Flat fee + commission": "Fee + commission"}.get(t, "Not stated")
    return label, -1


def _date(v) -> str:
    v = (v or "")[:10]
    try:
        d = datetime.strptime(v, "%Y-%m-%d")
        return f"{d:%b} {d.day}, {d.year}"
    except ValueError:
        return v


def _dates_short(r: dict) -> tuple[str, str]:
    s, e = (r.get("start_date") or "")[:10], (r.get("end_date") or "")[:10]
    if s and e:
        return f"{_date(s)} to {_date(e)}", s
    if s or e:
        return _date(s or e), s or e
    return "", ""


def _iso(v) -> str:
    v = (v or "")[:10]
    try:
        datetime.strptime(v, "%Y-%m-%d")
        return v
    except ValueError:
        return ""


def deadlines(r: dict) -> list[tuple[str, str, str]]:
    """[(YYYY-MM-DD, "Draft" | "Post", deliverable)] for a deal, earliest first."""
    out = []
    for it in r.get("deliverable_items") or []:
        if not isinstance(it, dict):
            continue
        name = it.get("item") or "Deliverable"
        for kind, key in (("Draft", "draft_due"), ("Post", "post_due")):
            d = _iso(it.get(key))
            if d:
                out.append((d, kind, name))
    if not out:  # deal-level dates when the deliverables have none
        what = (r.get("deliverables") or ["Deliverables"])[0]
        for kind, key in (("Draft", "draft_due_date"), ("Post", "post_due_date")):
            d = _iso(r.get(key))
            if d:
                out.append((d, kind, what))
    return sorted(set(out))


def next_deadline(r: dict, today: str) -> tuple[str, str, str] | None:
    """Next deadline that is not long past. Recently missed ones (last 14 days) still count, so
    they can be flagged as overdue; completed or declined deals have none."""
    if norm_status(r) in ("Completed", "Declined"):
        return None
    try:
        cutoff = (datetime.strptime(today, "%Y-%m-%d").toordinal() - 14)
    except ValueError:
        cutoff = 0
    for d, kind, what in deadlines(r):
        if datetime.strptime(d, "%Y-%m-%d").toordinal() >= cutoff:
            return d, kind, what
    return None


def _deliverables_tip(r: dict) -> str:
    items = [it for it in (r.get("deliverable_items") or []) if isinstance(it, dict)]
    if not items:
        return "\n".join(r.get("deliverables") or [])
    lines = []
    for it in items:
        bits = []
        if _iso(it.get("draft_due")):
            bits.append("draft " + _date(it["draft_due"]))
        if _iso(it.get("post_due")):
            bits.append("post by " + _date(it["post_due"]))
        if it.get("keep_live"):
            bits.append("keep live " + str(it["keep_live"]))
        if it.get("notes"):
            bits.append(str(it["notes"]))
        lines.append(f"• {it.get('item') or 'Deliverable'}" + (": " + ", ".join(bits) if bits else ""))
    return "\n".join(lines)


def _due_span(d: str, kind: str, deal_id: str | None = None) -> str:
    short = _date(d).rsplit(",", 1)[0]
    inner = f'<span class="due-k">{_e(kind)}</span> {_e(short)}'
    if deal_id:  # clickable: opens the deal's details
        return (f'<button type="button" class="due" data-deal="{_e(deal_id)}" data-date="{_e(d)}" '
                f'data-kind="{_e(kind)}" aria-haspopup="dialog">{inner}</button>')
    return f'<span class="due" data-date="{_e(d)}" data-kind="{_e(kind)}">{inner}</span>'


def deal_id(r: dict) -> str:
    return f"{r.get('thread_id')}-{r.get('_deal_i', 0)}"


def next_by_kind(r: dict, today: str) -> list[tuple[str, str, str]]:
    """The next outstanding Draft and the next outstanding Post (each at most once), earliest first.
    Late ones (up to 14 days) still count; completed or declined deals have none."""
    if norm_status(r) in ("Completed", "Declined"):
        return []
    try:
        cutoff = datetime.strptime(today, "%Y-%m-%d").toordinal() - 14
    except ValueError:
        cutoff = 0
    seen, out = set(), []
    for d, kind, what in deadlines(r):
        if kind not in seen and datetime.strptime(d, "%Y-%m-%d").toordinal() >= cutoff:
            seen.add(kind)
            out.append((d, kind, what))
    return out


def deal_details(r: dict) -> dict:
    """Everything the pop-up shows for one deal (plain data; the browser inserts it as text)."""
    items = []
    for it in r.get("deliverable_items") or []:
        if isinstance(it, dict):
            items.append({k: it.get(k) for k in ("item", "platform", "draft_due", "post_due", "keep_live", "notes")})
    if not items:
        items = [{"item": x} for x in (r.get("deliverables") or []) if x]
    for it in items:
        for k in ("draft_due", "post_due"):
            if it.get(k):
                it[k] = _date(it[k]) if _iso(it[k]) else it[k]
    label, _ = pay_short(r)
    st = norm_status(r)
    return {
        "brand": r.get("brand_name") or "Unknown brand",
        "deal": r.get("title") or "",
        "status": STATUS_LABEL.get(st, st),
        "pay": r.get("compensation_text") or label,
        "type": norm_type(r),
        "items": items,
        "deadlines": r.get("deadlines_text") or "",
        "accepted": (f'{_date(r.get("accepted_date"))}: {r["acceptance_evidence"]}' if r.get("acceptance_evidence")
                     and r.get("accepted_date") else r.get("acceptance_evidence") or ""),
        "next": (f"Went quiet: the brand has not replied to "
                 f"{'your counteroffer' if r.get('creator_accepted') == 'Counter-offered' else 'your last email'} "
                 f"since {_date(r.get('last_message_date'))}."
                 if r.get("_section") == "quiet" and r.get("last_from_me")
                 else (f"Waiting on your reply since {_date(r.get('last_message_date'))}. "
                       + (r.get("next_step") or "")).strip()
                 if r.get("_section") == "unanswered" and r.get("i_replied") and r.get("last_from_me") is False
                 else r.get("next_step") or ""),
        "summary": r.get("summary") or "",
        "agency": r.get("agency_name") or "",
        "gmail": f"https://mail.google.com/mail/#all/{r.get('thread_id')}",
    }


def _gmail(r: dict) -> str:
    return f"https://mail.google.com/mail/#all/{_e(r.get('thread_id'))}"


def _td(text, sort=None, title=None, cls="", raw=False) -> str:
    sort_attr = f' data-sort="{_e(sort)}"' if sort is not None else ""
    title_attr = f' title="{_e(title)}"' if title else ""
    body = text if raw else _e(text)
    return f'<td class="{cls}"{sort_attr}{title_attr}>{body}</td>'


def _pill(text: str, tone: str, title: str | None = None) -> str:
    t = f' title="{_e(title)}"' if title else ""
    return f'<span class="pill {tone}"{t}>{_e(text)}</span>'


def _score_cell(r: dict) -> str:
    v = r.get("verification", {})
    s, label = v.get("score"), v.get("label") or ""
    tip = f"{label}. {' '.join(v.get('reasons', []))}".strip()
    if s == "NA" or s is None:
        return _td(_pill("NA", "mute", tip), sort=-1, raw=True, cls="c-score num")
    return _td(_pill(str(s), SCORE_TONE.get(label, "warn"), tip), sort=s, raw=True, cls="c-score num")


def _brand_cell(r: dict, child: bool = False) -> str:
    name = r.get("brand_name") or "Unknown brand"
    tip = " | ".join(x for x in (name, r.get("summary"), r.get("next_step") and f"Next: {r['next_step']}") if x)
    if child:  # a repeat deal under its brand's group header
        label = deal_label(r)
        return (f'<th scope="row" class="c-brand child" data-sort="{_e(name.lower())}" title="{_e(name + ": " + label)}">'
                f'<a href="{_gmail(r)}" target="_blank" rel="noopener">{_e(label)}</a></th>')
    tag = ""
    if r.get("_deal_n", 1) > 1:  # one of several deals in this thread; name it on hover only
        tip = f"{name}: {deal_label(r)} | " + tip
    return (f'<th scope="row" class="c-brand" data-sort="{_e(name.lower())}" title="{_e(tip)}">'
            f'<a href="{_gmail(r)}" target="_blank" rel="noopener">{_e(name)}</a>{tag}</th>')


def _cell(r: dict, c: str, child: bool = False, today: str | None = None) -> str:
    if c == "brand":
        return _brand_cell(r, child)
    if c == "type":
        t = norm_type(r)
        return _td(TYPE_SHORT.get(t, t), title=t, cls="c-type")
    if c == "status":
        st = norm_status(r)
        tip = st
        if r.get("_section") == "quiet" and r.get("last_from_me"):
            what = "your counteroffer" if r.get("creator_accepted") == "Counter-offered" else "your last email"
            tip = f"Went quiet: no reply to {what} since {_date(r.get('last_message_date'))}."
        elif r.get("acceptance_evidence"):
            tip = f'{st}. You agreed{" on " + _date(r.get("accepted_date")) if r.get("accepted_date") else ""}: "{r["acceptance_evidence"]}"'
        elif r.get("creator_accepted") == "Counter-offered":
            tip = f"{st}. You counter-offered; the brand has not accepted your terms yet."
        full = STATUS_LABEL.get(st, st)
        short = STATUS_SHORT.get(st, full)
        label = f'<span class="full">{_e(full)}</span><span class="short">{_e(short)}</span>'
        pill = f'<span class="pill {STATUS_TONE.get(st, "info")}" title="{_e(tip)}">{label}</span>'
        return _td(pill, sort=st, raw=True, cls="c-status")
    if c == "pay":
        label, key = pay_short(r)
        short = {"Commission": "% only", "Fee + commission": "Fee + %", "Not stated": "n/a", "Fee TBD": "TBD"}.get(label)
        body = (f'<span class="full">{_e(label)}</span><span class="short">{_e(short)}</span>' if short else _e(label))
        if label.endswith("% commission"):
            body = f'<span class="full">{_e(label)}</span><span class="short">{_e(label.split()[0])}</span>'
        return _td(body, sort=key, title=r.get("compensation_text") or label, raw=True, cls="c-pay num")
    if c == "deliverables":
        d = r.get("deliverables") or [it.get("item") for it in (r.get("deliverable_items") or []) if isinstance(it, dict)]
        d = [x for x in d if x]
        joined = " + ".join(d)
        if len(joined) <= 48:  # short lists read better spelled out: "UGC video + Instagram Reel"
            text = joined
        else:
            text = (d[0] + (f" +{len(d) - 1}" if len(d) > 1 else "")) if d else ""
        return _td(text, sort=len(d), title=_deliverables_tip(r), cls="c-deliv")
    if c == "due":
        nb = next_by_kind(r, today or datetime.now(timezone.utc).date().isoformat())
        did = deal_id(r)
        if not nb:
            btn = (f'<button type="button" class="due details" data-deal="{_e(did)}" aria-haspopup="dialog">'
                   'Details</button>')
            return _td(btn, sort="9999", raw=True, cls="c-due")
        body = "".join(_due_span(d, kind, did) for d, kind, _ in nb)
        return _td(body, sort=nb[0][0], raw=True, title="Tap a date for the full deliverables", cls="c-due")
    if c == "dates":
        full, key = _dates_short(r)
        start = _date(key) if key else ""
        tip = " | ".join(x for x in (full, r.get("deadlines_text")) if x)
        return _td(start, sort=key, title=tip, cls="c-dates")
    if c == "score":
        return _score_cell(r)
    if c == "last":
        d = (r.get("last_message_date") or "")[:10]
        full = _date(d)
        short = full.rsplit(",", 1)[0]
        body = f'<span class="full">{_e(full)}</span><span class="short">{_e(short)}</span>'
        return _td(body, sort=d, raw=True, cls="c-last num")
    raise KeyError(c)


HEAD = {
    "brand": "Brand", "type": "Type", "status": "Status", "pay": "Pay",
    "deliverables": "Deliverables", "dates": "Starts",
    "due": '<span class="full">Next due</span><span class="short">Due</span>',
    "score": '<span class="full">Sender</span><span class="short">Score</span>',
    "last": '<span class="full">Last email</span><span class="short">Date</span>',
}
NUMERIC = {"pay", "score"}
CLS = {"brand": "c-brand", "type": "c-type", "status": "c-status", "pay": "c-pay num",
       "deliverables": "c-deliv", "dates": "c-dates", "due": "c-due", "score": "c-score num", "last": "c-last num"}


def _group_head(rows: list[dict], cols: list[str], today: str | None = None) -> str:
    """Collapsed row for a brand with more than one deal. It has the same columns as every other
    row (totals and shared values); clicking it shows the deals underneath."""
    r0 = rows[0]
    today = today or datetime.now(timezone.utc).date().isoformat()
    name = r0.get("brand_name") or "Unknown brand"
    cells = []
    for c in cols:
        if c == "brand":
            cells.append(f'<th scope="rowgroup" class="c-brand" data-sort="{_e(name.lower())}" title="{_e(name)}: '
                         f'{len(rows)} deals">'
                         f'<span class="chev" aria-hidden="true">▸</span>{_e(name)}</th>')
        elif c == "type":
            types = {TYPE_SHORT.get(norm_type(x), norm_type(x)) for x in rows}
            cells.append(_td(types.pop() if len(types) == 1 else "Mixed", cls="c-type"))
        elif c == "status":
            sts = [norm_status(x) for x in rows]
            if len(set(sts)) == 1:
                cells.append(_cell(rows[0], "status"))
            else:
                counts: dict[str, int] = {}
                for st in sts:
                    counts[st] = counts.get(st, 0) + 1
                tip = ", ".join(f"{n} {STATUS_LABEL.get(st, st).lower()}" for st, n in counts.items())
                cells.append(_td(_pill("Mixed", "info", tip), sort="Mixed", raw=True, cls="c-status"))
        elif c == "pay":
            totals: dict[str, float] = {}
            for x in rows:
                amt, cur = x.get("compensation_amount"), (x.get("compensation_currency") or "USD").upper()
                try:
                    if amt is not None and cur != "%":
                        totals[cur] = totals.get(cur, 0) + float(amt)
                except (TypeError, ValueError):
                    pass
            label = ", ".join(_money(t, k) for k, t in sorted(totals.items())) or "Not stated"
            cells.append(_td(label, sort=sum(totals.values()) if totals else -1, cls="c-pay num",
                             title=f"Total for {len(rows)} deals"))
        elif c == "deliverables":
            cells.append(_td(f"{len(rows)} deals", sort=len(rows), cls="c-deliv",
                             title="\n".join(f"{deal_label(x)}: {', '.join(x.get('deliverables') or [])}" for x in rows)))
        elif c == "due":
            nexts = [(nb[0], x) for x in rows for nb in [next_by_kind(x, today)] if nb]
            if nexts:
                (d, kind, _), x = min(nexts, key=lambda t: t[0][0])
                cells.append(_td(_due_span(d, kind, deal_id(x)), sort=d, raw=True, cls="c-due"))
            else:
                cells.append(_cell(rows[0], "due", today=today))
        elif c == "last":
            cells.append(_cell(max(rows, key=lambda x: x.get("last_message_date") or ""), "last"))
        else:
            cells.append(_td(""))
    return (f'<tr class="group-head" tabindex="0" aria-expanded="false" '
            f'title="Click to show the {len(rows)} deals with {_e(name)}">' + "".join(cells) + "</tr>")


def _table(rows: list[dict], cols: list[str], table_id: str, empty: str, row_attr=None,
           today: str | None = None) -> str:
    """Rows are grouped by brand: one <tbody> per brand, so sorting keeps a brand's deals together."""
    head = "".join(
        f'<th scope="col" class="{CLS[c]}" data-type="{"num" if c in NUMERIC else "text"}"'
        f'{" aria-sort=descending" if c == "last" else ""}><button type="button">{HEAD[c]}</button></th>'
        for c in cols
    )
    groups: dict[str, list[dict]] = {}
    for r in rows:  # rows arrive newest first, so groups (and deals inside them) stay newest first
        groups.setdefault(brand_key(r), []).append(r)
    bodies = []
    for g in groups.values():
        multi = len(g) > 1
        trs = [_group_head(g, cols, today)] if multi else []
        for r in g:
            trs.append(f"<tr{row_attr(r) if row_attr else ''}{' class=child' if multi else ''}>"
                       + "".join(_cell(r, c, child=multi, today=today) for c in cols) + "</tr>")
        bodies.append(f'<tbody class="grp{" multi collapsed" if multi else ""}">' + "".join(trs) + "</tbody>")
    empty_body = (f'<tbody class="empty-body"><tr class="empty-row"{" hidden" if rows else ""}>'
                  f'<td colspan="{len(cols)}">{_e(empty)}</td></tr></tbody>')
    return (f'<div class="table-wrap"><table class="deals sortable filterable" id="{table_id}">'
            f"<thead><tr>{head}</tr></thead>{''.join(bodies)}{empty_body}</table></div>")


SCRIPT = """
<script>
(function () {
  // Sorting: click a column header. Each brand is its own <tbody>, so a brand's repeat deals
  // move together; groups are ordered by their first deal row.
  function key(row, i, num) {
    var c = row.cells[i];
    var v = c.dataset.sort !== undefined ? c.dataset.sort : c.textContent.trim().toLowerCase();
    if (num) { v = parseFloat(v); if (isNaN(v)) v = -Infinity; }
    return v;
  }
  function firstDeal(body) { return body.querySelector('tr:not(.group-head)') || body.rows[0]; }
  document.querySelectorAll('table.sortable').forEach(function (table) {
    var heads = table.querySelectorAll('thead th');
    heads.forEach(function (th, i) {
      th.querySelector('button').addEventListener('click', function () {
        var dir = th.getAttribute('aria-sort') === 'descending' ? 'ascending' : 'descending';
        heads.forEach(function (h) { h.removeAttribute('aria-sort'); });
        th.setAttribute('aria-sort', dir);
        var num = th.dataset.type === 'num';
        var cmp = function (a, b) {
          var x = key(a, i, num), y = key(b, i, num), c = x < y ? -1 : x > y ? 1 : 0;
          return dir === 'ascending' ? c : -c;
        };
        var groups = Array.prototype.filter.call(table.tBodies, function (b) { return !b.classList.contains('empty-body'); });
        if (groups.length > 1 || (groups[0] && !groups[0].classList.contains('grp'))) {
          // sort deals inside each brand group, then the groups themselves
          groups.forEach(function (b) {
            var head = b.querySelector('.group-head');
            var rows = Array.prototype.filter.call(b.rows, function (r) { return !r.classList.contains('group-head'); });
            rows.sort(cmp).forEach(function (r) { b.appendChild(r); });
            if (head) b.insertBefore(head, b.firstChild);
          });
          var empty = table.querySelector('.empty-body');
          groups.sort(function (a, b) { return cmp(firstDeal(a), firstDeal(b)); })
                .forEach(function (b) { table.insertBefore(b, empty); });
        } else if (groups[0]) { // simple table with a single body
          var b = groups[0];
          Array.prototype.slice.call(b.rows).sort(cmp).forEach(function (r) { b.appendChild(r); });
        }
      });
    });
  });
  // Deadlines: label and colour by days from today (in the viewer's time zone)
  var now = new Date(); now.setHours(0, 0, 0, 0);
  function days(iso) {
    if (!iso) return NaN;
    var p = String(iso).split('-'); return Math.round((new Date(+p[0], p[1] - 1, +p[2]) - now) / 864e5);
  }
  document.querySelectorAll('.due[data-date]').forEach(function (el) {
    var n = days(el.dataset.date), k = el.dataset.kind, when;
    if (n < 0) { el.classList.add('over'); when = (-n) + 'd late'; }
    else if (n === 0) { el.classList.add('soon'); when = 'today'; }
    else if (n === 1) { el.classList.add('soon'); when = 'tomorrow'; }
    else if (n <= 7) { el.classList.add('soon'); when = 'in ' + n + ' days'; }
    else { el.classList.add('later'); return; }
    el.innerHTML = '<span class="due-k">' + k + '</span> ' + when;
  });
  var LATE = 14;  // late items stay listed for two weeks; upcoming ones always show
  function due(iso) { var n = days(iso); return !isNaN(n) && n >= -LATE; }
  var naBrands = 0;
  document.querySelectorAll('#needs tbody.na-brand').forEach(function (b) {
    var n = 0;
    b.querySelectorAll('tr.na-item').forEach(function (tr) { var ok = due(tr.dataset.date); tr.hidden = !ok; if (ok) n++; });
    b.hidden = n === 0;
    if (n) { naBrands++; b.querySelector('.na-n').textContent = n + (n === 1 ? ' item' : ' items'); }
  });
  var naEmpty = document.querySelector('#needs .na-empty-body'); if (naEmpty) naEmpty.hidden = naBrands > 0;
  var naCount = document.getElementById('na-count'); if (naCount) naCount.textContent = naBrands;

  // Week calendar (Sunday to Saturday), like Google Calendar's week view
  (function () {
    var root = document.querySelector('.cal'); if (!root) return;
    var events = [];
    try { events = JSON.parse(document.getElementById('cal-json').textContent || '[]'); } catch (e) {}
    var byDay = {};
    events.forEach(function (ev) { (byDay[ev.date] = byDay[ev.date] || []).push(ev); });
    var MONTHS = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
    var DAYS = ['Sun','Mon','Tue','Wed','Thu','Fri','Sat'];
    function iso(d) { return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0'); }
    function addDays(d, n) { var x = new Date(d); x.setDate(x.getDate() + n); return x; }
    var today = new Date(); today.setHours(0, 0, 0, 0);
    var thisWeek = addDays(today, -today.getDay());
    var start = thisWeek;
    var grid = root.querySelector('.cal-grid'), title = root.querySelector('.cal-title');
    function mk(tag, cls, text) { var x = document.createElement(tag); if (cls) x.className = cls; if (text != null) x.textContent = text; return x; }
    function draw() {
      var end = addDays(start, 6);
      title.textContent = start.getMonth() === end.getMonth()
        ? MONTHS[start.getMonth()] + ' ' + start.getDate() + ' to ' + end.getDate() + ', ' + end.getFullYear()
        : MONTHS[start.getMonth()] + ' ' + start.getDate() + (start.getFullYear() !== end.getFullYear() ? ', ' + start.getFullYear() : '')
          + ' to ' + MONTHS[end.getMonth()] + ' ' + end.getDate() + ', ' + end.getFullYear();
      grid.textContent = '';
      for (var i = 0; i < 7; i++) {
        var day = addDays(start, i), key = iso(day), evs = byDay[key] || [];
        var col = mk('div', 'cal-day' + (key === iso(today) ? ' is-today' : '') + (day < today ? ' is-past' : '')
                            + (i === 0 || i === 6 ? ' is-weekend' : ''));
        col.setAttribute('role', 'gridcell');
        var head = mk('div', 'cal-head');
        head.appendChild(mk('span', 'cal-dow', DAYS[i]));
        head.appendChild(mk('span', 'cal-num', String(day.getDate())));
        head.appendChild(mk('span', 'cal-mon', MONTHS[day.getMonth()]));
        col.appendChild(head);
        var list = mk('div', 'cal-events');
        evs.forEach(function (ev) {
          var b = mk('button', 'cal-ev ' + ev.kind.toLowerCase());
          b.type = 'button'; b.dataset.deal = ev.deal; b.setAttribute('aria-haspopup', 'dialog');
          b.title = ev.kind + ': ' + ev.brand + ', ' + ev.what;
          var top = mk('span', 'ev-top'); top.appendChild(mk('span', 'ev-kind', ev.kind)); top.appendChild(mk('span', 'ev-brand', ev.brand));
          b.appendChild(top); b.appendChild(mk('span', 'ev-what', ev.what));
          list.appendChild(b);
        });
        if (!evs.length) list.appendChild(mk('span', 'cal-none', 'Nothing due'));
        col.appendChild(list);
        grid.appendChild(col);
      }
      root.querySelector('.cal-today').disabled = start.getTime() === thisWeek.getTime();
    }
    root.querySelector('.cal-prev').addEventListener('click', function () { start = addDays(start, -7); draw(); });
    root.querySelector('.cal-next').addEventListener('click', function () { start = addDays(start, 7); draw(); });
    root.querySelector('.cal-today').addEventListener('click', function () { start = thisWeek; draw(); });
    draw();
  })();

  // Deal details pop-up (all text is inserted with textContent)
  var data = {};
  try { data = JSON.parse(document.getElementById('deal-json').textContent || '{}'); } catch (e) {}
  var pop = document.getElementById('pop');
  function el(tag, cls, text) { var x = document.createElement(tag); if (cls) x.className = cls; if (text != null) x.textContent = text; return x; }
  function row(dl, k, v) { if (!v) return; dl.appendChild(el('dt', null, k)); dl.appendChild(el('dd', null, v)); }
  function openDeal(id) {
    var d = data[id]; if (!d || !pop) return;
    pop.querySelector('#pop-title').textContent = d.brand;
    pop.querySelector('.pop-sub').textContent = [d.deal, d.status, d.type].filter(Boolean).join(' · ');
    var body = pop.querySelector('.pop-body'); body.textContent = '';
    if (d.items && d.items.length) {
      body.appendChild(el('h4', null, 'Requested deliverables'));
      var ul = el('ul', 'pop-items');
      d.items.forEach(function (it) {
        var li = el('li'); li.appendChild(el('div', 'pi-name', it.item || 'Deliverable'));
        var meta = el('div', 'pi-meta');
        if (it.draft_due) meta.appendChild(el('span', 'kind draft', 'Draft ' + it.draft_due));
        if (it.post_due) meta.appendChild(el('span', 'kind post', 'Post ' + it.post_due));
        if (it.platform) meta.appendChild(el('span', 'pi-tag', it.platform));
        if (it.keep_live) meta.appendChild(el('span', 'pi-tag', 'Keep live ' + it.keep_live));
        if (meta.childNodes.length) li.appendChild(meta);
        if (it.notes) li.appendChild(el('div', 'pi-notes', it.notes));
        ul.appendChild(li);
      });
      body.appendChild(ul);
    }
    var dl = el('dl', 'pop-dl');
    row(dl, 'Pay', d.pay); row(dl, 'Deadlines', d.deadlines); row(dl, 'You agreed', d.accepted);
    row(dl, 'Next step', d.next); row(dl, 'Agency', d.agency); row(dl, 'Summary', d.summary);
    body.appendChild(dl);
    var a = el('a', 'pop-link', 'Open the email thread'); a.href = d.gmail; a.target = '_blank'; a.rel = 'noopener';
    body.appendChild(a);
    if (pop.showModal) pop.showModal(); else pop.setAttribute('open', '');
  }
  document.addEventListener('click', function (e) {
    var b = e.target.closest && e.target.closest('[data-deal]');
    if (b) { e.preventDefault(); openDeal(b.dataset.deal); }
  });
  if (pop) {
    pop.querySelector('.pop-x').addEventListener('click', function () { pop.close ? pop.close() : pop.removeAttribute('open'); });
    pop.addEventListener('click', function (e) { if (e.target === pop) pop.close(); });  // click outside
  }

  // Brands with several deals: click the header row to show or hide the deals
  function toggleGroup(head) {
    var body = head.parentElement, open = body.classList.toggle('collapsed') === false;
    head.setAttribute('aria-expanded', String(open));
  }
  document.querySelectorAll('tr.group-head').forEach(function (head) {
    head.addEventListener('click', function (e) { if (!e.target.closest('a, button')) toggleGroup(head); });
    head.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleGroup(head); }
    });
  });

  // Search box + section filter chips
  var q = document.getElementById('q'), chips = document.querySelectorAll('.chip[data-section]');
  var actionOnly = false, actionChip = document.querySelector('.action-chip');
  var on = document.querySelector('.chip.on');
  var section = on ? on.dataset.section : null;
  function apply() {
    var term = (q.value || '').toLowerCase().trim();
    document.querySelectorAll('table.filterable').forEach(function (t) {
      var shown = 0;
      Array.prototype.forEach.call(t.tBodies, function (b) {
        if (b.classList.contains('empty-body')) return;
        var head = b.querySelector('.group-head');
        var brand = head ? head.textContent.toLowerCase() : '';
        var inGroup = 0;
        Array.prototype.forEach.call(b.rows, function (r) {
          if (r.classList.contains('group-head')) return;
          var text = brand + ' ' + r.textContent.toLowerCase();
          var ok = (!section || r.dataset.section === section) && (!term || text.indexOf(term) > -1)
          && (!actionOnly || due(r.dataset.next));
          r.hidden = !ok; if (ok) { inGroup++; shown++; }
        });
        if (head) head.hidden = inGroup === 0;
        b.hidden = inGroup === 0;
        b.classList.toggle('filter-open', !!(term || actionOnly));  // show matches inside collapsed groups
      });
      var empty = t.querySelector('.empty-row'); if (empty) empty.hidden = shown > 0;
    });
  }
  q.addEventListener('input', apply);
  if (actionChip) actionChip.addEventListener('click', function () {
    actionOnly = !actionOnly;
    actionChip.classList.toggle('on', actionOnly); actionChip.setAttribute('aria-pressed', String(actionOnly));
    apply();
  });
  chips.forEach(function (c) {
    c.addEventListener('click', function () {
      chips.forEach(function (x) { x.classList.remove('on'); x.setAttribute('aria-pressed', 'false'); });
      c.classList.add('on'); c.setAttribute('aria-pressed', 'true'); section = c.dataset.section; apply();
    });
  });
  apply();
})();
</script>"""


def _asset_version(out_dir: Path, name: str) -> str:
    """Short content hash so browsers fetch the new file whenever it changes."""
    try:
        return hashlib.sha1((out_dir / name).read_bytes()).hexdigest()[:8]
    except OSError:
        return "0"


def _safe_json(obj) -> str:
    """JSON for a <script type="application/json"> block. Email text goes inside it, so encode
    <, > and & (JSON.parse restores them) and nothing can break out of the block."""
    return (json.dumps(obj, ensure_ascii=False)
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


def _blossom_layer() -> str:
    """Soft-focus cherry blossom branches swaying at the left and right edges, plus a few
    petals drifting down the side margins, all behind the content. Drawn once as SVG
    symbols and reused, so there are no image files."""
    # one petal pointing up from the centre, with the notch at its tip
    petal = ("M0,0 C-24,-16 -38,-50 -30,-80 C-25,-96 -13,-100 -5,-92 L0,-84 L5,-92 "
             "C13,-100 25,-96 30,-80 C38,-50 24,-16 0,0 Z")
    petals = "".join(f'<path d="{petal}" transform="rotate({a})" fill="url(#cb-petal)"/>' for a in (0, 72, 144, 216, 288))
    stamens = "".join(
        f'<g transform="rotate({a})"><line x1="0" y1="0" x2="0" y2="-{l}" stroke="#d9587e" stroke-width="1.6"/>'
        f'<circle cx="0" cy="-{l}" r="3.2" fill="#f6d57a"/></g>'
        for a, l in ((10, 30), (45, 26), (80, 32), (118, 27), (150, 31), (190, 28), (226, 33), (262, 26), (300, 30), (334, 27))
    )
    branch = (
        '<path d="M10,590 C60,500 70,430 120,360 C160,300 170,240 230,170 C260,135 300,110 330,60" '
        'stroke="#2a1a1f" stroke-width="9" stroke-linecap="round" fill="none"/>'
        '<path d="M120,360 C170,350 210,330 250,300" stroke="#2a1a1f" stroke-width="5" stroke-linecap="round" fill="none"/>'
        '<path d="M230,170 C200,140 190,110 195,80" stroke="#2a1a1f" stroke-width="4" stroke-linecap="round" fill="none"/>'
        '<path d="M70,470 C40,440 30,410 35,380" stroke="#2a1a1f" stroke-width="4" stroke-linecap="round" fill="none"/>'
    )
    blooms_on_branch = "".join(
        f'<use href="#blossom" x="{x - s / 2}" y="{y - s / 2}" width="{s}" height="{s}" transform="rotate({r} {x} {y})"/>'
        for x, y, s, r in ((330, 60, 110, 10), (300, 100, 86, -20), (250, 300, 104, 30), (226, 330, 70, -12),
                           (195, 80, 80, 40), (120, 360, 92, 0), (150, 250, 66, 25), (35, 380, 84, -30),
                           (70, 470, 60, 15), (262, 150, 60, -35))
    ) + "".join(
        f'<ellipse cx="{x}" cy="{y}" rx="9" ry="13" transform="rotate({r} {x} {y})" fill="#f7a8bf"/>'
        for x, y, r in ((340, 40, 20), (265, 290, -30), (180, 210, 15), (90, 430, 40), (210, 120, -20))
    )
    symbol = (
        '<svg width="0" height="0" style="position:absolute" aria-hidden="true" focusable="false"><defs>'
        '<radialGradient id="cb-petal" cx="0" cy="0" r="100" gradientUnits="userSpaceOnUse">'
        '<stop offset="0" stop-color="#e0507a"/><stop offset=".25" stop-color="#f48fb0"/>'
        '<stop offset=".6" stop-color="#fbc9d8"/><stop offset="1" stop-color="#fff3f6"/></radialGradient>'
        f'<symbol id="blossom" viewBox="-110 -110 220 220">{petals}<circle r="9" fill="#c93a66"/>{stamens}</symbol>'
        f'<symbol id="petal" viewBox="-40 -100 80 100"><path d="{petal}" fill="url(#cb-petal)"/></symbol>'
        f'<symbol id="branch" viewBox="0 0 400 600">{branch}{blooms_on_branch}</symbol>'
        # mirrored copies, drawn inside the symbol so the page never flips (and misplaces) them
        f'<symbol id="branch-r" viewBox="0 0 400 600"><g transform="translate(400,0) scale(-1,1)">{branch}{blooms_on_branch}</g></symbol>'
        f'<symbol id="branch-d" viewBox="0 0 400 600"><g transform="translate(0,600) scale(1,-1)">{branch}{blooms_on_branch}</g></symbol>'
        '</defs></svg>'
    )
    branches = "".join(
        f'<svg class="cb {cls}" viewBox="0 0 400 600" aria-hidden="true" focusable="false"><use href="#{sym}"/></svg>'
        for cls, sym in (("cb1", "branch"), ("cb2", "branch-d"), ("cb3", "branch-r"), ("cb4", "branch-r"))
    )
    falling = "".join(
        f'<svg class="pt pt{i}" viewBox="-40 -100 80 100" aria-hidden="true" focusable="false"><use href="#petal"/></svg>'
        for i in range(1, 9)
    )
    return symbol + f'<div class="blooms" aria-hidden="true">{branches}{falling}</div>'


def _page(title: str, active: str, counts: dict, last_sync: str, content: str,
          css_v: str = "0", js_v: str = "0", details: dict | None = None,
          words: tuple[str, str] = ("The", "Deals"), aside: str = "") -> str:
    payload = _safe_json(details or {})
    nav = "".join(
        f'<a href="{href}"{" class=on" if key == active else ""}>{label} <span>{counts[key]}</span></a>'
        for key, href, label in (("deals", "index.html", "Deals"), ("inbox", "unanswered.html", "Unanswered"))
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Partnership Tracker</title>
<link rel="preload" href="fonts/saira-condensed-latin-200-normal.woff2" as="font" type="font/woff2" crossorigin>
<link rel="stylesheet" href="style.css?v={css_v}">
<script src="bg.js?v={js_v}" defer></script>
</head>
<body>
<canvas id="bg" aria-hidden="true"></canvas>{_blossom_layer()}<div class="grain" aria-hidden="true"></div>
<header class="site">
  <div class="wrap">
    <a class="brand" href="index.html">Partnership Tracker</a>
    <nav class="tabs">{nav}</nav>
  </div>
</header>
<main class="wrap board">
  <section class="hero">
    <h1 class="display"><span class="w1">{words[0]}</span><span class="w2">{words[1]}</span></h1>
    <p class="lede">Every brand deal in one inbox, read twice a day.<br>Synced {_e(last_sync)}.</p>
    <div class="hero-aside">{aside}</div>
    <label class="search"><span>Search</span><input id="q" type="search" placeholder="Brand, deliverable, status" aria-label="Search deals"></label>
  </section>
  {content}
</main>
<footer>
  <div class="wrap">
    <a href="privacy.html">Privacy</a><a href="terms.html">Terms</a><a href="https://github.com/coltenmorris/sponsor-tracker">GitHub</a>
    <p>Tap a column name to sort. Hover a cell for full details.</p>
  </div>
</footer>
<dialog id="pop" aria-labelledby="pop-title">
  <div class="pop-head"><div><h3 id="pop-title"></h3><p class="pop-sub"></p></div>
  <button type="button" class="pop-x" aria-label="Close">×</button></div>
  <div class="pop-body"></div>
</dialog>
<script type="application/json" id="deal-json">{payload}</script>
{SCRIPT}
</body>
</html>
"""


def _needs_action(accepted: list[dict], today: str) -> str:
    """Brands with deliverables due: each deliverable with Draft or Post and its date.
    Built from accepted, unfinished deals: every upcoming deadline, plus late ones (up to 14
    days). The browser applies the dates, so it stays right between syncs."""
    brands: dict[str, list] = {}
    for r in accepted:
        if norm_status(r) in ("Completed", "Declined"):
            continue
        for d, kind, what in deadlines(r):
            brands.setdefault(brand_key(r), []).append((d, kind, what, r))
    bodies = []
    for items in sorted(brands.values(), key=lambda v: min(x[0] for x in v)):
        items.sort(key=lambda x: (x[0], x[1] != "Draft"))
        r0 = items[0][3]
        name = r0.get("brand_name") or "Unknown brand"
        rows = "".join(
            f'<tr class="na-item" data-date="{_e(d)}">'
            f'<td class="c-kind"><span class="kind {kind.lower()}">{_e(kind)}</span></td>'
            f'<td class="c-what" title="{_e(what)}">{_e(what)}</td>'
            f'<td class="c-when num">{_due_span(d, kind, deal_id(rec))}</td></tr>'
            for d, kind, what, rec in items
        )
        bodies.append(
            f'<tbody class="na-brand"><tr class="na-head"><th scope="rowgroup" colspan="3">'
            f'<a href="{_gmail(r0)}" target="_blank" rel="noopener">{_e(name)}</a>'
            f'<span class="na-n"></span></th></tr>{rows}</tbody>')
    empty = ('<tbody class="na-empty-body"><tr class="na-empty"><td colspan="3">'
             'Nothing due right now.</td></tr></tbody>')
    return (f'<section class="needs-action"><h2>Needs action <span class="count" id="na-count">0</span></h2>'
            '<p class="hint">Every upcoming draft and post for accepted deals, plus anything late. Tap a date for details.</p>'
            '<div class="table-wrap"><table class="deals compact" id="needs">'
            '<colgroup><col class="w-kind"><col class="w-what"><col class="w-when"></colgroup>'
            f'{"".join(bodies)}{empty}</table></div></section>')


def _calendar(accepted: list[dict]) -> str:
    """Week calendar of the Needs action deliverables (accepted, unfinished deals). The browser
    draws it, starting at the current week, with buttons to move a week back or forward."""
    events = []
    for r in accepted:
        if norm_status(r) in ("Completed", "Declined"):
            continue
        for d, kind, what in deadlines(r):
            events.append({"date": d, "kind": kind, "what": what,
                           "brand": r.get("brand_name") or "Unknown brand", "deal": deal_id(r)})
    events.sort(key=lambda e: (e["date"], e["kind"] != "Draft", e["brand"].lower()))
    return ('<section class="cal" aria-label="Week calendar">'
            '<div class="cal-bar">'
            '<button type="button" class="cal-today">Today</button>'
            '<button type="button" class="cal-nav cal-prev" aria-label="Previous week">‹</button>'
            '<button type="button" class="cal-nav cal-next" aria-label="Next week">›</button>'
            '<h3 class="cal-title" aria-live="polite"></h3>'
            '<span class="cal-legend"><i class="lg draft"></i>Draft <i class="lg post"></i>Post</span>'
            '</div>'
            '<div class="cal-grid" role="grid"></div>'
            f'<script type="application/json" id="cal-json">{_safe_json(events)}</script>'
            '</section>')


def _stat(label: str, value: str, href: str | None = None) -> str:
    inner = f'<span class="stat-v">{_e(value)}</span> <span class="stat-l">{_e(label)}</span>'
    return f'<a class="stat" href="{href}">{inner}</a>' if href else f'<span class="stat">{inner}</span>'


MAIN_COLS = ["brand", "type", "status", "pay", "deliverables", "due", "last"]
DISCUSS_COLS = ["brand", "type", "status", "pay", "deliverables", "due", "last"]
INBOX_COLS = ["brand", "type", "pay", "deliverables", "last"]


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def moved_to_unanswered(r: dict, brands: list[str] | None) -> bool:
    """True if the brand name starts with a listed name as whole words, ignoring case and
    punctuation: "Olivia Rodrigo" matches "Olivia Rodrigo (TikTok campaign)", "Ditto" does
    not match "Dittofy"."""
    name = (r.get("brand_name") or "").lower()
    for b in brands or []:
        words = re.findall(r"[a-z0-9]+", (b or "").lower())
        if words and re.match(r"\W*" + r"\W*".join(map(re.escape, words)) + r"(?![a-z0-9])", name):
            return True
    return False


def build_site(records: list[dict], last_run: str | None, out_dir: Path, today: str | None = None,
               move_to_unanswered: list[str] | None = None, quiet_after_days: int = QUIET_AFTER_DAYS,
               reply_after_days: int = QUIET_AFTER_DAYS, fixed_deals: dict | None = None) -> dict:
    """Write index.html and unanswered.html; return the counts."""
    groups = {k: [] for k in ("accepted", "past", "discussion", "unanswered", "declined", "quiet")}
    records = apply_fixed_deals(records, fixed_deals)
    rows = [d for r in records for d in deal_rows(r)]
    # newest email first; within one thread, deals in order (Deal 1, Deal 2, ...)
    rows.sort(key=lambda r: r.get("_deal_i", 0))
    rows.sort(key=lambda r: r.get("last_message_date") or "", reverse=True)
    for r in rows:
        r["_section"] = classify(r, today, quiet_after_days, reply_after_days)
        if r["_section"] == "discussion" and moved_to_unanswered(r, move_to_unanswered):
            r["_section"] = "unanswered"
        groups[r["_section"]].append(r)
    n = {k: len(v) for k, v in groups.items()}
    counts = {"deals": n["accepted"] + n["past"] + n["discussion"],
              "inbox": n["unanswered"] + n["declined"] + n["quiet"]}
    try:
        d = datetime.fromisoformat(last_run).astimezone(timezone.utc)
        when = f"{d:%b} {d.day}, {d.year}, {d:%H:%M} UTC"
    except (TypeError, ValueError):
        when = "never"

    accepted = groups["accepted"] + groups["past"]

    stats = ('<div class="stats">'
             + _stat("Accepted", str(len(accepted))) + _stat("In discussion", str(n["discussion"]))
             + _stat("Awaiting reply", str(n["unanswered"]), "unanswered.html")
             + "</div>")
    today = today or datetime.now(timezone.utc).date().isoformat()
    def next_attr(r):
        nb = next_by_kind(r, today)
        return f' data-next="{_e(nb[0][0])}"' if nb else ""

    action_chip = ('<div class="chips"><button type="button" class="chip action-chip" aria-pressed="false">'
                   'Needs action</button></div>')
    page1 = (_needs_action(groups["accepted"], today)
             + '<h2 class="sec right">This week</h2>'
             + _calendar(groups["accepted"])
             + action_chip
             + f'<h2>Accepted <span class="count">{len(accepted)}</span></h2>'
             + '<p class="hint">You agreed to both the pay and the deliverables. Hover a status to see your reply.</p>'
             + _table(accepted, MAIN_COLS, "deals", "No accepted deals yet.", row_attr=next_attr, today=today)
             + f'<h2 class="right">In discussion <span class="count">{n["discussion"]}</span></h2>'
             + '<p class="hint">You have replied, but have not agreed to final terms yet.</p>'
             + _table(groups["discussion"], DISCUSS_COLS, "discussion", "Nothing in discussion.",
                      row_attr=next_attr, today=today))

    label = {"unanswered": "Awaiting reply", "declined": "Declined", "quiet": "Went quiet"}
    chips = "".join(
        f'<button type="button" class="chip{" on" if k == "unanswered" else ""}" data-section="{k}" '
        f'aria-pressed="{"true" if k == "unanswered" else "false"}">{label[k]} <span>{n[k]}</span></button>'
        for k in ("unanswered", "declined", "quiet")
    )
    inbox = groups["unanswered"] + groups["declined"] + groups["quiet"]
    page2 = (f'<div class="chips" role="group" aria-label="Show">{chips}</div>'
             + _table(inbox, INBOX_COLS, "inbox", "Nothing here.",
                      lambda r: f' data-section="{r["_section"]}"'))

    out_dir.mkdir(parents=True, exist_ok=True)
    v = {"css_v": _asset_version(out_dir, "style.css"), "js_v": _asset_version(out_dir, "bg.js")}
    d1 = {deal_id(r): deal_details(r) for k in ("accepted", "past", "discussion") for r in groups[k]}
    d2 = {deal_id(r): deal_details(r) for k in ("unanswered", "declined", "quiet") for r in groups[k]}
    stats2 = ('<div class="stats">'
              + _stat("Awaiting reply", str(n["unanswered"])) + _stat("Declined", str(n["declined"]))
              + _stat("Went quiet", str(n["quiet"])) + "</div>")
    (out_dir / "index.html").write_text(_page("Deals", "deals", counts, when, page1, details=d1,
                                              words=("The", "Deals"), aside=stats, **v))
    (out_dir / "unanswered.html").write_text(_page("Unanswered", "inbox", counts, when, page2, details=d2,
                                                   words=("The", "Unanswered"), aside=stats2, **v))
    return {**n, **counts}
