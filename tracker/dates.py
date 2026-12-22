"""Dates in Claude's answers, so that every deadline shows on the website.

The website only shows a due date written as YYYY-MM-DD. Claude sometimes writes "January 2027", which
`tidy_dates` turns into a date (its words stay in the deal's timing), or puts a promised draft date into the notes
("creator promised first draft by weekend of Dec 12-13"), which `fill_promised_drafts` finds. Ranges use
the last day (Dec 12-13 becomes Dec 13).
"""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .changes import _next_dates, said
from .facts import facts

PACIFIC = ZoneInfo("America/Los_Angeles")


def pacific(when: str | None) -> str | None:
    """When an email was sent, in the creator's time. Its own date is in the sender's time zone, which would put an
    email from Korea a day ahead and the newest emails out of order."""
    if not isinstance(when, str) or len(when) <= 10:
        return when
    try:
        d = datetime.fromisoformat(when)
    except ValueError:
        return when
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(PACIFIC).isoformat()


MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
_MON = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|"
        r"nov(?:ember)?|dec(?:ember)?)\b\.?")
_SEP = r"\s*(?:-|–|—|to|through|thru|and|or|/)\s*"
# "Dec 12", "December 12-13", "Dec 12 to Dec 13", "Dec. 12th, 2026"
_MD = re.compile(_MON + r"\s+(\d{1,2})(?!\d)(?:st|nd|rd|th)?(?:" + _SEP + r"(?:" + _MON + r"\s+)?(\d{1,2})(?!\d)(?:st|nd|rd|th)?)?(?:,?\s+(\d{4}))?", re.I)
# "12 Dec", "12-13 December"
_DM = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?(?:" + _SEP + r"(\d{1,2})(?:st|nd|rd|th)?)?\s+(?:of\s+)?" + _MON + r"(?:,?\s+(\d{4}))?", re.I)
_YMD = re.compile(r"\b(20\d\d)[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")
_SLASH = re.compile(r"(?<![\d/.$])(\d{1,2})/(\d{1,2})(?:/(20\d\d|\d\d))?(?![\d/])")
_MONTH_ONLY = re.compile(rf"(?:by|in|during|before|until|around|the|end of|late|\s)*{_MON}(?:,?\s+(20\d\d))?", re.I)
# "7 days after" January 9 is not January 9
_COUNTED = re.compile(r"\b(days?|weeks?|months?)\s+(after|from|before|prior to|following)\s+(the\s+|on\s+)?$", re.I)
_PLAIN = re.compile(r"\b(by|on|due|before|until|no later than|the|(mon|tues?|wed(nes)?|thu(rs)?|fri|sat(ur)?|sun)(day)?)\b", re.I)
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


def _found(pattern: re.Pattern, text: str) -> list[re.Match]:
    return [m for m in pattern.finditer(text) if not _COUNTED.search(text[:m.start()])]


def _dates(clause: str, ref: date, first: bool = False) -> list[tuple[int, date]]:
    """[(where, date)] for the dates in the text. first: the first day of a range, not the last."""
    out = []
    for m in _found(_MD, clause):
        mon = MONTHS[m.group(1).lower()[:3]]
        day = int(m.group(2) if first else m.group(4) or m.group(2))
        if m.group(3) and not first:
            mon = MONTHS[m.group(3).lower()[:3]]
        d = _mk(int(m.group(5)) if m.group(5) else None, mon, day, ref)
        if d:
            out.append((m.start(), d))
    for m in _found(_DM, clause):
        if any(abs(m.start() - s) < 3 for s, _ in out):
            continue
        d = _mk(int(m.group(4)) if m.group(4) else None, MONTHS[m.group(3).lower()[:3]],
                int(m.group(1) if first else m.group(2) or m.group(1)), ref)
        if d:
            out.append((m.start(), d))
    return sorted(out)


def as_date(text: str | None, ref: date, first: bool = False) -> str | None:
    """A date in any common writing as YYYY-MM-DD, or None. A range or a month gives its last day
    (first: its first day). ref: around when it was written, for dates without a year."""
    t = " ".join(str(text or "").split())
    m = re.fullmatch(r"(20\d\d)[-/](\d{1,2})", t)
    month = (int(m[1]), int(m[2])) if m and 1 <= int(m[2]) <= 12 else None
    m = _MONTH_ONLY.fullmatch(t)
    if m:
        mon, year = MONTHS[m[1].lower()[:3]], int(m[2]) if m[2] else ref.year
        late = not m[2] and date(year, mon, calendar.monthrange(year, mon)[1]) < ref - timedelta(days=180)
        month = (year + late, mon)
    if month:
        last = calendar.monthrange(*month)[1]
        return date(*month, 1 if first and not re.search(r"\b(end|late)\b", t, re.I) else last).isoformat()
    found = [_mk(int(m[1]), int(m[2]), int(m[3]), ref) for m in _found(_YMD, t)]
    if not found:
        for a, b, y in (m.groups() for m in _found(_SLASH, t)):
            a, b = (int(a), int(b)) if int(a) <= 12 else (int(b), int(a))  # 12/20, or 20/12
            found.append(_mk(int(y) % 100 + 2000 if y else None, a, b, ref))
    found = [d for d in found or [d for _, d in _dates(t, ref, first)] if d]
    if not found:
        return None
    if re.search(r"\bweek of\b", t, re.I) and not first:
        return (max(found) + timedelta(days=6)).isoformat()
    return (min(found) if first else max(found)).isoformat()


_DUE = {"draft_due": "draft", "post_due": "post"}
_DEAL_DATES = {"draft_due_date": "draft", "post_due_date": "post", "start_date": "start", "end_date": "end"}


_TIME = re.compile(r"\b(today|tonight|tomorrow|days?|weeks?|weekends?|months?|years?|(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?|"
                   r"jan(?:uary)?|feb(?:ruary)?|march|april|(?:in|by|of|early|late|mid|until|this|next)[\s-]+may|june|july|aug(?:ust)?|sept?(?:ember)?|"
                   r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|spring|summer|autumn|fall|winter|christmas|xmas|holidays?|easter|valentine\S*|q[1-4])\b|[월일月日周週]", re.I)


def about_time(text: str) -> bool:
    """Whether emails say anything a date could come from, apart from the day they were sent."""
    text = re.sub(r"(?m)^--- Email #.*$", " ", text)
    return bool(_TIME.search(text)) or any(kind == "date" for kind, _ in facts(text))


def _one_day(text: str, ref: date) -> bool:
    """Whether the text is one date and nothing more: "by Friday, January 9" is, "after January 9" is not."""
    rest = text
    for p in (_YMD, _SLASH, _MD, _DM, _PLAIN):
        rest = p.sub(" ", rest)
    return not re.search(r"\w", rest) and as_date(text, ref, first=True) == as_date(text, ref) is not None


def _tidy(box: dict, names: dict, ref: date) -> list[tuple[str, str]]:
    """Make the dates in `names` exact. Returns [(which, what it said)] for those that said more than one day."""
    words = []
    for k, label in names.items():
        was = box.get(k)
        if was is None or re.fullmatch(r"20\d\d-\d\d-\d\d", str(was)) and as_date(was, ref):
            continue
        box[k] = as_date(was, ref, first=k == "start_date")
        if said(was) and not _one_day(str(was), ref):
            words.append((label, str(was)))
    return words


def tidy_dates(rec: dict, ref: date) -> None:
    """Every date of a record and its deals as YYYY-MM-DD, with words like "January 2027" kept in the deal's
    deadlines_text. Changes rec. ref: the date of the newest email."""
    for deal in [rec] + [d for d in rec.get("deals") or [] if isinstance(d, dict)]:
        items = [x for x in deal.get("deliverable_items") or [] if isinstance(x, dict)]
        dues = [[x.get(k) for k in _DUE] for x in items]
        words = [(f"{label} ({x['item']})" if len(items) > 1 and x.get("item") else label, was) for x in items for label, was in _tidy(x, _DUE, ref)]
        for label, was in _tidy(deal, _DEAL_DATES, ref):
            if not any(w == was and of.startswith(label) for of, w in words):  # the deal's own dates come from its deliverables
                words.append((label, was))
        if dues != [[x.get(k) for k in _DUE] for x in items]:
            _next_dates(deal)
        text = deal.get("deadlines_text") or ""
        new = "; ".join(f"{label}: {was}" for label, was in words if was.lower() not in text.lower())
        if new:
            deal["deadlines_text"] = f"{text}; {new}" if text else new[0].upper() + new[1:]
        for k in ("accepted_date", "invoiced_date", "paid_date"):
            if deal.get(k):
                deal[k] = as_date(deal[k], ref)
        for e in deal.get("payment_history") or []:
            if isinstance(e, dict) and e.get("date"):
                e["date"] = as_date(e["date"], ref) or e["date"]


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
        left = [it for it in items if not it.get("draft_done") and not it.get("post_done")]
        if not deal.get("draft_due_date") and (left or not items):
            d = promised_draft(deal.get("deadlines_text"), ref)
            if not d:
                d = next((it["draft_due"] for it in left if it.get("draft_due")), None)
            if d:
                deal["draft_due_date"] = d
                if len(items) == 1 and not items[0].get("draft_due"):
                    items[0]["draft_due"] = d
    return rec
