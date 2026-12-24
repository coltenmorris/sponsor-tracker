"""Claude writes only what changed; this lays it over the saved deal.

Writing costs five times as much as reading, and most of a deal is the same from one email to the
next. So Claude gets a short copy of the saved record (`slim`) and answers with what the new emails
add or change (`expand`). A detail Claude does not mention can't be reworded or lost.
"""
from __future__ import annotations

import copy
import json
import re

from .deals import _GENERIC, _MONTHS, _int, _join_history, _score, _title

# About the brand or the whole thread
BRAND = ["brand_name", "official_domain", "official_domain_source", "agency_name", "agency_domain", "company_type",
         "location", "summary", "next_step", "red_flags", "open_questions"]
# About one deal
TERMS = ["title", "partnership_type", "status", "creator_accepted", "acceptance_evidence", "accepted_date",
         "compensation_amount", "compensation_currency", "compensation_type", "compensation_text",
         "product", "usage_rights", "exclusivity", "payment_terms", "must_include", "revisions",
         "start_date", "end_date", "deadlines_text", "payment_status", "invoiced_date", "paid_date", "source_emails"]
ITEM = ["item", "platform", "draft_due", "post_due", "keep_live", "draft_done", "post_done", "notes"]
# What a thread shows for itself: a copy of its newest deal
COPIED = [k for k in TERMS if k not in ("title", "source_emails")] + ["deliverables", "deliverable_items",
                                                                    "draft_due_date", "post_due_date", "payment_history"]
_DUE = (("draft_due", "draft_done"), ("post_due", "post_done"))
_NOTHING = {"", "none", "null", "n/a", "na", "nil", "not stated", "not specified", "not mentioned", "not provided",
            "not given", "not applicable", "unknown", "tbd", "to be determined"}


def said(v) -> bool:
    """Whether an answer really says something ("Not stated" does not)."""
    if isinstance(v, str):
        return v.strip().rstrip(".").lower() not in _NOTHING
    return v not in (None, [], {})


def bare(deal: dict) -> bool:
    """Whether a deal is only a name and a status: nothing is known about it yet."""
    return not any(said(deal.get(k)) for k in (
        "compensation_amount", "compensation_text", "deliverables", "deliverable_items", "product", "usage_rights", "exclusivity",
        "payment_terms", "must_include", "start_date", "end_date", "draft_due_date", "post_due_date", "acceptance_evidence", "accepted_date"))


def _dicts(v) -> list[dict]:
    if isinstance(v, str):  # a list sent as text
        try:
            v = json.loads(v)
        except ValueError:
            return []
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _items(deal: dict) -> list[dict]:
    """A deal's deliverables, each as its own entry (older records only have a list of names)."""
    return _dicts(deal.get("deliverable_items")) or [{"item": x} for x in deal.get("deliverables") or [] if x]


# ---------------------------------------------------------------- what Claude is sent
def numbered(record: dict | None) -> dict:
    """A copy of the record in which every deal is complete and has a number, so Claude can say which
    one it means. Deals that had none are marked "_new"."""
    rec = copy.deepcopy(record or {})
    deals = rec["deals"] = _dicts(rec.get("deals"))
    free = max((_int(d.get("deal_id")) for d in deals if _int(d.get("deal_id")) is not None), default=-1) + 1
    for d in deals:
        if _int(d.get("deal_id")) is None:
            d["deal_id"], d["_new"], free = free, True, free + 1
    if len(deals) == 1:  # older records can have a term only on the thread, not on its one deal
        for k in COPIED:
            by_item = k.endswith("_due_date") and any(x.get(k.removesuffix("_date")) for x in _items(deals[0]))
            if said(rec.get(k)) and not said(deals[0].get(k)) and not by_item:
                deals[0][k] = copy.deepcopy(rec[k])
    return rec


def slim(record: dict) -> dict:
    """The saved record as Claude needs it: nothing empty, nothing twice, deliverables numbered."""
    out = {k: record[k] for k in BRAND if k != "official_domain_source" and said(record.get(k))}
    deals = []
    for d in _dicts(record.get("deals")):
        s = {"deal_id": d.get("deal_id")} | {k: d[k] for k in TERMS if k != "source_emails" and said(d.get(k))}
        items = _items(d)
        if items:
            s["deliverable_items"] = [{"n": n} | {k: x[k] for k in ITEM if said(x.get(k))} for n, x in enumerate(items, 1)]
        for k, _ in _DUE:  # only when no deliverable carries the date
            if said(d.get(k + "_date")) and not any(x.get(k) for x in items):
                s[k + "_date"] = d[k + "_date"]
        if _dicts(d.get("payment_history")):
            s["payment_history"] = [{k: e[k] for k in ("date", "event") if e.get(k)} for e in _dicts(d["payment_history"])]
        deals.append(s)
    return {**out, "deals": deals}


# ---------------------------------------------------------------- deals that must stay as they are
STANDING = ["status", "creator_accepted", "acceptance_evidence", "accepted_date"]


def _copy_newest(record: dict) -> None:
    """A thread's own fields are a copy of its newest deal."""
    newest = record["deals"][-1]
    record |= {k: copy.deepcopy(newest.get(k)) for k in COPIED}


def hold_standing(record: dict, before: dict) -> None:
    """For a second look at a conversation nobody has written in since the last one. It can fill in details,
    but which deals there are, and whether each is agreed, stays as it was: read twice, the same emails can
    be judged two ways, and a deal must not move to another list when nothing happened."""
    now = {d.get("deal_id"): d for d in _dicts(record.get("deals"))}
    was = numbered(before)["deals"]
    if was:
        record["deals"] = [{**now.get(d["deal_id"], d), **{k: d.get(k) for k in STANDING}} for d in was]
        _copy_newest(record)


_FILLER = set("a an the and of for with to in on deal campaign collab collaboration partnership paid sponsorship sponsored "
              "brand instagram ig".split())
# "due December 20, 2026", "(first due Dec 20)"; a month without a day is part of a deal's name
_NAME_DATE = re.compile(r"(?:\b(?:one|first|next|last|final)\s+)?(?:\b(?:is|due|by|on|for)\s+)*"
                        r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+20\d\d\b)?")


def _offer(d: dict) -> tuple[list[str], set, bool]:
    """What tells one offer from another: the words and numbers of its name, the dates in its name and
    of its deliverables, and whether the name says more than "December Reel"."""
    words = [w for w in re.findall(r"[a-z]+|\d+", _NAME_DATE.sub(" ", _title(d))) if w not in _FILLER]
    dates = {(m, int(n)) for m, n in _NAME_DATE.findall(_title(d))}
    dates |= {x[k] for x in _dicts(d.get("deliverable_items")) for k in ("draft_due", "post_due") if x.get(k)}
    dates |= {d[k] for k in ("draft_due_date", "post_due_date") if d.get(k)}
    return sorted(w.rstrip("s") for w in words), dates, any(not w.isdigit() and w not in _GENERIC and w not in _MONTHS for w in words)


def _repeats(d: dict, agreed: dict) -> bool:
    """Whether a deal that is not agreed is the same offer as an agreed one that is still running: the same
    pay, the same name but for its dates, and no date of its own. Strict on purpose: "video 3 of 3" and
    next month's offer at the same price are deals of their own."""
    if d.get("creator_accepted") in ("Accepted", "Declined") or agreed.get("creator_accepted") != "Accepted" \
            or agreed.get("status") not in ("Agreed", "Contract sent", "In progress"):
        return False
    pay = [(x.get("compensation_amount"), x.get("compensation_currency") or "USD") for x in (d, agreed)]
    (name, dates, specific), (agreed_name, agreed_dates, _) = _offer(d), _offer(agreed)
    return pay[0][0] is not None and pay[0] == pay[1] and specific and name == agreed_name and dates <= agreed_dates


def join_repeats(record: dict) -> None:
    """An offer that is listed twice, once agreed and once not, is one deal. (Claude does this when your
    brand note says you agreed and the emails alone do not show it.) The agreed entry stays, with any
    detail only the other one has."""
    deals = _dicts(record.get("deals"))
    gone = {}
    for i, d in enumerate(deals):
        same = next((a for a in deals if _repeats(d, a)), None)
        if same is None:
            continue
        gone[i] = same
        for k in [*TERMS, "deliverables", "deliverable_items", "draft_due_date", "post_due_date"]:
            if k not in STANDING and not said(same.get(k)) and said(d.get(k)):
                same[k] = d[k]
        for k in ("payment_history", "from_emails"):
            if d.get(k):
                same[k] = _join_history(d[k], same.get(k)) if k == "payment_history" else sorted({*(same.get(k) or []), *d[k]})
    if not gone:
        return
    number = {deals[i].get("deal_id"): a.get("deal_id") for i, a in gone.items()}
    for note in _dicts(record.get("email_notes")):
        if note.get("deals"):
            note["deals"] = list(dict.fromkeys(number.get(n, n) for n in note["deals"]))
    record["deals"] = [d for i, d in enumerate(deals) if i not in gone]
    _copy_newest(record)


# ---------------------------------------------------------------- laying an answer over the record
def _find(deals: list[dict], new: dict) -> dict | None:
    """The saved deal an entry is about; None for a new deal."""
    i = _int(new.get("deal_id"))
    old = next((d for d in deals if i is not None and _int(d.get("deal_id")) == i), None)
    if old is not None:
        # a finished or agreed deal's number on a new, differently named offer
        renamed = said(new.get("title")) and _title(new) != _title(old)
        reopened = old.get("status") == "Completed" and new.get("status") not in (None, "Completed")
        undone = old.get("creator_accepted") == "Accepted" and new.get("creator_accepted") not in (None, "Accepted")
        return None if renamed and (reopened or undone) else old
    if not said(new.get("title")):
        return deals[0] if len(deals) == 1 and not said(new.get("creator_accepted")) else None
    return (next((d for d in deals if _title(d) and _title(d) == _title(new)), None)
            or next((d for d in deals if _score(d, new) > 0), None))


_SITES = {"instagram": "ig", "ig": "ig", "insta": "ig", "tiktok": "tt", "tt": "tt", "youtube": "yt", "yt": "yt", "facebook": "fb",
          "fb": "fb", "pinterest": "pin", "snapchat": "snap", "xiaohongshu": "xhs", "rednote": "xhs"}
_MORE = {"another", "additional", "extra", "more", "bonus", "second", "2nd", "third", "3rd"}


def _alike(old: str, new: str) -> bool:
    """Whether two names can mean one deliverable: "1 Reel (30-60s)" and "1 Instagram Reel"."""
    a, b = ({w.rstrip("s") for w in re.findall(r"[a-z0-9]+", str(x or "").lower())} for x in (old, new))
    sites = [{_SITES[w] for w in x if w in _SITES} for x in (a, b)]
    if all(sites) and sites[0].isdisjoint(sites[1]) or _MORE & (b - a):
        return False
    return any(not w.isdigit() for w in a & b)


def _lay_items(deal: dict, new: list[dict]) -> None:
    items = [copy.deepcopy(x) for x in _items(deal)]
    names = [x.get("item") for x in items]
    listed = list(deal.get("deliverables") or [])

    def other(x, at):  # the same kind of piece, with a date of its own
        return any(said(x.get(k)) and said(items[at].get(k)) and x[k] != items[at][k] for k, _ in _DUE)

    def same(x):
        n = _int(x.get("n"))
        if n is not None and 1 <= n <= len(names):
            return n - 1
        name = " ".join(str(x.get("item") or "").lower().split())
        return next((i for i, s in enumerate(names) if name and " ".join((s or "").lower().split()) == name and not other(x, i)), None)

    where = [same(x) for x in new]
    if names and len(new) == len(names) and not any(w is not None for w in where):  # maybe the same list, reworded
        where = [i if _alike(names[i], x.get("item")) and not other(x, i) else None for i, x in enumerate(new)]
    gone = set()
    for x, at in zip(new, where):
        if x.get("dropped"):
            gone.add(at)
            continue
        if at is None and not said(x.get("item")):
            continue
        it = items[at] if at is not None else dict.fromkeys(ITEM)
        for k in ITEM:
            if isinstance(x.get(k), bool) or said(x.get(k)):
                it[k] = x[k]
        for k in _names(x.get("cleared")):
            if k in ITEM and k != "item":
                it[k] = None
        if at is None:
            items.append(it)
            listed.append(it["item"])
        elif it["item"] != names[at]:
            listed = [it["item"] if s == names[at] else s for s in listed]
    listed = [s for s in listed if s not in {names[i] for i in gone if i is not None}]
    deal["deliverable_items"] = [x for i, x in enumerate(items) if i not in gone]
    deal["deliverables"] = listed or [x["item"] for x in deal["deliverable_items"]]


def _next_dates(deal: dict) -> None:
    """The deal's own dates: the earliest draft and the earliest post still to do."""
    items = _dicts(deal.get("deliverable_items"))
    for k, done in _DUE:
        dated = [x for x in items if x.get(k)]
        if dated:
            left = [x[k] for x in dated if not (x.get(done) or (done == "draft_done" and x.get("post_done")))]
            deal[k + "_date"] = min(left, default=None)


def _names(v) -> list[str]:
    return [str(x).strip() for x in v] if isinstance(v, list) else []


def _lay(deal: dict, new: dict) -> None:
    for k in TERMS:
        if said(new.get(k)):
            deal[k] = new[k]
    items = _dicts(new.get("deliverable_items"))
    if items:
        _lay_items(deal, items)
    cleared = {k + "_date" if k in ("draft_due", "post_due") else k for k in _names(new.get("cleared"))}
    for k in cleared & {*TERMS, "draft_due_date", "post_due_date"} - {"title", "status", "creator_accepted"}:
        deal[k] = None
        for x in _dicts(deal.get("deliverable_items")):
            if k.endswith("_due_date"):
                x[k.removesuffix("_date")] = None
    if items or cleared:
        _next_dates(deal)
    if _dicts(new.get("payment_history")):
        events = [{"date": e.get("date"), "event": e["event"]} for e in _dicts(new["payment_history"]) if said(e.get("event"))]
        deal["payment_history"] = _join_history(events, deal.get("payment_history") or [])  # events already saved stay as they are
    if deal.get("compensation_amount") is not None and not deal.get("compensation_currency"):
        deal["compensation_currency"] = "USD"
    if cleared:
        deal["cleared"] = sorted(cleared)
    if isinstance(new.get("from_emails"), list):
        deal["from_emails"] = sorted({n for n in map(_int, new["from_emails"]) if n is not None})


def expand(saved: dict | None, answer: dict, may_drop: bool = False) -> dict:
    """The full record: `saved` with Claude's changes on top. may_drop: entries Claude calls
    mistakes or repeats are removed (only in a check of the whole thread)."""
    out = {k: copy.deepcopy((saved or {}).get(k)) for k in BRAND}
    out |= {k: answer[k] for k in BRAND if said(answer.get(k)) and (k != "official_domain_source" or said(answer.get("official_domain")))}
    if isinstance(answer.get("open_questions"), list):
        out["open_questions"] = answer["open_questions"]  # answered ones go away
    out["red_flags"] = [x for x in out["red_flags"] or [] if isinstance(x, str)]
    out["official_domain_source"] = out["official_domain_source"] or "unknown"
    out["is_partnership"] = bool(answer.get("is_partnership", bool(saved or answer.get("deals"))))
    out["reason_if_not"] = answer.get("reason_if_not")

    before = _dicts((saved or {}).get("deals"))
    deals = [copy.deepcopy(d) for d in before]
    gone, kept = set(), set()
    for new in _dicts(answer.get("deals")):
        old = _find(before, new)
        if old is None and len(before) == 1 and 0 not in kept and bare(before[0]) and not (
                {before[0].get("creator_accepted"), before[0].get("status")} & {"Accepted", "Agreed", "In progress", "Completed", "Declined"}):
            old = before[0]  # the first real offer is what that deal was about
        if old is None:
            if new.get("dropped"):
                continue
            deal = dict.fromkeys(TERMS + ["draft_due_date", "post_due_date"]) | {"deliverables": [], "deliverable_items": [], "payment_history": []}
            _lay(deal, new)
            deal["status"] = deal["status"] or "Awaiting my reply"
            deal["creator_accepted"] = deal["creator_accepted"] or "Not yet"
            deals.append(deal)
        elif not new.get("dropped"):
            _lay(deals[before.index(old)], new)
            kept.add(before.index(old))
        elif may_drop and _int(new.get("deal_id")) == _int(old.get("deal_id")):  # never on a guess
            gone.add(before.index(old))
    out["deals"] = [d for i, d in enumerate(deals) if i not in gone - kept]
    newest = out["deals"][-1] if out["deals"] else {"status": "Awaiting my reply", "creator_accepted": "Not yet", "deliverables": []}
    return out | {k: copy.deepcopy(newest.get(k)) for k in COPIED}
