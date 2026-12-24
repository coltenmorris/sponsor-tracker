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
import unicodedata
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from html import escape
from pathlib import Path
import copy

from .dates import fill_promised_drafts
from . import reels as ig
from .payments import (PAY_CATS, PAY_LABEL, PAY_RANK, PAY_SHORT, PAY_STATUSES, PAY_TONE, apply_edits,
                       clean_payments, money_summary, pay_category, payment_status, scam_flag)
from .verify import FREEMAIL, _levenshtein as spelled_apart, registrable
from .wording import to_you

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
REPLY_AFTER_DAYS = 14
AGREED_QUIET_AFTER_DAYS = 30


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


def stale_needs_reply(r: dict, today: str, days: int = REPLY_AFTER_DAYS) -> bool:
    """The brand's email is the newest one and you have not answered it for `days` days. Counts for
    every deal still being discussed in that thread, not only the latest."""
    if r.get("fixed") or r.get("last_from_me") is not False:
        return False
    waited = _days_since_last(r, today)
    return waited is not None and waited >= days


def nothing_came_of_it(r: dict, today: str, days: int = AGREED_QUIET_AFTER_DAYS) -> bool:
    """You agreed, but the work never started: there is no due date, nothing was sent, posted, billed or
    paid, and nobody has written for `days` days. A status you set yourself is left alone."""
    if norm_status(r) not in ("Agreed", "Contract sent") or r.get("fixed"):
        return False
    if r.get("_payments") or r.get("_reels") or payment_status(r, True)[0] in ("Invoiced", "Partly paid", "Paid"):
        return False
    items = [it for it in (r.get("deliverable_items") or []) if isinstance(it, dict)]
    if any(_iso(x.get(k)) for x in items for k in ("draft_due", "post_due")) or any(_iso(r.get(k)) for k in ("draft_due_date", "post_due_date")):
        return False
    if any(step_done(it, kind) for it in items for kind in ("Draft", "Post")) or any(_iso(r.get(k)) >= today for k in ("start_date", "end_date")):
        return False
    waited = _days_since_last(r, today)
    return waited is not None and waited >= days


def _today() -> str:
    """Today's date where the creator is (UTC is already tomorrow from 4 or 5 PM Pacific)."""
    return datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()


def classify(r: dict, today: str | None = None, quiet_after_days: int = QUIET_AFTER_DAYS,
             reply_after_days: int = REPLY_AFTER_DAYS, agreed_quiet_after_days: int = AGREED_QUIET_AFTER_DAYS) -> str:
    """One of: 'accepted', 'past', 'discussion', 'unanswered', 'declined', 'quiet'."""
    status = norm_status(r)
    today = today or _today()
    if status == "Declined" or r.get("creator_accepted") == "Declined":
        return "declined"
    if is_accepted(r):
        end = (r.get("end_date") or "")[:10]
        # an end date can pass while a draft or post is still due, or the emails say so (assume_done): that deal is not finished
        ended = status == "Completed" or (len(end) == 10 and end < today and not next_deadline(r, today)
                                          and not r.get("fixed") and not r.get("_going"))
        return "past" if ended else "quiet" if nothing_came_of_it(r, today, agreed_quiet_after_days) else "accepted"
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
    "source_emails", "payment_status", "invoiced_date", "paid_date", "payment_history",
    "product", "usage_rights", "exclusivity", "payment_terms", "must_include", "revisions",
}
# Shown in the pop-up when an email says anything about them
TERM_LABELS = [("product", "Product"), ("usage_rights", "Usage rights"), ("exclusivity", "Exclusivity"),
               ("payment_terms", "Payment terms"), ("must_include", "Must include"), ("revisions", "Revisions")]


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
    if len(deals) == 1:
        # a thread with one deal: that deal IS the thread's deal, so empty terms fall back to it
        base = {k: v for k, v in record.items() if k != "deals"}
    rows = []
    for i, d in enumerate(deals):
        row = dict(base)
        for k, v in d.items():
            if v is None and len(deals) == 1 and record.get(k) is not None:
                continue  # keep the thread's value instead of an empty one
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


_NO_NAME = re.compile(r"\b(?:un|not )(?:named|known|specified|disclosed|identified|stated)\b|^n/?a$", re.I)
_OWN_NAME = re.compile(r"@?winter ?scopex", re.I)


def _names_someone(name: str | None) -> bool:
    """Not empty, not your own name, and not words for a brand the emails do not name: "Smilers (unnamed brands)" names
    someone, "Unnamed brand (via Smilers)" does not."""
    outside = re.sub(r"\(.*?\)", " ", name or "").strip()
    return bool(outside) and not _NO_NAME.search(outside) and not _OWN_NAME.fullmatch(outside)


def shown_name(r: dict) -> str:
    """The brand. When the emails do not name it: the agency, else the sender's site, or the address of a private mailbox."""
    for name in (r.get("brand_name"), r.get("agency_name")):
        if _names_someone(name):
            return name
    sender = ((r.get("verification") or {}).get("sender") or "").strip().lower()
    site = registrable(sender.rpartition("@")[2])
    return (sender if site in FREEMAIL else site) or "Unknown brand"


def _plain_name(name: str | None) -> str:
    """'Nike Inc.' and 'NIKE' are 'nike'. Empty when the emails do not name the brand."""
    if not _names_someone(name):
        return ""
    text = "".join(c for c in unicodedata.normalize("NFKD", (name or "").lower()) if not unicodedata.combining(c))
    return "".join(w for w in re.findall(r"\w+", text.replace("'", "").replace("’", ""))
                   if w not in {"inc", "llc", "ltd", "co", "the", "official", "team", "brand"})


def _alike(a: str, b: str) -> bool:
    """Two ways to write one brand: 'BrightVane' and 'Brightvane Beauty', 'JELLYEE' and 'JELLYCEE'."""
    short = [_plain_name(re.sub(r"\(.*?\)", " ", x)) for x in (a, b)]
    return min(map(len, short)) >= 3 and (short[0] in _plain_name(b) or short[1] in _plain_name(a)
                                          or len(short[0]) >= 5 and spelled_apart(*short) <= 1)


def group_brands(rows: list[dict]) -> None:
    """Which deals are the same brand's (`_brand`), even in separate threads: those with its name, and on one site also
    other spellings of it. The site alone does not tell, as an agency's stands for many brands."""
    same: dict[str, str] = {}

    def group(name: str) -> str:
        while same[name] != name:
            name = same[name]
        return name
    sites: dict[str, dict[str, str]] = {}
    for r in rows:
        written = shown_name(r)
        name, site = _plain_name(written), (r.get("official_domain") or "").lower().strip()
        r["_brand"] = name or f"?{r.get('thread_id')}"
        if name:
            same.setdefault(name, name)
            for other, spelled in sites.setdefault(site, {}).items():
                if site and _alike(written, spelled):
                    same[group(name)] = group(other)
            sites[site][name] = written
    for r in rows:
        if r["_brand"] in same:
            r["_brand"] = group(r["_brand"])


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


_DRAFT_SENT = re.compile(r"\b(draft|first cut|rough cut)s?\b[^.;]{0,40}\b(sent|delivered|submitted|shared|uploaded|approved)\b"
                         r"|\b(sent|delivered|submitted|shared|uploaded)\b[^.;]{0,25}\b(the |my |a |first )?(draft|first cut|rough cut)\b", re.I)
_POSTED = re.compile(r"(?<!be )(?<!been )(?<!get )(?<!once )(?<!when )(?<!after )(?<!until )"
                     r"\b(posted|went live|is now live|now live|published)\b"
                     r"(?![^.;]{0,20}\b(by|on or before|no later|within|before|after|between|no earlier|around|on)\b)", re.I)


def step_done(it: dict, kind: str) -> bool:
    """Whether a deliverable's draft or post is already done: the flag from the read, or notes
    that say so ("draft sent Dec 13", "posted Dec 17")."""
    flag = it.get("draft_done" if kind == "Draft" else "post_done")
    if flag is not None:
        return bool(flag)
    notes = it.get("notes") or ""
    return bool((_DRAFT_SENT if kind == "Draft" else _POSTED).search(notes))


def deadlines(r: dict) -> list[tuple[str, str, str]]:
    """[(YYYY-MM-DD, "Draft" | "Post", deliverable)] still to do for a deal, earliest first.
    Steps already done (draft sent, content posted) are left out."""
    out, had_items = [], False
    for it in r.get("deliverable_items") or []:
        if not isinstance(it, dict):
            continue
        name = to_you(it.get("item")) or "Deliverable"
        for kind, key in (("Draft", "draft_due"), ("Post", "post_due")):
            d = _iso(it.get(key))
            if d:
                had_items = True
                if not step_done(it, kind):
                    out.append((d, kind, name))
    if not out and not had_items:  # deal-level dates when the deliverables have none
        what = to_you((r.get("deliverables") or ["Deliverables"])[0])
        for kind, key in (("Draft", "draft_due_date"), ("Post", "post_due_date")):
            d = _iso(r.get(key))
            if d:
                out.append((d, kind, what))
    return sorted(set(out))


def next_deadline(r: dict, today: str) -> tuple[str, str, str] | None:
    """The next deadline from today on (passed ones count as done), or None."""
    nb = next_by_kind(r, today)
    return nb[0] if nb else None


# What emails and next steps say while a video is still being made or waiting to go up. The second kind is also said of paperwork
# and of posts that are up, so it only counts in a sentence about neither.
_NOT_OUT = re.compile(
    r"\bdrafts?\b(?! (?:contract|agreement|invoice))|\bre-?(?:edit|shoot|film|do)\w*\b|\bfilming\b"
    r"|(?:\b(?:before|off on|ready to|go ahead and|will)|['’]ll) (?:post|publish|upload)(?:ing)?\b"
    r"|\b(?:post|publish|upload) (?:it|(?:the|your|this) (?:[\w-]+ )?(?:reel|video|content|clip|stor(?:y|ies)))\b"
    r"|(?:\bnot|n['’]t) (?:been |yet )*(?:posted|published|live|up)\b", re.I)
_BEING_CHANGED = re.compile(r"\b(?:revis\w*|approv\w*|feedback|changes?|edits?)\b", re.I)
_OTHER_MATTER = re.compile(r"\b(?:invoic\w*|pay\w*|paid|contract|agreement|usage|rights|posted|published)\b", re.I)
LATE_DAYS = 14  # this many days without an email, and a passed due date means done again


def still_being_made(text: str | None) -> bool:
    """Whether an email or a next step says that a video is not out yet."""
    return any(_NOT_OUT.search(x) or _BEING_CHANGED.search(x) and not _OTHER_MATTER.search(x)
               for x in re.split(r"(?<=[.;!?])\s+|\n+", text or ""))


def _still_going(r: dict, due: str, today: str) -> bool:
    """`due` has passed, but an email about this deal from after that day says the video is not out yet."""
    newest = r.get("_deal_i", 0) == r.get("_deal_n", 1) - 1  # the next step is about the conversation's newest deal
    mails = [(_iso(m.get("date")), [m.get("note"), *(m.get("more") or [])]) for m in _email_notes(r)]
    if not mails and newest:  # read before notes were kept
        mails = [(_iso(r.get("last_message_date")), [])]
    since = [(day, texts) for day, texts in mails if day > due]
    if not since or (date.fromisoformat(today) - date.fromisoformat(max(day for day, _ in since))).days > LATE_DAYS:
        return False
    return any(still_being_made(t) for _, texts in since for t in texts) or newest and still_being_made(r.get("next_step"))


def assume_done(r: dict, today: str) -> None:
    """A passed due date means the work was done: an accepted deal's draft or post counts as sent or posted the day after it was
    due, and the deal is Completed once every deliverable is posted. Two things keep it going, with its last post still to come:
    you (or config.yaml) set the status, or an email from after the due date says the video is not out yet. Changes the row in place."""
    if not is_accepted(r) or norm_status(r) in ("Completed", "Declined"):
        return
    items = [it for it in (r.get("deliverable_items") or []) if isinstance(it, dict)]
    all_up = bool(items) and all(step_done(it, "Post") for it in items)  # the emails or linked reels say so
    dated, assumed = False, []
    for it in items:
        draft, post = _iso(it.get("draft_due")), _iso(it.get("post_due"))
        dated = dated or bool(draft or post)
        if post and post < today:
            if not step_done(it, "Post"):
                assumed.append((post, it))
            it["post_done"] = it["draft_done"] = True
        elif draft and draft < today:
            it["draft_done"] = True
    post, end = _iso(r.get("post_due_date")), _iso(r.get("end_date"))
    if dated:
        finished = all(step_done(it, "Post") for it in items)
    else:  # one date for the whole deal; with several deliverables it may be only the first one's
        finished = bool(post) and post < today and max(len(items), len(r.get("deliverables") or [])) <= 1
    if not finished and not (end and end < today and not next_deadline(r, today)):
        return
    due = max((day for day, _ in assumed), default=post if post and post < today else end)
    if r.get("fixed") or not all_up and _still_going(r, due, today):
        r["_going"] = True
        for day, it in assumed:
            if day == due:
                it["post_done"] = False
    elif finished:
        r["status"] = "Completed"


def _deliverables_tip(r: dict) -> str:
    items = [it for it in (r.get("deliverable_items") or []) if isinstance(it, dict)]
    if not items:
        return "\n".join(map(to_you, r.get("deliverables") or []))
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
            bits.append(to_you(str(it["notes"])))
        lines.append(f"• {to_you(it.get('item')) or 'Deliverable'}" + (": " + ", ".join(bits) if bits else ""))
    return "\n".join(lines)


def _due_span(d: str, kind: str, deal_id: str | None = None) -> str:
    short = _date(d).rsplit(",", 1)[0]
    inner = f'<span class="due-k">{_e(kind)}</span> {_e(short)}'
    if deal_id:  # clickable: opens the deal's details
        return (f'<button type="button" class="due" data-deal="{_e(deal_id)}" data-date="{_e(d)}" '
                f'data-kind="{_e(kind)}" aria-haspopup="dialog">{inner}</button>')
    return f'<span class="due" data-date="{_e(d)}" data-kind="{_e(kind)}">{inner}</span>'


def deal_id(r: dict) -> str:
    return f"{r.get('thread_id')}-{r['deal_id'] if r.get('deal_id') is not None else r.get('_deal_i', 0)}"


def upcoming(r: dict, today: str) -> list[tuple[str, str, str]]:
    """Every deadline from today on. Passed ones count as done; completed or declined deals have none."""
    return [] if norm_status(r) in ("Completed", "Declined") else [x for x in deadlines(r) if x[0] >= today]


def next_by_kind(r: dict, today: str) -> list[tuple[str, str, str]]:
    """The next outstanding Draft and the next outstanding Post (each at most once), earliest first."""
    seen, out = set(), []
    for d, kind, what in upcoming(r, today):
        if kind not in seen:
            seen.add(kind)
            out.append((d, kind, what))
    return out


def final_due(r: dict) -> str | None:
    """When the deal's last deliverable is due, done or not: the latest post date, or the latest
    draft date when no post date is known. None while that is not known."""
    items = [it for it in (r.get("deliverable_items") or []) if isinstance(it, dict)]
    if any(it.get("unlisted") and not it.get("post_done") for it in items):
        return None  # more videos are to come, and nobody has said when
    for key in ("post_due", "draft_due"):
        found = [d for d in [_iso(it.get(key)) for it in items] + [_iso(r.get(key + "_date"))] if d]
        if found:
            return max(found)
    return None


def _short_date(d: str) -> str:
    """"Jan 6"; the year is added only for dates about ten months away or more."""
    gap = datetime.strptime(d, "%Y-%m-%d") - datetime.strptime(_today(), "%Y-%m-%d")
    return _date(d) if abs(gap.days) > 300 else _date(d).rsplit(",", 1)[0]


def _due_cell(nb: list[tuple[str, str]], final: str | None, did: str) -> str:
    """Due column: what is due next (`nb`: date and kind), then the final deliverable's due date.
    With nothing left to do, only the final date (or "Details" when the emails give no dates)."""
    label = _short_date(final) if final else ""
    if not nb:
        btn = (f'<button type="button" class="due details" data-deal="{_e(did)}" aria-haspopup="dialog">'
               f'{_e(label) or "Details"}</button>')
        # upcoming dates sort first, then past ones, then deals with no date
        return _td(btn, sort="9" + final if final else "9999", raw=True, cls="c-due",
                   title="When the final deliverable was due" if final else None)
    body = "".join(_due_span(d, kind, did) for d, kind in nb)
    if final:
        body = body.replace(' data-date=', f' data-final="{_e(label)}" data-date=')
        if final > nb[0][0]:  # phones show only the first date, so they need this line more often
            body += f'<span class="due-final{" narrow" if final <= nb[-1][0] else ""}">Final {_e(label)}</span>'
    return _td(body, sort=nb[0][0], raw=True, title="Tap a date for the full deliverables", cls="c-due")


def _email_notes(r: dict) -> list[dict]:
    """The saved notes of the emails about this deal, newest first. An email that is not about a
    certain deal goes with the thread's newest one."""
    newest = r.get("_deal_i", 0) == r.get("_deal_n", 1) - 1
    notes = [m for m in r.get("email_notes") or [] if (r.get("deal_id") in m["deals"] if m.get("deals") else newest)]
    return notes[::-1]


def deal_details(r: dict) -> dict:
    """Everything the pop-up shows for one deal (plain data; the browser inserts it as text).
    What Claude wrote goes through `to_you`; an email's own words do not."""
    items = []
    for it in r.get("deliverable_items") or []:
        if isinstance(it, dict):
            row = {k: it.get(k) for k in ("item", "platform", "draft_due", "post_due", "keep_live", "notes")}
            if _iso(it.get("posted")):  # from a linked Instagram reel
                row["posted"] = _short_date(it["posted"])
            row["draft_done"], row["post_done"] = step_done(it, "Draft"), step_done(it, "Post")
            items.append(row)
    if not items:
        items = [{"item": x} for x in (r.get("deliverables") or []) if x]
    for it in items:
        for k in ("draft_due", "post_due"):
            if it.get(k):
                it[k] = _date(it[k]) if _iso(it[k]) else it[k]
        for k in ("item", "keep_live", "notes"):
            if it.get(k):
                it[k] = to_you(it[k])
    label, _ = pay_short(r)
    st = norm_status(r)
    notes = _email_notes(r)
    emails = [{"date": _date(m["date"]) if _iso(m.get("date")) else "", "from": "You" if m.get("from") == "ME" else m.get("from") or "",
               "text": to_you(m.get("note")) or m.get("begins") or "", "more": m.get("more") or [], "files": m.get("files") or []} for m in notes]
    return {
        "terms": [[name, to_you(str(r[k]))] for k, name in TERM_LABELS if r.get(k)],
        "questions": [] if st in ("Completed", "Declined") else
        [to_you(str(q)) for q in r.get("open_questions") or [] if q],
        "emails": [m for m in emails if m["text"] or m["more"] or m["files"]],
        "docs": [] if scam_flag(r) and not is_accepted(r) else [[x["label"], x["url"], _date(m["date"])] for m in notes for x in m.get("docs") or []
                                         if str(x.get("url")).startswith("https://")],
        "contact": re.sub(r"\s*<([^>]*)>", r", \1", r.get("contact") or (r.get("verification") or {}).get("sender") or "").strip(", "),
        "brand": shown_name(r),
        "deal": r.get("title") or "",
        "status": STATUS_LABEL.get(st, st),
        "pay": to_you(r.get("compensation_text")) or label,
        "type": norm_type(r),
        "items": items,
        "deadlines": to_you(r.get("deadlines_text")) or "",
        "accepted": (f'{_date(r.get("accepted_date"))}: {to_you(r["acceptance_evidence"])}' if r.get("acceptance_evidence")
                     and r.get("accepted_date") else to_you(r.get("acceptance_evidence")) or ""),
        "next": ((f"Went quiet: you agreed{' on ' + _date(r['accepted_date']) if _iso(r.get('accepted_date')) else ''}, but there has "
                  f"been no email since {_date(r.get('last_message_date'))} and there is no due date. "
                  + (to_you(r.get("next_step")) or "")).strip()
                 if r.get("_section") == "quiet" and is_accepted(r)
                 else f"Went quiet: the brand has not replied to "
                 f"{'your counteroffer' if r.get('creator_accepted') == 'Counter-offered' else 'your last email'} "
                 f"since {_date(r.get('last_message_date'))}."
                 if r.get("_section") == "quiet" and r.get("last_from_me")
                 else (f"Waiting on your reply since {_date(r.get('last_message_date'))}. "
                       + (to_you(r.get("next_step")) or "")).strip()
                 if r.get("_section") == "unanswered" and r.get("i_replied") and r.get("last_from_me") is False
                 else to_you(r.get("next_step")) or ""),
        "summary": to_you(r.get("summary")) or "",
        "sources": "" if emails else to_you(r.get("source_emails"), numbered=True) or "",
        "agency": r.get("agency_name") or "",
        "gmail": f"https://mail.google.com/mail/#all/{r.get('thread_id')}",
        **_payment_details(r),
    }


def link_brand_deals(rows: list[dict], *pages: dict) -> None:
    """Give each deal's pop-up the brand's other deals, wherever they are listed. `pages` are the
    pop-up details of the Deals page and the Unanswered page."""
    order = {k: i for i, k in enumerate(("accepted", "discussion", "past", "unanswered", "quiet", "declined"))}
    brands: dict[str, list] = {}
    for r in rows:
        brands.setdefault(r["_brand"], []).append(r)
    for mine in brands.values():
        if len(mine) < 2:
            continue
        mine = sorted(mine, key=lambda r: order.get(r.get("_section"), 9))
        entries = [{"id": deal_id(r), "name": r.get("title") or r.get("subject") or norm_type(r) or "Deal",
                    "status": STATUS_LABEL.get(norm_status(r), norm_status(r)), "pay": pay_short(r)[0],
                    "page": next((i for i, p in enumerate(pages) if deal_id(r) in p), 0)} for r in mine]
        for r in mine:
            for p in pages:
                if deal_id(r) in p:
                    p[deal_id(r)]["others"] = [x for x in entries if x["id"] != deal_id(r)]


def _payment_details(r: dict) -> dict:
    acc = is_accepted(r)
    flag = scam_flag(r)
    edit = r.get("_edit") or {}
    hist = [{"date": _date(h.get("date")) if _iso(h.get("date")) else (h.get("date") or ""), "event": to_you(h.get("event")) or ""}
            for h in (r.get("payment_history") or []) if isinstance(h, dict) and h.get("event")]
    hist += [{"date": _date(x["date"]), "event": f'{_money(x["amount"], "USD")} received (added by you)'
              + (f': {x["note"]}' if x["note"] else "")} for x in r.get("_payments") or []]
    return {
        "editable": acc or bool(edit) or norm_status(r) in ACCEPTED_STATUSES,
        "payauto": [x or "" for x in payment_status({**r, "_edit": {}}, acc)],  # without what you set by hand
        "invoiced": _date(r.get("invoiced_date")) if _iso(r.get("invoiced_date")) else "",
        "paid": _date(r.get("paid_date")) if _iso(r.get("paid_date")) else "",
        "payhist": hist,
        "edit": {k: edit.get(k) for k in ("status", "payment_status", "paid_date", "amount_paid", "note", "at")
                 if edit.get(k) not in (None, "")},
        "amount": r.get("compensation_amount") if (r.get("compensation_currency") or "USD") != "%" else None,
        "flag": flag[0] if flag else "", "flagwhy": flag[2] if flag else "",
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


def _brand_cell(r: dict, child: str = "") -> str:
    name = shown_name(r)
    tip = " | ".join(x for x in (name, to_you(r.get("summary")), r.get("next_step") and f"Next: {to_you(r['next_step'])}") if x)
    if child:  # a repeat deal under its brand's group header; "Unnamed fashion retailer" tells an agency's pitches apart
        name = r["brand_name"] if _NO_NAME.search(r.get("brand_name") or "") else name
        label = deal_label(r) if _plain_name(name) == _plain_name(child) else f"{name}: {deal_label(r)}"
        return (f'<th scope="row" class="c-brand child" data-sort="{_e(name.lower())}" title="{_e(name + ": " + label)}">'
                f'<a href="{_gmail(r)}" target="_blank" rel="noopener">{_e(label)}</a></th>')
    tag = ""
    if r.get("_deal_n", 1) > 1:  # one of several deals in this thread; name it on hover only
        tip = f"{name}: {deal_label(r)} | " + tip
    return (f'<th scope="row" class="c-brand" data-sort="{_e(name.lower())}" title="{_e(tip)}">'
            f'<a href="{_gmail(r)}" target="_blank" rel="noopener">{_e(name)}</a>{tag}</th>')


def _cell(r: dict, c: str, child: str = "", today: str | None = None) -> str:
    """child: the name of the brand group the deal is listed under."""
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
            tip = f'{st}. You agreed{" on " + _date(r.get("accepted_date")) if r.get("accepted_date") else ""}: {to_you(r["acceptance_evidence"])}'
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
        if key is None or key <= 0:  # no amount: real-money offers still sort above product-only ones
            key = {"paid": -1, "affiliate": -2, "gifting": -3, "none": -4}[pay_category(r)]
        return _td(body, sort=key, title=to_you(r.get("compensation_text")) or label, raw=True, cls="c-pay num")
    if c == "deliverables":
        d = r.get("deliverables") or [it.get("item") for it in (r.get("deliverable_items") or []) if isinstance(it, dict)]
        d = [to_you(x) for x in d if x]
        joined = " + ".join(d)
        if len(joined) <= 48:  # short lists read better spelled out: "UGC video + Instagram Reel"
            text = joined
        else:
            text = (d[0] + (f" +{len(d) - 1}" if len(d) > 1 else "")) if d else ""
        return _td(text, sort=len(d), title=_deliverables_tip(r), cls="c-deliv")
    if c == "due":
        return _due_cell([(d, kind) for d, kind, _ in next_by_kind(r, today or _today())], final_due(r), deal_id(r))
    if c == "dates":
        full, key = _dates_short(r)
        start = _date(key) if key else ""
        tip = " | ".join(x for x in (full, to_you(r.get("deadlines_text"))) if x)
        return _td(start, sort=key, title=tip, cls="c-dates")
    if c == "score":
        return _score_cell(r)
    if c == "payment":
        st, src = payment_status(r, is_accepted(r))
        did = deal_id(r)
        if not st:
            return _td("", sort="9", cls="c-payst")
        tip = {"you": "Set by you", "emails": "From the emails", "guess": "Guessed from the pay notes"}[src]
        if r.get("paid_date") and st == "Paid":
            tip += f". Paid {_date(r['paid_date'])}"
        elif r.get("invoiced_date") and st in ("Invoiced", "Partly paid"):
            tip += f". Invoiced {_date(r['invoiced_date'])}"
        mark = ' <span class="by-you" aria-label="set by you">●</span>' if src == "you" else ""
        body = (f'<button type="button" class="paybtn" data-deal="{_e(did)}" data-focus="pay" aria-haspopup="dialog" '
                f'title="{_e(tip)}. Tap to change."><span class="pill {PAY_TONE[st]}"><span class="full">'
                f'{_e(PAY_LABEL[st])}</span><span class="short">{_e(PAY_SHORT[st])}</span></span>{mark}</button>')
        return _td(body, sort=str(PAY_RANK.get(st, 9)), raw=True, cls="c-payst")
    if c == "flag":
        f = scam_flag(r)
        v = (r.get("verification") or {}).get("score")
        key = v if isinstance(v, (int, float)) else 50
        if not f:
            return _td("", sort=key, cls="c-flag")
        short = {"Check sender": "Check", "Possible scam": "Scam?"}.get(f[0], f[0])  # phones
        pill = (f'<span class="pill {f[1]}" title="{_e(f[2])}"><span class="full">{_e(f[0])}</span>'
                f'<span class="short">{_e(short)}</span></span>')
        return _td(pill, sort=key, raw=True, cls="c-flag")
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
    "due": "Due",
    "score": '<span class="full">Sender</span><span class="short">Score</span>',
    "payment": "Payment", "flag": '<span class="full">Sender check</span><span class="short">Check</span>',
    "last": '<span class="full">Last email</span><span class="short">Date</span>',
}
NUMERIC = {"pay", "score"}
CLS = {"brand": "c-brand", "type": "c-type", "status": "c-status", "pay": "c-pay num",
       "deliverables": "c-deliv", "dates": "c-dates", "due": "c-due", "score": "c-score num", "last": "c-last num",
       "payment": "c-payst", "flag": "c-flag"}


def _group_name(rows: list[dict]) -> str:
    """The brand as most of its deals write it."""
    names = [shown_name(r) for r in rows]
    return max(names, key=names.count)


def _group_head(rows: list[dict], cols: list[str], today: str | None = None) -> str:
    """Collapsed row for a brand with more than one deal. It has the same columns as every other
    row (totals and shared values); clicking it shows the deals underneath."""
    today = today or _today()
    name = _group_name(rows)
    cells = []
    for c in cols:
        if c == "brand":
            cells.append(f'<th scope="rowgroup" class="c-brand" data-sort="{_e(name.lower())}" title="{_e(name)}: '
                         f'{len(rows)} deals"><button type="button" class="grp-btn" aria-expanded="false">'
                         f'<span class="chev" aria-hidden="true">▸</span>{_e(name)}</button></th>')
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
            finals = [(f, x) for x in rows for f in [final_due(x)] if f]
            final, last = max(finals, key=lambda t: t[0]) if finals else (None, rows[0])
            if nexts:
                (d, kind, _), x = min(nexts, key=lambda t: t[0][0])
                cells.append(_due_cell([(d, kind)], final, deal_id(x)))
            else:
                cells.append(_due_cell([], final, deal_id(last)))
        elif c == "last":
            cells.append(_cell(max(rows, key=lambda x: x.get("last_message_date") or ""), "last"))
        elif c == "payment":
            sts = {payment_status(x, is_accepted(x))[0] for x in rows} - {None}
            if len(sts) == 1:
                st = sts.pop()
                cells.append(_td(_pill(PAY_LABEL[st], PAY_TONE[st]), sort=str(PAY_RANK.get(st, 9)), raw=True, cls="c-payst"))
            else:
                cells.append(_td(_pill("Mixed", "info", "Open the group to see each deal") if sts else "",
                                 sort="5", raw=True, cls="c-payst"))
        elif c == "flag":  # the worst one: nobody should have to open the group to see it
            cells.append(_cell(max(rows, key=lambda x: ("info", "bad").index(f[1]) + 1 if (f := scam_flag(x)) else 0), "flag"))
        else:
            cells.append(_td(""))
    return (f'<tr class="group-head" title="Click to show the {len(rows)} deals with {_e(name)}">' + "".join(cells) + "</tr>")


def _part_head(k: str, n: int, cols: list[str]) -> str:
    """The heading above a part of the table. One cell per column, as a wide cell would add columns where some are hidden."""
    text = f'{PARTS[k]} <span class="count">{n}</span>'
    if k == "old":
        text = f'<button type="button" class="part-btn" aria-expanded="false"><span class="chev" aria-hidden="true">▸</span>{text}</button>'
    return (f'<tbody class="part" data-part="{k}"><tr><th scope="rowgroup" class="{CLS[cols[0]]}">{text}</th>'
            + "".join(f'<td class="{CLS[c]}"></td>' for c in cols[1:]) + "</tr></tbody>")


def _table(rows: list[dict], cols: list[str], table_id: str, empty: str, row_attr=None,
           today: str | None = None, sorted_by: str = "last", part_of=None) -> str:
    """Rows are grouped by brand: one <tbody> per brand, so sorting keeps a brand's deals together. A brand with
    deals under two filter tabs has a group in each. `part_of` puts a group under one of the headings in PARTS."""
    head = "".join(
        f'<th scope="col" class="{CLS[c]}" data-type="{"num" if c in NUMERIC else "text"}"'
        f'{" aria-sort=descending" if c == sorted_by else ""}><button type="button">{HEAD[c]}</button></th>'
        for c in cols
    )
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in rows:  # rows arrive newest first, so groups (and deals inside them) stay newest first
        groups.setdefault((r["_section"], r["_brand"]), []).append(r)
    parts: dict[str, list[list[dict]]] = {}
    for g in groups.values():
        parts.setdefault(part_of(g) if part_of else "", []).append(g)
    bodies = []
    for k in [*PARTS, ""]:
        if k in parts and k and (k != "other" or "known" in parts):  # "Other brands" only says something below the ones you know
            bodies.append(_part_head(k, sum(map(len, parts[k])), cols))
        for g in parts.get(k, []):
            multi = _group_name(g) if len(g) > 1 else ""
            trs = [_group_head(g, cols, today)] if multi else []
            for r in g:
                trs.append(f"<tr{row_attr(r) if row_attr else ''}{' class=child' if multi else ''}>"
                           + "".join(_cell(r, c, child=multi, today=today) for c in cols) + "</tr>")
            bodies.append(f'<tbody class="grp{" multi collapsed" if multi else ""}"{f" data-part={k}" if k else ""}>' + "".join(trs) + "</tbody>")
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
  // The parts of "Awaiting reply" stay in this order, each sorted by itself; other rows have none
  function part(body) { return body.dataset.part ? ['known', 'other', 'old'].indexOf(body.dataset.part) : 9; }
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
        var groups = Array.prototype.filter.call(table.tBodies, function (b) { return !b.classList.contains('empty-body') && !b.classList.contains('part'); });
        if (groups.length > 1 || (groups[0] && !groups[0].classList.contains('grp'))) {
          // sort deals inside each brand group, then the groups themselves
          groups.forEach(function (b) {
            var head = b.querySelector('.group-head');
            var rows = Array.prototype.filter.call(b.rows, function (r) { return !r.classList.contains('group-head'); });
            rows.sort(cmp).forEach(function (r) { b.appendChild(r); });
            if (head) b.insertBefore(head, b.firstChild);
          });
          var empty = table.querySelector('.empty-body');
          groups.sort(function (a, b) { return part(a) - part(b) || cmp(firstDeal(a), firstDeal(b)); })
                .forEach(function (b) { table.insertBefore(b, empty); });
          table.querySelectorAll('.part').forEach(function (h) { table.insertBefore(h, table.querySelector('.grp[data-part="' + h.dataset.part + '"]')); });
        } else if (groups[0]) { // simple table with a single body
          var b = groups[0];
          Array.prototype.slice.call(b.rows).sort(cmp).forEach(function (r) { b.appendChild(r); });
        }
      });
    });
  });
  // Deadlines: label and colour by days from today (in the viewer's time zone)
  var now = new Date(); now.setHours(0, 0, 0, 0);
  function iso(d) { return d.getFullYear() + '-' + ('0' + (d.getMonth() + 1)).slice(-2) + '-' + ('0' + d.getDate()).slice(-2); }  // the viewer's date
  function days(day) {
    if (!day) return NaN;
    var p = String(day).split('-'); return Math.round((new Date(+p[0], p[1] - 1, +p[2]) - now) / 864e5);
  }
  document.querySelectorAll('.due[data-date]').forEach(function (el) {
    var n = days(el.dataset.date), k = el.dataset.kind, when;
    if (n < 0) {  // passed since the last sync: counts as done
      var cell = el.closest('td.c-due');
      if (cell && el.dataset.deal && cell.querySelectorAll('.due').length === 1) {
        el.className = 'due details'; el.removeAttribute('data-date'); el.textContent = el.dataset.final || 'Details';
      var fl = el.dataset.final && el.parentNode.querySelector('.due-final'); if (fl) fl.remove();  // now shown above
      } else el.remove();
      return;
    }
    if (n === 0) { el.classList.add('soon'); when = 'today'; }
    else if (n === 1) { el.classList.add('soon'); when = 'tomorrow'; }
    else if (n <= 7) { el.classList.add('soon'); when = 'in ' + n + ' days'; }
    else { el.classList.add('later'); return; }
    el.innerHTML = '<span class="due-k">' + k + '</span> ' + when;
  });
  function due(day) { return days(day) >= 0; }  // passed dates count as done; upcoming ones always show
  var naBrands = 0, naItems = 0;
  document.querySelectorAll('#needs tbody.na-brand').forEach(function (b) {
    var n = 0;
    b.querySelectorAll('tr.na-item').forEach(function (tr) { var ok = due(tr.dataset.date); tr.hidden = !ok; if (ok) n++; });
    b.hidden = n === 0;
    naItems += n;
    if (n) { naBrands++; b.querySelector('.na-n').textContent = n + (n === 1 ? ' item' : ' items'); }
  });
  var naEmpty = document.querySelector('#needs .na-empty-body'); if (naEmpty) naEmpty.hidden = naBrands > 0;
  var naCount = document.getElementById('na-count'); if (naCount) naCount.textContent = naItems;

  // Week calendar (Sunday to Saturday), like Google Calendar's week view
  (function () {
    var root = document.querySelector('.cal'); if (!root) return;
    var events = [];
    try { events = JSON.parse(document.getElementById('cal-json').textContent || '[]'); } catch (e) {}
    var byDay = {};
    events.filter(function (ev) { return due(ev.date); }).forEach(function (ev) { (byDay[ev.date] = byDay[ev.date] || []).push(ev); });
    var MONTHS = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
    var DAYS = ['Sun','Mon','Tue','Wed','Thu','Fri','Sat'];
    function addDays(d, n) { var x = new Date(d); x.setDate(x.getDate() + n); return x; }
    var today = new Date(); today.setHours(0, 0, 0, 0);
    var thisWeek = addDays(today, -today.getDay());
    var start = thisWeek, calHead = document.getElementById('cal-h');
    // Nothing coming up: Needs action already says so. Nothing this week: open on the next busy one.
    var next = Object.keys(byDay).sort()[0];
    if (!next) { root.hidden = true; if (calHead) calHead.hidden = true; return; }
    if (next > iso(addDays(thisWeek, 6))) {
      start = addDays(now, days(next)); start = addDays(start, -start.getDay());
      if (calHead) calHead.textContent = 'Coming up';
    }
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
        var col = mk('div', 'cal-day' + (evs.length ? '' : ' is-empty') + (key === iso(today) ? ' is-today' : '') + (day < today ? ' is-past' : '')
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
      grid.classList.toggle('week-empty', !grid.querySelector('.cal-ev'));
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
  function subtitle(id) { var d = data[id]; pop.querySelector('.pop-sub').textContent = [d.deal, mine(id).status || d.status, d.type].filter(Boolean).join(' · '); }
  function openDeal(id) {
    var d = data[id]; if (!d || !pop) return;
    pop.querySelector('#pop-title').textContent = d.brand;
    subtitle(id);
    var body = pop.querySelector('.pop-body'); body.textContent = '';
    if (d.items && d.items.length) {
      body.appendChild(el('h4', null, 'Requested deliverables'));
      var ul = el('ul', 'pop-items');
      d.items.forEach(function (it) {
        var li = el('li'); li.appendChild(el('div', 'pi-name', it.item || 'Deliverable'));
        var meta = el('div', 'pi-meta');
        if (it.draft_due) meta.appendChild(el('span', 'kind draft', (it.draft_done ? '✓ Draft sent · due ' : 'Draft ') + it.draft_due));
        else if (it.draft_done) meta.appendChild(el('span', 'kind draft', '✓ Draft sent'));
        if (it.post_due) meta.appendChild(el('span', 'kind post', (it.posted ? '✓ Posted ' + it.posted + ' · due ' : it.post_done ? '✓ Posted · due ' : 'Post ') + it.post_due));
        else if (it.post_done) meta.appendChild(el('span', 'kind post', '✓ Posted' + (it.posted ? ' ' + it.posted : '')));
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
    row(dl, 'Next step', d.next); rows(dl, 'Still open', d.questions);
    d.terms.forEach(function (t) { row(dl, t[0], t[1]); });
    rows(dl, 'Documents', d.docs.map(function (x) {
      var a = el('a', null, x[0]); a.href = x[1]; a.target = '_blank'; a.rel = 'noopener noreferrer';
      var s = el('span'); s.appendChild(a); s.appendChild(el('span', 'pm-date', ' ' + x[2])); return s;
    }));
    row(dl, 'Agency', d.agency); row(dl, 'Contact', d.contact); row(dl, 'Summary', d.summary);
    row(dl, 'From the emails', d.sources);
    if (d.flag) row(dl, d.flag, d.flagwhy);
    body.appendChild(dl);
    if (d.emails.length) body.appendChild(emailList(d.emails));
    if (d.others && d.others.length) body.appendChild(otherDeals(d));
    if (RD && RD.brands[id] !== undefined) body.appendChild(reelBlock(id));
    if (d.editable) body.appendChild(payBlock(id, d));
    var a = el('a', 'pop-link', 'Open the email thread'); a.href = d.gmail; a.target = '_blank'; a.rel = 'noopener';
    body.appendChild(a);
    if (!pop.open) { if (pop.showModal) pop.showModal(); else pop.setAttribute('open', ''); }
    pop.scrollTop = 0; body.scrollTop = 0;
  }
  // Several lines (text or links) under one label
  function rows(dl, k, list) {
    if (!list.length) return;
    var dd = el('dd'); list.forEach(function (x) { dd.appendChild(typeof x === 'string' ? el('div', null, x) : el('div').appendChild(x).parentNode); });
    dl.appendChild(el('dt', null, k)); dl.appendChild(dd);
  }
  // What each email said, newest first; closed until it is opened
  function emailList(list) {
    var box = el('details', 'pop-mails'), ol = el('ol');
    box.appendChild(el('summary', null, 'Email by email (' + list.length + ')'));
    list.forEach(function (m) {
      var li = el('li'), top = el('div', 'pm-top');
      top.appendChild(el('span', 'pm-from', m.from)); top.appendChild(el('span', 'pm-date', m.date)); li.appendChild(top);
      if (m.text) li.appendChild(el('p', null, m.text));
      m.more.forEach(function (s) { li.appendChild(el('blockquote', null, s)); });
      if (m.files.length) li.appendChild(el('p', 'pm-files', 'Attached: ' + m.files.join(', ')));
      ol.appendChild(li);
    });
    box.appendChild(ol); return box;
  }
  // The brand's other deals: ones on this page open here, the rest open on their own page
  function otherDeals(d) {
    var MAX = 6, box = el('div', 'pop-others'), list = el('div');
    box.appendChild(el('h4', null, 'Other deals with ' + d.brand + ' (' + d.others.length + ')'));
    function add(o) {
      var x = el(data[o.id] ? 'button' : 'a', 'po-row');
      if (data[o.id]) { x.type = 'button'; x.dataset.deal = o.id; }
      else x.href = (o.page ? 'unanswered.html' : './') + '#deal=' + encodeURIComponent(o.id);
      x.appendChild(el('span', 'po-name', o.name)); x.appendChild(el('span', 'po-st', o.status)); x.appendChild(el('span', 'po-pay', o.pay));
      list.appendChild(x);
    }
    d.others.slice(0, MAX).forEach(add); box.appendChild(list);
    if (d.others.length > MAX) {
      var m = el('button', 'po-more', 'Show ' + (d.others.length - MAX) + ' more'); m.type = 'button';
      m.addEventListener('click', function () { d.others.slice(MAX).forEach(add); m.remove(); });
      box.appendChild(m);
    }
    return box;
  }
  document.addEventListener('click', function (e) {
    var b = e.target.closest && e.target.closest('[data-deal]');
    // a tap anywhere on a deal row opens it (not on links, buttons or a brand group's header row)
    if (!b && e.target.closest && !e.target.closest('a, button, input, select, thead, tr.group-head, #pay-list')) {
      var tr = e.target.closest('table.deals tr');
      if (tr && tr.dataset.open) { openDeal(tr.dataset.open); return; }  // Unanswered rows have no button of their own
      if (tr) b = tr.querySelector('[data-deal]');
    }
    if (b) {
      e.preventDefault(); openDeal(b.dataset.deal);
      if (b.dataset.focus === 'pay') { var f = pop.querySelector('.pay-edit'); if (f) { f.scrollIntoView({ block: 'start' }); var s = f.querySelector('select'); if (s) s.focus(); } }
    }
  });

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && e.target.matches && e.target.matches('tr[data-open]')) { e.preventDefault(); openDeal(e.target.dataset.open); }
  });

  // ---------- Payment and status: shown in the pop-up, saved encrypted to the repo ----------
  var PAY = __PAY_JSON__, PAYLABEL = __PAYLABEL_JSON__, TONE = __TONE_JSON__;
  // With a shared store (built into the locked page), anyone who can unlock the page can save.
  // Otherwise each device pastes its own GitHub token (the older way).
  var STORE = {}; try { STORE = JSON.parse(document.getElementById('edit-store').textContent) || {}; } catch (e) {}
  var SHARED = !!(STORE.token && STORE.repo);
  var API = SHARED ? 'https://api.github.com/repos/' + STORE.repo + '/contents/edits.enc'
                   : 'https://api.github.com/repos/coltenmorris/sponsor-tracker/contents/docs/edits.enc';
  var LATER = SHARED ? '__CATCH_UP__' : 'in about two minutes';
  var LIVE = null;  // the latest saved changes per deal, read when the page opens
  var LIVE_ALL = null;
  var SOURCE = { you: 'Set by you', emails: 'From the emails', guess: 'Guessed from the pay notes' };
  function mine(id) { return LIVE ? LIVE[id] || {} : data[id].edit; }  // what you changed on a deal
  function payNow(id) { var st = mine(id).payment_status; return st ? [st, 'you'] : data[id].payauto; }
  function fromB64(s) { return Uint8Array.from(atob(s), function (c) { return c.charCodeAt(0); }); }
  function toB64(u) { var s = ''; for (var i = 0; i < u.length; i++) s += String.fromCharCode(u[i]); return btoa(s); }
  function pageKey() {
    var k = null; try { k = localStorage.getItem('deals-key') || sessionStorage.getItem('deals-key'); } catch (e) {}
    if (!k) return Promise.reject(new Error('Unlock the page again (the password is not saved in this tab).'));
    return crypto.subtle.importKey('raw', fromB64(k), 'AES-GCM', false, ['encrypt', 'decrypt']);
  }
  function seal(obj) {
    var iv = crypto.getRandomValues(new Uint8Array(12));
    return pageKey().then(function (k) { return crypto.subtle.encrypt({ name: 'AES-GCM', iv: iv }, k, new TextEncoder().encode(JSON.stringify(obj))); })
      .then(function (ct) { return JSON.stringify({ v: 1, iv: toB64(iv), ct: toB64(new Uint8Array(ct)) }); });
  }
  function unseal(text) {
    var d = JSON.parse(text);
    return pageKey().then(function (k) { return crypto.subtle.decrypt({ name: 'AES-GCM', iv: fromB64(d.iv) }, k, fromB64(d.ct)); })
      .then(function (b) { return JSON.parse(new TextDecoder().decode(b)); },
            function () { throw new Error('Your saved changes were made with a different password, so they were not touched.'); });
  }
  function gh(token, opts) {
    opts = opts || {}; opts.headers = { Authorization: 'Bearer ' + token, Accept: 'application/vnd.github+json' }; opts.cache = 'no-store';
    return fetch(API + (opts.method ? '' : (SHARED ? '?t=' : '?ref=main&t=') + Date.now()), opts)
      .catch(function () { throw new Error('Could not reach GitHub. Check your connection and try again.'); });
  }
  function loadEdits(token) {
    return gh(token).then(function (r) {
      if (r.status === 404 && SHARED) return seedEdits();
      if (r.status === 404) return { sha: null, edits: { deals: {} } };
      if (r.status === 401 || r.status === 403) throw new Error(SHARED ? 'Saving is not set up right (the shared token was refused). Ask the site owner to check EDITS_TOKEN.'
                                                                    : 'GitHub did not accept the token. Check it can read and write this repo\\'s contents.');
      if (!r.ok) throw new Error('GitHub answered ' + r.status + '. Try again in a minute.');
      return r.json().catch(function () { throw new Error('GitHub\\'s answer could not be read. Try again in a minute.'); }).then(function (j) {
        return unseal(new TextDecoder().decode(fromB64(j.content.replace(/\\s/g, '')))).then(function (e) {
          if (!e.deals) e.deals = {}; return { sha: j.sha, edits: e };
        });
      });
    });
  }
  // First save to the shared store: start from any changes saved the older way (published next to this page)
  function seedEdits() {
    return fetch('edits.enc?t=' + Date.now(), { cache: 'no-store' }).then(function (r) {
      if (!r.ok) return { sha: null, edits: { deals: {} } };
      return r.text().then(unseal).then(function (e) { if (!e.deals) e.deals = {}; return { sha: null, edits: e }; });
    }, function () { return { sha: null, edits: { deals: {} } }; });
  }
  function saveEdit(token, id, change) {
    return saveWith(token, function (e) { if (change) e.deals[id] = change; else delete e.deals[id]; });
  }
  // Read the latest saved changes, apply one change, write them back (retrying if someone saved meanwhile)
  function saveWith(token, mutate, tries) {
    return loadEdits(token).then(function (st) {
      mutate(st.edits); LIVE_ALL = st.edits;
      return seal(st.edits).then(function (txt) {
        var body = { message: 'Update deal edits', content: btoa(txt) };
        if (!SHARED) body.branch = 'main';
        if (st.sha) body.sha = st.sha;
        return gh(token, { method: 'PUT', body: JSON.stringify(body) });
      });
    }).then(function (r) {
      if (r.ok) return;
      if ((r.status === 409 || r.status === 422) && (tries || 0) < 2) return saveWith(token, mutate, (tries || 0) + 1);
      if (r.status === 401 || r.status === 403 || r.status === 404) throw new Error(SHARED ? 'Saving is not set up right (the shared token was refused). Ask the site owner to check EDITS_TOKEN.'
                                                                                          : 'GitHub did not accept the token. It needs Contents: Read and write on sponsor-tracker.');
      throw new Error('GitHub answered ' + r.status + '. Try again in a minute.');
    });
  }
  function token() { if (SHARED) return STORE.token; try { return localStorage.getItem('gh-token') || ''; } catch (e) { return ''; } }
  function field(label, input) { var l = el('label', 'pe-f'); l.appendChild(el('span', null, label)); l.appendChild(input); return l; }
  function select(opts, val) {
    var s = el('select'); opts.forEach(function (o) { var x = el('option', null, o[1]); x.value = o[0]; if (o[0] === (val || '')) x.selected = true; s.appendChild(x); }); return s;
  }
  function paintCells(id) {
    var pay = data[id] ? payNow(id) : ['', ''];
    if (pay[0]) document.querySelectorAll('.paybtn[data-deal="' + id + '"]').forEach(function (b) {
      var pill = b.querySelector('.pill'), dot = b.querySelector('.by-you');
      pill.className = 'pill ' + (TONE[pay[0]] || 'info'); pill.textContent = PAYLABEL[pay[0]] || pay[0];
      b.title = SOURCE[pay[1]] + '. Tap to change.';
      if (pay[1] !== 'you') { if (dot) dot.remove(); }
      else if (!dot) { dot = el('span', 'by-you', ' ●'); dot.setAttribute('aria-label', 'set by you'); b.appendChild(dot); }
    });
  }
  function payBlock(id, d) {
    var box = el('section', 'pay-edit'), ed = mine(id), pay = payNow(id);
    box.appendChild(el('h4', null, 'Payment'));
    var now = el('p', 'pe-now');
    now.appendChild(el('span', 'pill ' + (TONE[pay[0]] || 'mute'), PAYLABEL[pay[0]] || 'Not tracked'));
    now.appendChild(el('span', 'pe-src', SOURCE[pay[1]] || ''));
    box.appendChild(now);
    var facts = el('dl', 'pop-dl');
    row(facts, 'Invoiced', d.invoiced); row(facts, 'Paid', ed.paid_date ? niceDate(ed.paid_date) : d.edit.paid_date ? '' : d.paid);
    if (ed.note) row(facts, 'Your note', ed.note);
    if (facts.childNodes.length) box.appendChild(facts);
    if (d.payhist && d.payhist.length) {
      var ol = el('ol', 'pe-hist');
      d.payhist.forEach(function (h) { var li = el('li'); li.appendChild(el('span', 'pe-d', h.date || '')); li.appendChild(el('span', null, h.event)); ol.appendChild(li); });
      box.appendChild(el('h5', null, 'Invoice and payment history')); box.appendChild(ol);
    }
    var form = el('form', 'pe-form');
    var auto = 'Automatic' + (d.payauto[0] ? ' (' + PAYLABEL[d.payauto[0]].toLowerCase() + ')' : '');
    var payS = select([['', auto]].concat(PAY.map(function (k) { return [k, PAYLABEL[k]]; })), ed.payment_status);
    var stS = select([['', 'Automatic (from the emails)'], ['In progress', 'In progress'], ['Completed', 'Completed'], ['Declined', 'Declined']], ed.status);
    var paidI = el('input'); paidI.type = 'date'; paidI.value = ed.paid_date || '';
    var amtI = el('input'); amtI.type = 'number'; amtI.min = '0'; amtI.step = '0.01'; amtI.placeholder = d.amount ? 'of ' + d.amount : ''; amtI.value = ed.amount_paid || '';
    var noteI = el('input'); noteI.type = 'text'; noteI.maxLength = 200; noteI.value = ed.note || ''; noteI.placeholder = 'e.g. paid by PayPal';
    var paidF = field('Paid on', paidI), amtF = field('Amount received', amtI);
    function sync() { var v = payS.value; paidF.hidden = !(v === 'Paid' || v === 'Partly paid'); amtF.hidden = v !== 'Partly paid';
      if (v === 'Paid' && !paidI.value) paidI.value = iso(new Date()); }
    payS.addEventListener('change', sync);
    form.appendChild(field('Payment', payS)); form.appendChild(paidF); form.appendChild(amtF);
    form.appendChild(field('Deal status', stS)); form.appendChild(field('Note', noteI));
    var tokI = null;
    if (!token()) {
      var tk = el('div', 'pe-token');
      tk.appendChild(el('p', null, 'To save changes from this device, paste a GitHub token once. Create one at github.com/settings/personal-access-tokens/new: Only select repositories, sponsor-tracker; Permissions, Contents: Read and write. It is kept only on this device.'));
      tokI = el('input'); tokI.type = 'password'; tokI.autocomplete = 'off'; tk.appendChild(field('GitHub token', tokI));
      form.appendChild(tk);
    }
    var btns = el('div', 'pe-btns');
    var save = el('button', 'pe-save', 'Save'); save.type = 'submit'; btns.appendChild(save);
    if (Object.keys(ed).length) { var clr = el('button', 'pe-clear', 'Use automatic'); clr.type = 'button'; btns.appendChild(clr); }
    var msg = el('p', 'pe-msg'); msg.setAttribute('role', 'status');
    form.appendChild(btns); form.appendChild(msg); sync();
    function go(change) {
      var t = tokI ? tokI.value.trim() : token();
      if (!t) { msg.textContent = 'Paste a GitHub token first.'; return; }
      msg.textContent = 'Saving…'; save.disabled = true;
      saveEdit(t, id, change).then(function () {
        if (tokI) try { localStorage.setItem('gh-token', t); } catch (e) {}
        LIVE = LIVE_ALL.deals; paintCells(id); subtitle(id);
        var fresh = payBlock(id, d); box.replaceWith(fresh); fresh.querySelector('.pe-save').focus();
        fresh.querySelector('.pe-msg').textContent = (SHARED ? 'Saved for everyone' : 'Saved') + '. Totals and tables catch up ' + LATER + '.';
      }, function (err) { msg.textContent = err.message; save.disabled = false; });
    }
    form.addEventListener('submit', function (e) {
      e.preventDefault();
      var c = { at: new Date().toISOString() };
      if (payS.value) c.payment_status = payS.value;
      if (stS.value) c.status = stS.value;
      if (!paidF.hidden && paidI.value) c.paid_date = paidI.value;
      if (!amtF.hidden && amtI.value) c.amount_paid = parseFloat(amtI.value);
      if (noteI.value.trim()) c.note = noteI.value.trim();
      go(Object.keys(c).length > 1 ? c : null);
    });
    if (clr) clr.addEventListener('click', function () { go(null); });
    box.appendChild(form);
    return box;
  }
  // ---------- Payments added by hand (Money section) ----------
  var PD = null; try { PD = JSON.parse(document.getElementById('pay-data').textContent); } catch (e) {}
  var payList = document.getElementById('pay-list'), payForm = document.getElementById('pay-form'), payAdd = document.getElementById('pay-add');
  var NAMES = {};
  if (PD) { (PD.groups || []).forEach(function (g) { g[1].forEach(function (o) { NAMES[o.id] = o.label; }); });
            Object.keys(PD.names || {}).forEach(function (k) { if (!NAMES[k]) NAMES[k] = PD.names[k]; }); }
  function usd(n) { return '$' + Number(n).toLocaleString('en-US', { minimumFractionDigits: n % 1 ? 2 : 0, maximumFractionDigits: 2 }); }
  function niceDate(d) {
    var x = new Date(d + 'T12:00:00'); if (isNaN(x)) return d;
    var o = { month: 'short', day: 'numeric' }; if (x.getFullYear() !== new Date().getFullYear()) o.year = 'numeric';
    return x.toLocaleDateString('en-US', o);
  }
  function renderPayments() {
    if (!payList || !PD) return;
    payList.textContent = '';
    var ps = (PD.payments || []).filter(function (x) { return x && x.amount > 0 && x.date; })
      .sort(function (a, b) { return a.date < b.date ? 1 : a.date > b.date ? -1 : 0; });
    if (!ps.length) { payList.appendChild(el('p', 'hint', 'None yet. Add one when money comes in, for a deal or anything else.')); return; }
    var wrap = el('div', 'table-wrap'), t = el('table', 'deals compact money-owed pay-added');
    var hr = el('tr'); ['Date', 'From', 'Amount', ''].forEach(function (h, i) { var th = el('th', i === 2 ? 'num' : null, h); th.scope = 'col'; hr.appendChild(th); });
    var thead = el('thead'); thead.appendChild(hr); t.appendChild(thead);
    var tb = el('tbody');
    ps.forEach(function (x) {
      var tr = el('tr');
      tr.appendChild(el('td', 'pe-d', niceDate(x.date)));
      var from = x.deal ? (NAMES[x.deal] || 'A deal no longer listed') : (x.from || 'Not linked to a deal');
      var th = el('th', 'mo-brand', from); th.scope = 'row';
      if (x.note) th.appendChild(el('span', 'mo-deal', x.note));
      tr.appendChild(th);
      tr.appendChild(el('td', 'num', usd(x.amount)));
      var td = el('td'), rm = el('button', 'pe-clear pl-rm', 'Remove'); rm.type = 'button';
      rm.setAttribute('aria-label', 'Remove the ' + usd(x.amount) + ' payment from ' + from);
      rm.addEventListener('click', function () {
        if (!confirm('Remove the ' + usd(x.amount) + ' payment from ' + from + '?')) return;
        var t0 = token(); if (!t0) { openPayForm(); return; }
        rm.disabled = true; rm.textContent = 'Removing…';
        saveWith(t0, function (e) { e.payments = (e.payments || []).filter(function (y) { return y.id !== x.id; }); })
          .then(function () { PD.payments = LIVE_ALL.payments || []; renderPayments(); flash('Removed. Totals catch up ' + LATER + '.'); },
                function (err) { rm.disabled = false; rm.textContent = 'Remove'; flash(err.message); });
      });
      td.appendChild(rm); tr.appendChild(td); tb.appendChild(tr);
    });
    t.appendChild(tb); wrap.appendChild(t); payList.appendChild(wrap);
  }
  function flash(text) { var m = document.getElementById('pl-msg'); if (!m) { m = el('p', 'pe-msg'); m.id = 'pl-msg'; m.setAttribute('role', 'status'); payList.parentNode.insertBefore(m, payList); } m.textContent = text; }
  function openPayForm() {
    if (!payForm || !PD) return;
    if (!payForm.hidden) { payForm.hidden = true; payAdd.setAttribute('aria-expanded', 'false'); return; }
    payForm.textContent = ''; payForm.hidden = false; payAdd.setAttribute('aria-expanded', 'true');
    var f = el('form', 'pe-form');
    var dealS = el('select'), first = el('option', null, 'Choose a deal'); first.value = ''; dealS.appendChild(first);
    (PD.groups || []).forEach(function (g) {
      if (!g[1].length) return;
      var og = el('optgroup'); og.label = g[0];
      g[1].forEach(function (o) { var x = el('option', null, o.label + (o.amount ? ' (' + usd(o.amount) + ')' : '')); x.value = o.id; og.appendChild(x); });
      dealS.appendChild(og);
    });
    var none = el('option', null, 'Not linked to a deal'); none.value = '-'; dealS.appendChild(none);
    var fromI = el('input'); fromI.type = 'text'; fromI.maxLength = 80; fromI.placeholder = 'e.g. a brand, or TikTok Creator Fund';
    var amtI = el('input'); amtI.type = 'number'; amtI.min = '0.01'; amtI.step = '0.01'; amtI.required = true; amtI.inputMode = 'decimal';
    var dateI = el('input'); dateI.type = 'date'; dateI.required = true; dateI.value = iso(new Date());
    var noteI = el('input'); noteI.type = 'text'; noteI.maxLength = 200; noteI.placeholder = 'e.g. PayPal, first half';
    var dealF = field('Deal', dealS), fromF = field('From', fromI); fromF.hidden = true;
    dealS.required = true;
    dealS.addEventListener('change', function () {
      fromF.hidden = dealS.value !== '-';
      var o = null; (PD.groups || []).forEach(function (g) { g[1].forEach(function (x) { if (x.id === dealS.value) o = x; }); });
      if (o && o.amount && !amtI.value) {
        var got = (PD.payments || []).filter(function (p) { return p.deal === o.id; }).reduce(function (a, p) { return a + p.amount; }, 0);
        if (got < o.amount * 0.95 - 0.5) amtI.value = o.amount - got;  // closer than that is the payment service's fee
      }
    });
    dealF.classList.add('pe-wide');
    f.appendChild(dealF); f.appendChild(fromF); f.appendChild(field('Amount received (USD)', amtI)); f.appendChild(field('Date received', dateI));
    var noteF = field('Note', noteI); f.appendChild(noteF);
    var tokI = null;
    if (!token()) {
      var tk = el('div', 'pe-token');
      tk.appendChild(el('p', null, 'To save from this device, paste a GitHub token once (Contents: Read and write on sponsor-tracker). It is kept only on this device.'));
      tokI = el('input'); tokI.type = 'password'; tokI.autocomplete = 'off'; tk.appendChild(field('GitHub token', tokI)); f.appendChild(tk);
    }
    var btns = el('div', 'pe-btns'), save = el('button', 'pe-save', 'Save payment'); save.type = 'submit'; btns.appendChild(save);
    var cancel = el('button', 'pe-clear', 'Cancel'); cancel.type = 'button'; btns.appendChild(cancel);
    var msg = el('p', 'pe-msg'); msg.setAttribute('role', 'status');
    f.appendChild(btns); f.appendChild(msg);
    cancel.addEventListener('click', function () { payForm.hidden = true; payAdd.setAttribute('aria-expanded', 'false'); payAdd.focus(); });
    f.addEventListener('submit', function (e) {
      e.preventDefault();
      var amt = parseFloat(amtI.value);
      if (!dealS.value) { msg.textContent = 'Choose a deal, or Not linked to a deal.'; return; }
      if (!(amt > 0)) { msg.textContent = 'Enter the amount received.'; return; }
      var t = tokI ? tokI.value.trim() : token();
      if (!t) { msg.textContent = 'Paste a GitHub token first.'; return; }
      var pay = { id: Date.now().toString(36) + Math.random().toString(36).slice(2, 6), amount: Math.round(amt * 100) / 100,
                  date: dateI.value, note: noteI.value.trim(), at: new Date().toISOString() };
      if (dealS.value === '-') pay.from = fromI.value.trim(); else pay.deal = dealS.value;
      msg.textContent = 'Saving…'; save.disabled = true;
      saveWith(t, function (ed) { if (!Array.isArray(ed.payments)) ed.payments = []; ed.payments.push(pay); }).then(function () {
        if (tokI) try { localStorage.setItem('gh-token', t); } catch (x) {}
        PD.payments = LIVE_ALL.payments || []; renderPayments();
        payForm.hidden = true; payAdd.setAttribute('aria-expanded', 'false');
        flash('Saved ' + usd(pay.amount) + '. Totals and the deal status catch up ' + LATER + '.');
      }, function (err) { msg.textContent = err.message; }).then(function () { save.disabled = false; });
    });
    payForm.appendChild(f); dealS.focus();
  }
  if (payAdd) payAdd.addEventListener('click', openPayForm);
  renderPayments();

  // ---------- Instagram reels: confirm which are ads, and which deal each belongs to ----------
  var RD = null; try { RD = JSON.parse(document.getElementById('reel-data').textContent); } catch (e) {}
  var reelBox = document.getElementById('reels-box');
  function reelInfo(rid) {
    var a = (RD.reels || {})[rid] || {}, b = RD.links[rid] || {};
    return { id: rid, date: a.date || b.date || '', title: a.title || b.title || 'Reel', link: a.link || b.link || '', views: a.views, brand: a.brand || b.brand || '' };
  }
  function reelFacts(x) {
    return [x.date ? 'Posted ' + niceDate(x.date) : '', typeof x.views === 'number' ? x.views.toLocaleString('en-US') + ' views' : ''].filter(Boolean).join(' · ');
  }
  function reelTitle(x) {
    var a = el(x.link ? 'a' : 'span', 'rl-t', x.title); if (x.link) { a.href = x.link; a.target = '_blank'; a.rel = 'noopener'; } return a;
  }
  // change: { ad, deal } to save a choice, or null to forget it
  function saveReel(rid, change) {
    var t = token();
    if (!t) return Promise.reject(new Error('To save from this device, first open any deal and save a change there with your GitHub token.'));
    var x = reelInfo(rid), rec = change && { ad: change.ad, deal: change.deal || '', brand: x.brand || RD.brands[change.deal] || '',
      date: x.date, title: x.title, link: x.link, at: new Date().toISOString() };
    return saveWith(t, function (e) {
      if (!e.reels || typeof e.reels !== 'object' || Array.isArray(e.reels)) e.reels = {};
      if (rec) e.reels[rid] = rec; else delete e.reels[rid];
    }).then(function () { RD.links = LIVE_ALL.reels || {}; renderReels(); });
  }
  function reelMsg(text, undo) {
    var m = document.getElementById('reels-msg'); m.textContent = text; reelBox.hidden = false;
    if (undo) { var b = el('button', 'pe-clear rl-undo', 'Undo'); b.type = 'button';
      b.addEventListener('click', function () { b.disabled = true; saveReel(undo, null).then(function () { reelMsg('Undone.'); }, function (e) { reelMsg(e.message); }); });
      m.appendChild(b); }
  }
  function renderReels() {
    if (!RD || !reelBox) return;
    var list = document.getElementById('reels-list'), todo = RD.suggest.filter(function (s) { return !RD.links[s.id]; });
    list.textContent = ''; document.getElementById('reels-n').textContent = todo.length;
    reelBox.hidden = !todo.length && !document.getElementById('reels-msg').textContent;
    todo.forEach(function (s) {
      var x = reelInfo(s.id), f = el('form', 'rl-row'), info = el('div', 'rl-i');
      info.appendChild(reelTitle(x)); info.appendChild(el('span', 'rl-m', reelFacts(x))); info.appendChild(el('span', 'rl-m', s.why));
      var pick = el('select'), first = el('option', null, 'Choose a deal'); first.value = ''; pick.appendChild(first);
      ((PD && PD.groups) || []).forEach(function (g) {
        if (!g[1].length) return;
        var og = el('optgroup'); og.label = g[0];
        g[1].forEach(function (o) { var op = el('option', null, o.label); op.value = o.id; og.appendChild(op); });
        pick.appendChild(og);
      });
      var none = el('option', null, 'An ad, but not for a deal here'); none.value = '-'; pick.appendChild(none);
      pick.value = s.deal; if (pick.selectedIndex < 0) pick.value = ''; pick.required = true;
      pick.setAttribute('aria-label', 'Deal for ' + x.title);
      var yes = el('button', 'pe-save', 'Confirm'), no = el('button', 'pe-clear', 'Not an ad'); yes.type = 'submit'; no.type = 'button';
      var btns = el('div', 'rl-b'); btns.appendChild(yes); btns.appendChild(no);
      f.appendChild(info); f.appendChild(pick); f.appendChild(btns);
      function go(change, done) {
        yes.disabled = no.disabled = true; reelMsg('Saving…');
        saveReel(s.id, change).then(function () { reelMsg(done, s.id); }, function (e) { yes.disabled = no.disabled = false; reelMsg(e.message); });
      }
      f.addEventListener('submit', function (e) {
        e.preventDefault(); if (!pick.value) return;
        go({ ad: true, deal: pick.value === '-' ? '' : pick.value }, 'Saved. The deal catches up ' + LATER + ', then Analytics.');
      });
      no.addEventListener('click', function () { go({ ad: false }, 'Marked as not an ad.'); });
      list.appendChild(f);
    });
  }
  // In a deal's pop-up: the reels linked to it, and a way to link another one
  function reelBlock(id) {
    var box = el('section', 'pop-reels'); box.appendChild(el('h4', null, 'Posted reels'));
    var mine = Object.keys(RD.links).filter(function (k) { return RD.links[k] && RD.links[k].ad && RD.links[k].deal === id; }).map(reelInfo)
      .sort(function (a, b) { return a.date < b.date ? -1 : 1; });
    var msg = el('p', 'pe-msg'); msg.setAttribute('role', 'status');
    function act(btn, rid, change) {
      btn.disabled = true; msg.textContent = 'Saving…';
      saveReel(rid, change).then(function () { var n = reelBlock(id); box.replaceWith(n); n.querySelector('.pe-msg').textContent = 'Saved. The deal catches up ' + LATER + '.'; },
        function (e) { btn.disabled = false; msg.textContent = e.message; });
    }
    mine.forEach(function (x) {
      var r = el('div', 'rl-row linked'), info = el('div', 'rl-i'); info.appendChild(reelTitle(x)); info.appendChild(el('span', 'rl-m', reelFacts(x)));
      var rm = el('button', 'pe-clear pl-rm', 'Unlink'); rm.type = 'button'; rm.setAttribute('aria-label', 'Unlink ' + x.title);
      rm.addEventListener('click', function () { act(rm, x.id, null); });
      r.appendChild(info); r.appendChild(rm); box.appendChild(r);
    });
    var free = Object.keys(RD.reels || {}).filter(function (k) { var l = RD.links[k]; return !(l && l.deal && RD.brands[l.deal] !== undefined); }).map(reelInfo)
      .sort(function (a, b) { return a.date < b.date ? 1 : -1; });
    if (!mine.length) box.appendChild(el('p', 'rl-m', 'No reel linked yet.'));
    if (free.length) {
      var f = el('form', 'rl-add'), s = select([['', mine.length ? 'Link another reel' : 'Link a reel']].concat(free.map(function (x) { return [x.id, niceDate(x.date) + ': ' + x.title]; })), '');
      s.setAttribute('aria-label', 'Reel to link'); s.required = true;
      var b = el('button', 'pe-clear', 'Link'); b.type = 'submit'; f.appendChild(s); f.appendChild(b);
      f.addEventListener('submit', function (e) { e.preventDefault(); if (s.value) act(b, s.value, { ad: true, deal: id }); });
      box.appendChild(f);
    }
    box.appendChild(msg);
    return box;
  }
  renderReels();

  // Show changes saved since this page was built (by anyone), so nobody edits an old copy
  if (SHARED) loadEdits(token()).then(function (st) {
    LIVE = st.edits.deals || {}; LIVE_ALL = st.edits;
    if (RD && st.edits.reels) { RD.links = st.edits.reels; renderReels(); }
    if (PD && Array.isArray(st.edits.payments)) { PD.payments = st.edits.payments.slice(); renderPayments(); }
    Object.keys(data).forEach(function (id) { if (LIVE[id] || data[id].edit.payment_status) paintCells(id); });
  }, function () {});
  if (pop) {
    pop.querySelector('.pop-x').addEventListener('click', function () { pop.close ? pop.close() : pop.removeAttribute('open'); });
    pop.addEventListener('click', function (e) { if (e.target === pop) pop.close(); });  // click outside
  }

  // Brands with several deals: click the header row to show or hide the deals
  function sayOpen(body) {
    var btn = body.querySelector('.grp-btn');
    if (btn) btn.setAttribute('aria-expanded', String(body.classList.contains('filter-open') || !body.classList.contains('collapsed')));
  }
  document.querySelectorAll('tr.group-head').forEach(function (head) {
    head.addEventListener('click', function (e) {
      var b = e.target.closest('a, button');
      if (b && !b.classList.contains('grp-btn')) return;
      head.parentElement.classList.toggle('collapsed'); sayOpen(head.parentElement);
    });
  });

  // Search box + section filter chips
  var q = document.getElementById('q'), chips = document.querySelectorAll('.chip[data-section]');
  var actionOnly = false, dueChips = document.querySelectorAll('.chip[data-due]');
  var on = document.querySelector('.chip.on[data-section]');
  var section = on ? on.dataset.section : null;
  var payCat = 'all', payChips = document.querySelectorAll('.chip[data-pay]');
  var oldOpen = false;  // "Older than 90 days"
  function apply() {
    var term = (q.value || '').toLowerCase().trim(), catN = {};
    document.querySelectorAll('table.filterable').forEach(function (t) {
      var shown = 0, partN = {};
      Array.prototype.forEach.call(t.tBodies, function (b) {
        if (b.classList.contains('empty-body') || b.classList.contains('part')) return;
        var head = b.querySelector('.group-head');
        var brand = head ? head.cells[0].textContent.toLowerCase() : '';
        var inGroup = 0;
        Array.prototype.forEach.call(b.rows, function (r) {
          if (r.classList.contains('group-head')) return;
          var text = brand + ' ' + r.textContent.toLowerCase();
          var base = (!section || r.dataset.section === section) && (!term || text.indexOf(term) > -1);
          if (base && r.dataset.pay) catN[r.dataset.pay] = (catN[r.dataset.pay] || 0) + 1;
          var ok = base && (!actionOnly || due(r.dataset.next)) && (payCat === 'all' || r.dataset.pay === payCat);
          r.hidden = !ok; if (ok) { inGroup++; shown++; }
        });
        if (head) {
          var all = b.rows.length - 1, count = head.querySelector('.c-deliv');
          head.hidden = inGroup === 0;
          if (count) count.textContent = (inGroup < all ? inGroup + ' of ' : '') + all + ' deals';
        }
        b.hidden = inGroup === 0;
        b.classList.toggle('filter-open', !!(term || actionOnly));  // show matches inside collapsed groups
        sayOpen(b);
        partN[b.dataset.part] = (partN[b.dataset.part] || 0) + inGroup;
      });
      t.classList.toggle('show-old', oldOpen || !!term);  // a search looks through the folded ones too
      t.querySelectorAll('.part').forEach(function (h) {
        var n = partN[h.dataset.part] || 0, btn = h.querySelector('button');
        h.querySelector('.count').textContent = n;
        h.hidden = !n || (h.dataset.part === 'other' && !partN.known);  // "Other brands" only below the ones you know
        if (btn) btn.setAttribute('aria-expanded', String(oldOpen || !!term));
      });
      var empty = t.querySelector('.empty-row'); if (empty) {
        empty.hidden = shown > 0;
        var cell = empty.cells[0]; if (!cell.dataset.none) cell.dataset.none = cell.textContent;
        cell.textContent = term || actionOnly || payCat !== 'all' ? 'No matches.' : cell.dataset.none;
      }
    });
    // Finished deals are tucked away; a search that finds one opens them
    var fin = document.getElementById('finished-box');
    if (fin) {
      var hit = !!term && !!fin.querySelector('tbody.grp:not([hidden])');
      if (hit && !fin.open) { fin.open = true; fin.dataset.auto = '1'; }
      else if (!hit && fin.dataset.auto) { fin.open = false; delete fin.dataset.auto; }
    }
    document.querySelectorAll('[data-n]').forEach(function (s) { s.textContent = catN[s.dataset.n] || 0; });
  }
  q.addEventListener('input', apply);
  document.querySelectorAll('.part-btn').forEach(function (b) {
    b.closest('tr').addEventListener('click', function () { oldOpen = !oldOpen; apply(); });
  });
  dueChips.forEach(function (c) {
    c.addEventListener('click', function () {
      actionOnly = c.dataset.due === 'only';
      dueChips.forEach(function (x) { var on = x === c; x.classList.toggle('on', on); x.setAttribute('aria-pressed', String(on)); });
      apply();
    });
  });
  payChips.forEach(function (c) {
    c.addEventListener('click', function () {
      payCat = c.dataset.pay;
      payChips.forEach(function (x) { var on = x === c; x.classList.toggle('on', on); x.setAttribute('aria-pressed', String(on)); });
      apply();
    });
  });
  chips.forEach(function (c) {
    c.addEventListener('click', function () {
      chips.forEach(function (x) { x.classList.remove('on'); x.setAttribute('aria-pressed', 'false'); });
      c.classList.add('on'); c.setAttribute('aria-pressed', 'true'); section = c.dataset.section; apply();
    });
  });
  apply();
  var linked = /^#deal=(.+)$/.exec(location.hash);  // from another page's "Other deals"
  if (linked) { openDeal(decodeURIComponent(linked[1])); history.replaceState(null, '', location.pathname); }
})();
</script>"""
CATCH_UP = "within a few hours"  # how long a change saved on the page takes to reach the totals (rebuild.yml)
SCRIPT = (SCRIPT.replace("__CATCH_UP__", CATCH_UP).replace("__PAY_JSON__", json.dumps(PAY_STATUSES))
          .replace("__PAYLABEL_JSON__", json.dumps(PAY_LABEL)).replace("__TONE_JSON__", json.dumps(PAY_TONE)))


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


# One menu shared by every page on winterscopex.com, after the Home link (the homepage, these deal pages and the
# Instagram media kit and analytics pages). Keep it in sync with the other two sites.
SITE_MENU = (("deals", "/sponsor-tracker/", "Deals"),
             ("inbox", "/sponsor-tracker/unanswered.html", "Unanswered"),
             ("kit", "/winter-ig/", "Media kit"), ("analytics", "/winter-ig/analytics.html", "Analytics"))


def _page(title: str, active: str, counts: dict, last_sync: str, content: str,
          css_v: str = "0", js_v: str = "0", details: dict | None = None,
          words: tuple[str, str] = ("The", "Deals"), aside: str = "", lede: str = "",
          edit_store: dict | None = None) -> str:
    payload = _safe_json(details or {})
    store = (f'<script type="application/json" id="edit-store">{_safe_json(edit_store)}</script>\n'
             if edit_store else "")
    nav = "".join(
        f'<a href="{href}"{" class=on aria-current=page" if key == active else ""}>{label}'
        + (f' <span>{counts[key]}</span>' if key in counts else "") + "</a>"
        for key, href, label in SITE_MENU
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Partnership Tracker</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text x=%2250%22 y=%2254%22 text-anchor=%22middle%22 dominant-baseline=%22middle%22 font-size=%2280%22>❄️</text></svg>">
<link rel="preload" href="fonts/schibsted-grotesk-latin-700-normal.woff2" as="font" type="font/woff2" crossorigin>
<link rel="stylesheet" href="style.css?v={css_v}">
</head>
<body>
<div class="thermal" aria-hidden="true"><i></i><i></i><i></i></div>
<header class="site">
  <div class="wrap">
    <a class="brand" href="/" title="Back to winterscopex.com">Home</a>
    <nav class="tabs" aria-label="winterscopex.com">{nav}</nav>
  </div>
</header>
<main class="wrap board">
  <section class="hero">
    <h1 class="display">{words[1]}</h1>
    <p class="lede">{lede}<br>Synced {_e(last_sync)}.</p>
    <div class="hero-aside">{aside}</div>
    <label class="search"><span>Search</span><input id="q" type="search" placeholder="Brand, deliverable, status" aria-label="Search deals"></label>
  </section>
  {content}
</main>
<footer>
  <div class="wrap">
    <a href="privacy.html">Privacy</a><a href="terms.html">Terms</a><a href="https://github.com/coltenmorris/sponsor-tracker">GitHub</a>
    <a href="#" id="lock-out" title="Forget the password on this device">Lock</a>
    <p>Tap a column name to sort. Tap a deal for its full details.</p>
  </div>
</footer>
<dialog id="pop" aria-labelledby="pop-title">
  <div class="pop-head"><div><h3 id="pop-title"></h3><p class="pop-sub"></p></div>
  <button type="button" class="pop-x" aria-label="Close">×</button></div>
  <div class="pop-body"></div>
</dialog>
<script type="application/json" id="deal-json">{payload}</script>
{store}<script>document.getElementById("lock-out").addEventListener("click", function (e) {{
  e.preventDefault(); try {{ localStorage.removeItem("deals-key"); sessionStorage.removeItem("deals-key"); }} catch (x) {{}}
  location.reload(); }});</script>
{SCRIPT}
</body>
</html>
"""


def _brand_note(rows: list[dict]) -> str:
    """When some brands have more than one deal, the table has fewer rows than the count says it has deals."""
    brands = len({r["_brand"] for r in rows})
    if brands == len(rows):
        return ""
    return f" {len(rows)} deals from {brands} brands (tap ▸ to see each)."


def _needs_action(accepted: list[dict], today: str) -> str:
    """Brands with deliverables due: each deliverable with Draft or Post and its date.
    Built from accepted, unfinished deals: every upcoming deadline (passed ones count as done).
    The browser applies the dates, so it stays right between syncs."""
    brands: dict[str, list] = {}
    for r in accepted:
        for d, kind, what in upcoming(r, today):
            brands.setdefault(r["_brand"], []).append((d, kind, what, r))
    bodies = []
    for items in sorted(brands.values(), key=lambda v: min(x[0] for x in v)):
        items.sort(key=lambda x: (x[0], x[1] != "Draft"))
        r0 = items[0][3]
        name = shown_name(r0)
        rows = "".join(
            f'<tr class="na-item" data-date="{_e(d)}">'
            f'<td class="c-kind"><span class="kind {kind.lower()}">{_e(kind)}</span></td>'
            f'<td class="c-what" title="{_e(what)}"><span class="clamp">{_e(what)}</span></td>'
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
            '<p class="hint">Every upcoming draft and post for accepted deals. Tap a date for details.</p>'
            '<div class="table-wrap"><table class="deals compact" id="needs">'
            '<colgroup><col class="w-kind"><col class="w-what"><col class="w-when"></colgroup>'
            f'{"".join(bodies)}{empty}</table></div></section>')


def _calendar(accepted: list[dict], today: str) -> str:
    """Week calendar of the Needs action deliverables (accepted, unfinished deals). The browser
    draws it, starting at the current week, with buttons to move a week back or forward."""
    events = []
    for r in accepted:
        for d, kind, what in upcoming(r, today):
            events.append({"date": d, "kind": kind, "what": what,
                           "brand": shown_name(r), "deal": deal_id(r)})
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


MAIN_COLS = ["brand", "type", "status", "pay", "payment", "deliverables", "due", "last"]
DISCUSS_COLS = ["brand", "type", "status", "pay", "deliverables", "due", "last"]
INBOX_COLS = ["brand", "type", "pay", "flag", "deliverables", "last"]
OLD_AFTER_DAYS = 90
# the parts of "Awaiting reply", top to bottom; the last one is folded away until it is opened
PARTS = {"known": "Brands you have worked with", "other": "Other brands", "old": f"Older than {OLD_AFTER_DAYS} days"}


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


def _amount_usd(r: dict):
    try:
        a = float(r.get("compensation_amount"))
    except (TypeError, ValueError):
        return None
    if (r.get("compensation_currency") or "USD").upper() != "USD" or a <= 0:
        return None
    return a


def _money_section(m: dict, today: str, pay_data: dict | None = None) -> str:
    try:
        t = datetime.strptime(today, "%Y-%m-%d")
    except ValueError:
        t = datetime.now(timezone.utc)
    owed = m["waiting"] + m["to_invoice"]
    def usd(x):
        return _money(round(x, 2), "USD")
    years = [(t.year, m["year"])] + ([(t.year - 1, m["last_year"])] if m["last_year"] else [])
    tiles = ("".join(f'<div class="m"><span class="m-v">{usd(got)}</span><span class="m-l">Earned in {year}</span></div>' for year, got in years)
             + f'<div class="m owed"><span class="m-v">{usd(owed)}</span><span class="m-l">Still owed</span></div>')
    rows = []
    any_inv = any(_iso(x["r"].get("invoiced_date")) for x in m["owed"])
    for x in m["owed"]:
        r, st = x["r"], x["status"]
        name = shown_name(r)
        title = deal_label(r) if r.get("_deal_n", 1) > 1 else ""
        inv = _date(r.get("invoiced_date")) if _iso(r.get("invoiced_date")) else ""
        rows.append(
            f'<tr><th scope="row" class="mo-brand" title="{_e(name + (": " + title if title else ""))}">{_e(name)}'
            + (f'<span class="mo-deal">{_e(title)}</span>' if title else "") + "</th>"
            f'<td class="num">{_e(usd(x["amount"]))}</td>'
            f'<td><button type="button" class="paybtn" data-deal="{_e(deal_id(r))}" data-focus="pay" aria-haspopup="dialog">'
            f'<span class="pill {PAY_TONE[st]}">{_e(PAY_LABEL[st])}</span></button></td>'
            + (f'<td class="mo-inv">{_e("Invoiced " + inv if inv else "")}</td>' if any_inv else "") + '</tr>')
    notes = []
    if m["undated_paid"]:
        one = m["undated_paid"] == 1
        notes.append(f'{m["undated_paid"]} paid deal{" has" if one else "s have"} no payment date, so {"its" if one else "their"} invoice date '
                     f'or last email counts instead. Set the date in the deal if that puts it in the wrong year.')
    if m["unpriced"]:
        notes.append(f'{m["unpriced"]} accepted deal{"s have" if m["unpriced"] != 1 else " has"} no amount in the emails '
                     "and {} not counted.".format("are" if m["unpriced"] != 1 else "is"))
    if m["other_currency"]:
        notes.append(f'{m["other_currency"]} deal{"s are" if m["other_currency"] != 1 else " is"} in another currency and not counted.')
    table = ('<div class="table-wrap"><table class="deals compact money-owed"><thead><tr><th scope="col">Owed by</th>'
             '<th scope="col" class="num">Amount</th><th scope="col">Payment</th>' + ('<th scope="col">Invoice</th>' if any_inv else '') + '</tr></thead>'
             f'<tbody>{"".join(rows)}</tbody></table></div>') if rows else '<p class="hint">Nothing owed right now.</p>'
    added = ('<div class="pay-log"><div class="pl-head"><h3>Payments you added</h3>'
             '<button type="button" class="pe-save" id="pay-add" aria-expanded="false" aria-controls="pay-form">Add a payment</button></div>'
             '<div id="pay-form" hidden></div><div id="pay-list"></div>'
             f'<script type="application/json" id="pay-data">{_safe_json(pay_data or {})}</script></div>')
    return ('<section class="money" id="money" aria-label="Money"><h2 class="sec">Money</h2>'
            '<p class="hint">From the emails, plus anything you changed or added. Tap a payment status to change it.</p>'
            f'<div class="money-grid{" three" if len(years) > 1 else ""}">{tiles}</div>{table}'
            + "".join(f'<p class="hint">{_e(n)}</p>' for n in notes) + added + "</section>")


def _reels_section(data: dict) -> str:
    """Reels waiting for a yes or no. Filled in and shown by the browser, hidden when there are none."""
    return ('<section class="reels-box" id="reels-box" hidden><h2>Ad reels to confirm <span class="count" id="reels-n"></span></h2>'
            '<p class="hint">These look like paid posts. Confirming one links it to its deal and leaves it out of your '
            'averages on Analytics.</p><p class="pe-msg" id="reels-msg" role="status"></p><div id="reels-list"></div></section>'
            f'<script type="application/json" id="reel-data">{_safe_json(data)}</script>')


def build_site(records: list[dict], last_run: str | None, out_dir: Path, today: str | None = None,
               move_to_unanswered: list[str] | None = None, quiet_after_days: int = QUIET_AFTER_DAYS,
               reply_after_days: int = REPLY_AFTER_DAYS, agreed_quiet_after_days: int = AGREED_QUIET_AFTER_DAYS,
               fixed_deals: dict | None = None,
               edits: dict | None = None, edit_store: dict | None = None,
               reels: list[dict] | None = None) -> dict:
    """Write index.html and unanswered.html; return the counts (and "_summary" for the homepage)."""
    groups = {k: [] for k in ("accepted", "past", "discussion", "unanswered", "declined", "quiet")}
    # draft dates promised in the notes count too, even if the draft due field was left empty
    records = [fill_promised_drafts(copy.deepcopy(r)) for r in records]
    records = apply_fixed_deals(records, fixed_deals)
    rows = [d for r in records for d in deal_rows(r)]
    n_edited = apply_edits(rows, edits, deal_id)
    links = ig.clean_links(edits)
    agreed = [r for r in rows if is_accepted(r)]
    ig.add_unlisted(agreed)
    ig.apply_links(agreed, links, deal_id)
    group_brands(rows)
    for r in rows:
        assume_done(r, today or _today())
    # newest email first; within one thread, deals in order (Deal 1, Deal 2, ...)
    rows.sort(key=lambda r: r.get("_deal_i", 0))
    rows.sort(key=lambda r: r.get("last_message_date") or "", reverse=True)
    for r in rows:
        r["_section"] = classify(r, today, quiet_after_days, reply_after_days, agreed_quiet_after_days)
        if r["_section"] == "discussion" and moved_to_unanswered(r, move_to_unanswered):
            r["_section"] = "unanswered"
        groups[r["_section"]].append(r)
    n = {k: len(v) for k, v in groups.items()}
    counts = {"deals": n["accepted"] + n["past"] + n["discussion"],
              "inbox": n["unanswered"]}
    try:
        d = datetime.fromisoformat(last_run).astimezone(ZoneInfo("America/Los_Angeles"))
        when = f"{d:%b} {d.day}, {d.year}, {d.hour % 12 or 12}:{d:%M} {d:%p} Pacific"
    except (TypeError, ValueError):
        when = "never"

    accepted = groups["accepted"] + groups["past"]
    stopped = [r for r in groups["quiet"] if is_accepted(r)]  # agreed, then silence: a late reel or payment can still be linked

    stats = ('<div class="stats">'
             + _stat("Active", str(n["accepted"])) + _stat("Completed", str(n["past"]))
             + _stat("In discussion", str(n["discussion"]))
             + _stat("Awaiting reply", str(n["unanswered"]), "unanswered.html")
             + "</div>")
    today = today or _today()
    def next_attr(r):
        nb = next_by_kind(r, today)
        return f' data-next="{_e(nb[-1][0])}"' if nb else ""

    action_chip = ('<div class="chips due-filter" role="group" aria-label="Which active deals and deals in discussion to show">'
                   '<button type="button" class="chip on" data-due="all" aria-pressed="true">All deals</button>'
                   '<button type="button" class="chip" data-due="only" aria-pressed="false">Only deals with something due</button>'
                   '</div>')
    payments = clean_payments(edits)
    linked = {deal_id(r) for r in rows}
    unlinked = [x for x in payments if x["deal"] not in linked]
    money_rows = accepted + [r for r in rows if r.get("_payments") and r not in accepted]
    money = money_summary(money_rows, today, is_accepted, unlinked)
    def opt(r):
        name = shown_name(r)
        return {"id": deal_id(r), "label": name + (f" · {deal_label(r)}" if r.get("_deal_n", 1) > 1 else ""),
                "amount": _amount_usd(r)}
    def by_name(r):
        return shown_name(r).lower()
    pay_data = {"groups": [["Active", [opt(r) for r in sorted(groups["accepted"], key=by_name)]],
                           ["Completed", [opt(r) for r in sorted(groups["past"], key=by_name)]],
                           ["Went quiet", [opt(r) for r in sorted(stopped, key=by_name)]]],
                "names": {deal_id(r): opt(r)["label"] for r in rows if r.get("_payments")},
                "payments": payments}
    warn = ('<p class="banner">Your saved changes could not be read with the current password, so they are not '
            'shown. They come back if the password is changed back.</p>' if (edits or {}).get("_unreadable") else "")
    ids = {deal_id(r) for r in accepted + stopped}
    reel_data = {
        "suggest": ig.suggest(reels, links, accepted + stopped, deal_id, today or _today()),
        "links": links,
        "brands": {deal_id(r): ig.brand_spelling(r.get("brand_name"), reels) for r in accepted + stopped},
        "reels": {x["id"]: {k: x[k] for k in ("date", "title", "link", "views", "brand")} for x in reels or []}}
    # a link to a deal that is gone (merged threads, for example) can be chosen again from the deal
    reel_data["links"] = {k: v for k, v in links.items() if not v["deal"] or v["deal"] in ids}
    page1 = (warn + _reels_section(reel_data) + _needs_action(groups["accepted"], today)
             + '<h2 class="sec" id="cal-h">This week</h2>'
             + _calendar(groups["accepted"], today)
             + f'<h2>Active <span class="count">{n["accepted"]}</span></h2>'
             + f'<p class="hint">Accepted deals you are still working on.{_brand_note(groups["accepted"])} Tap a deal to see your reply and every detail.</p>'
             + action_chip
             + _table(groups["accepted"], MAIN_COLS, "deals", "No active deals right now.", row_attr=next_attr, today=today)
             + '<details class="finished" id="finished-box"><summary><h2>Completed '
             + f'<span class="count">{n["past"]}</span></h2></summary>'
             + f'<p class="hint">Accepted deals where everything is posted or past its due date.{_brand_note(groups["past"])} Any still unpaid are also under Money.</p>'
             + _table(groups["past"], MAIN_COLS, "finished", "No completed deals yet.", row_attr=next_attr, today=today)
             + '</details>'
             + f'<h2>In discussion <span class="count">{n["discussion"]}</span></h2>'
             + f'<p class="hint">You have replied, but have not agreed to final terms yet.{_brand_note(groups["discussion"])}</p>'
             + _table(groups["discussion"], DISCUSS_COLS, "discussion", "Nothing in discussion.",
                      row_attr=next_attr, today=today)
             + _money_section(money, today, pay_data))

    label = {"unanswered": "Awaiting reply", "declined": "Declined", "quiet": "Went quiet"}
    chips = "".join(
        f'<button type="button" class="chip{" on" if k == "unanswered" else ""}" data-section="{k}" '
        f'aria-pressed="{"true" if k == "unanswered" else "false"}">{label[k]} <span>{n[k]}</span></button>'
        for k in ("unanswered", "declined", "quiet")
    )
    inbox = groups["unanswered"] + groups["declined"] + groups["quiet"]
    worked_with = {r["_brand"] for r in groups["accepted"] + groups["past"]}
    oldest = (date.fromisoformat(today or _today()) - timedelta(days=OLD_AFTER_DAYS)).isoformat()

    def part_of(g):  # a brand goes by its newest email
        if g[0]["_section"] != "unanswered":
            return ""
        return "old" if max((r.get("last_message_date") or "")[:10] for r in g) < oldest else "known" if g[0]["_brand"] in worked_with else "other"
    known_first = any(part_of([r]) == "known" for r in groups["unanswered"])
    # newest email first (each group already is); each filter tab in turn, so a brand's place in
    # "Awaiting reply" never comes from a declined or quiet deal
    cat_n = {k: sum(1 for r in groups["unanswered"] if pay_category(r) == k) for k, _ in PAY_CATS}
    pay_chips = ('<button type="button" class="chip on" data-pay="all" aria-pressed="true">Any pay</button>'
                 + "".join(f'<button type="button" class="chip" data-pay="{k}" aria-pressed="false">{label} '
                           f'<span data-n="{k}">{cat_n[k]}</span></button>' for k, label in PAY_CATS))
    page2 = (f'<div class="filters"><div class="chips" role="group" aria-label="Show">{chips}</div>'
             f'<div class="chips" role="group" aria-label="Pay">{pay_chips}</div></div>'
             + f'<p class="hint">Newest email first{", starting with brands you have worked with" if known_first else ""}. '
             + 'Tap Pay to see the biggest offers first, or any column name to sort by it.</p>'
             + _table(inbox, INBOX_COLS, "inbox", "Nothing here.",
                      lambda r: (f' data-section="{r["_section"]}" data-pay="{pay_category(r)}"'
                                 f' data-open="{_e(deal_id(r))}" tabindex="0"'), part_of=part_of))

    out_dir.mkdir(parents=True, exist_ok=True)
    v = {"css_v": _asset_version(out_dir, "style.css"), "js_v": "0", "edit_store": edit_store}
    d1 = {deal_id(r): deal_details(r) for k in ("accepted", "past", "discussion") for r in groups[k]}
    d2 = {deal_id(r): deal_details(r) for k in ("unanswered", "declined", "quiet") for r in groups[k]}
    link_brand_deals(rows, d1, d2)
    stats2 = ('<div class="stats">'
              + _stat("Awaiting reply", str(n["unanswered"])) + _stat("Declined", str(n["declined"]))
              + _stat("Went quiet", str(n["quiet"])) + "</div>")
    (out_dir / "index.html").write_text(_page("Deals", "deals", counts, when, page1, details=d1,
                                              words=("The", "Deals"), aside=stats,
                                              lede="Every brand deal in one inbox, read once a day, after 9 AM Pacific.", **v))
    (out_dir / "unanswered.html").write_text(_page("Unanswered", "inbox", counts, when, page2, details=d2,
                                                   words=("The", "Unanswered"), aside=stats2,
                                                   lede="Brand emails you haven't replied to, deals you declined and threads that went quiet.", **v))
    # Homepage summary (encrypted by the caller): what is due soon
    due = []
    for r in groups["accepted"]:
        for d, kind, what in upcoming(r, today):
            due.append({"date": d, "kind": kind, "brand": shown_name(r), "what": what})
    due.sort(key=lambda x: (x["date"], x["kind"] != "Draft"))
    summary = {
        "updated": when, "due": due,
        "owed": round(money["waiting"] + money["to_invoice"], 2), "waiting": round(money["waiting"], 2),
        "month": round(money["month"], 2), "awaiting_reply": n["unanswered"],
    }
    return {**n, **counts, "edited": n_edited, "_summary": summary}
