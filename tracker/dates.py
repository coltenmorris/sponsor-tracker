"""Backup reader for draft dates written in the deal notes.

Claude sometimes writes a promised draft date into the notes ("creator promised
first draft by weekend of Dec 12-13") without filling the draft due field. These
helpers find such a date and fill the empty field, so the deadline still shows.
Ranges use the last day (Dec 12-13 becomes Dec 13).
"""
from __future__ import annotations

import re
from datetime import date, timedelta

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_SEP = r"\s*(?:-|–|—|to|through|thru|and|or|/)\s*"
# "Dec 12", "December 12-13", "Dec 12 to Dec 13", "Dec. 12th, 2026"
_MD = re.compile(_MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?(?:" + _SEP + r"(?:" + _MON + r"\s+)?(\d{1,2})(?:st|nd|rd|th)?)?(?:,?\s+(\d{4}))?", re.I)
# "12 Dec", "12-13 December"
_DM = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?(?:" + _SEP + r"(\d{1,2})(?:st|nd|rd|th)?)?\s+" + _MON + r"(?:,?\s+(\d{4}))?", re.I)
_DRAFT = re.compile(r"\bdrafts?\b", re.I)
_NOT = re.compile(r"\b(not stated|not given|no draft|not required|tbd|unknown)\b", re.I)
# a draft that already happened is not a deadline
_DONE = re.compile(r"\b(submitted|sent|received|delivered|approved|shared|uploaded|reviewed)\b", re.I)
_CLOSED = {"Completed", "Declined", "Cancelled", "Canceled", "Expired", "Not interested"}


def _mk(year: int | None, month: int, day: int, ref: date) -> date | None:
    y = year or ref.year
    try:
        d = date(y, month, day)
    except ValueError:
        return None
    if year is None and d < ref - timedelta(days=180):
        d = date(y + 1, month, day)  # "Jan 5" written in December means next year
    return d


def _dates(clause: str, ref: date) -> list[tuple[int, date]]:
    out = []
    for m in _MD.finditer(clause):
        mon = MONTHS[m.group(1).lower()[:3]]
        day = int(m.group(4) or m.group(2))
        if m.group(3):
            mon = MONTHS[m.group(3).lower()[:3]]
        d = _mk(int(m.group(5)) if m.group(5) else None, mon, day, ref)
        if d:
            out.append((m.start(), d))
    for m in _DM.finditer(clause):
        if any(abs(m.start() - s) < 3 for s, _ in out):
            continue
        d = _mk(int(m.group(4)) if m.group(4) else None, MONTHS[m.group(3).lower()[:3]],
                int(m.group(2) or m.group(1)), ref)
        if d:
            out.append((m.start(), d))
    return sorted(out)


def promised_draft(text: str | None, ref: date) -> str | None:
    """The draft date a note mentions, as YYYY-MM-DD, or None."""
    if not text:
        return None
    for clause in re.split(r"[;\n]|\.(?=\s|$)", text):
        hit = _DRAFT.search(clause)
        if not hit or _DONE.search(clause):
            continue
        found = _dates(clause, ref)
        if not found:
            continue
        after = [d for s, d in found if s >= hit.start()]
        before = [d for s, d in found if s < hit.start()]
        if after:
            return after[0].isoformat()
        if not _NOT.search(clause):
            return before[-1].isoformat()
    return None


def _ref(rec: dict, fallback: date) -> date:
    v = (rec.get("last_message_date") or rec.get("accepted_date") or "")[:10]
    try:
        return date.fromisoformat(v)
    except ValueError:
        return fallback


def fill_promised_drafts(rec: dict, today: date | None = None, ref: str | None = None) -> dict:
    """Fill empty draft due dates from the notes, in the record and in each deal. Changes rec.
    ref (YYYY-MM-DD) is the date the notes were written around, for dates with no year."""
    try:
        ref_d = date.fromisoformat(ref) if ref else _ref(rec, today or date.today())
    except ValueError:
        ref_d = _ref(rec, today or date.today())
    ref = ref_d
    for deal in [rec] + [d for d in rec.get("deals") or [] if isinstance(d, dict)]:
        if deal.get("status") in _CLOSED:
            continue
        items = [it for it in deal.get("deliverable_items") or [] if isinstance(it, dict)]
        for it in items:
            if not it.get("draft_due") and not it.get("draft_done"):
                d = promised_draft(it.get("notes"), ref)
                if d:
                    it["draft_due"] = d
        if not deal.get("draft_due_date"):
            d = promised_draft(deal.get("deadlines_text"), ref)
            if not d:
                d = next((it["draft_due"] for it in items if it.get("draft_due")), None)
            if d:
                deal["draft_due_date"] = d
                if len(items) == 1 and not items[0].get("draft_due"):
                    items[0]["draft_due"] = d
    return rec
