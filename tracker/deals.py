"""Keep each deal's identity and saved details steady from one read of a thread to the next.

Every deal in a thread has a permanent number (deal_id). Your edits and payments are saved under
"<thread>-<deal_id>", so they stay on the right deal when deals are added, renamed or reordered.
"""
from __future__ import annotations

import copy
import re

_MONTHS = {m: m[:3] for m in ("january february march april may june july august september october "
                              "november december").split()}
_MONTHS |= {v: v for v in _MONTHS.values()} | {"sept": "sep"}
_GENERIC = set("a an the and of for with to in on deal campaign collab collaboration partnership paid sponsorship "
               "sponsored content brand instagram ig tiktok youtube reel reels video videos post posts story stories "
               "new package piece pieces".split())
_EMPTY = (None, "", [], {})
# Deal details that a later read may leave out by accident. Due dates are handled separately.
_KEEP = ["partnership_type", "deliverables", "start_date", "end_date", "deadlines_text", "compensation_amount",
         "compensation_currency", "compensation_type", "compensation_text", "acceptance_evidence", "accepted_date",
         "source_emails", "payment_status", "invoiced_date", "paid_date"]
_KEEP_PAYMENT = ["invoiced_date", "paid_date"]


def _title(d: dict) -> str:
    return " ".join((d.get("title") or "").lower().split())


def _words(d: dict) -> set[str]:
    return {_MONTHS.get(w, w) for w in re.findall(r"[a-z0-9]+", _title(d))}


def _int(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def number_deals(record: dict) -> None:
    """Records saved before permanent numbers: a deal's number is its position, which is what your
    saved edits already use."""
    deals = [d for d in record.get("deals") or [] if isinstance(d, dict)]
    if any(_int(d.get("deal_id")) is None for d in deals):
        for i, d in enumerate(deals):
            d["deal_id"] = i
    top = max((d["deal_id"] for d in deals), default=-1) + 1
    record["next_deal_id"] = max(_int(record.get("next_deal_id")) or 0, top)


def _conflict(old: dict, new: dict) -> bool:
    """True when these can't be one deal under two names."""
    if old.get("status") == "Completed" and new.get("status") != "Completed":
        return True
    if old.get("creator_accepted") == "Accepted" and new.get("creator_accepted") != "Accepted":
        return True
    a, b = old.get("compensation_amount"), new.get("compensation_amount")
    if a is not None and b is not None and a != b and old.get("creator_accepted") == "Accepted":
        return True
    x, y = old.get("accepted_date"), new.get("accepted_date")
    if x and y and x != y:
        return True
    ow, nw = _words(old), _words(new)
    # "video 1 of 3" is not "video 2 of 3"
    if {w for w in ow if w.isdigit()} != {w for w in nw if w.isdigit()}:
        return True
    om, nm = ow & set(_MONTHS.values()), nw & set(_MONTHS.values())
    return bool(om and nm and om != nm)


def _score(old: dict, new: dict) -> int:
    """How surely two differently named deals are the same one; 0 means no."""
    if _conflict(old, new):
        return 0
    amt = old.get("compensation_amount")
    if amt is None or amt != new.get("compensation_amount"):
        return 0
    s = len((_words(old) & _words(new)) - _GENERIC)
    s += sum(2 for k in ("accepted_date", "invoiced_date", "post_due_date") if old.get(k) and old.get(k) == new.get(k))
    return s


def match_deals(old: list[dict], new: list[dict], use_ids: bool) -> dict[int, int]:
    """{position in new: position in old} for deals that are the same one."""
    m: dict[int, int] = {}

    def link(ok) -> None:
        for i, n in enumerate(new):
            if i in m:
                continue
            for j, o in enumerate(old):
                if j not in m.values() and ok(o, n):
                    m[i] = j
                    break

    def same_id(o, n):
        return use_ids and _int(n.get("deal_id")) is not None and _int(n.get("deal_id")) == o.get("deal_id")

    link(lambda o, n: same_id(o, n) and _title(o) == _title(n))
    link(lambda o, n: _title(o) and _title(o) == _title(n))
    link(lambda o, n: same_id(o, n) and not (o.get("status") == "Completed" and n.get("status") != "Completed"))
    pairs = sorted(((_score(o, n), i, j) for i, n in enumerate(new) for j, o in enumerate(old)
                    if i not in m and j not in m.values()), key=lambda p: -p[0])
    for s, i, j in pairs:
        if s <= 0 or i in m or j in m.values():
            continue
        # two equally good candidates: don't guess
        if any(t == s and (a == i) != (b == j) and a not in m and b not in m.values() for t, a, b in pairs):
            continue
        m[i] = j
    left_n = [i for i in range(len(new)) if i not in m]
    left_o = [j for j in range(len(old)) if j not in m.values()]
    if len(old) == len(new) and len(left_n) == len(left_o) == 1 and not _conflict(old[left_o[0]], new[left_n[0]]):
        m[left_n[0]] = left_o[0]
    return m


def _event_kind(text: str) -> str:
    t = (text or "").lower()
    if "invoice" in t:
        return "invoice"
    return "paid" if re.search(r"\bpa(id|yment)\b", t) else t


def _join_history(old: list | None, new: list | None) -> list:
    new = [e for e in new or [] if isinstance(e, dict)]
    seen = {(e.get("date"), _event_kind(e.get("event"))) for e in new}
    lost = [e for e in old or [] if isinstance(e, dict) and (e.get("date"), _event_kind(e.get("event"))) not in seen]
    return sorted(lost + new, key=lambda e: e.get("date") or "") if lost else new


def _fill_items(old: dict, new: dict, cleared: set) -> None:
    before = [x for x in old.get("deliverable_items") or [] if isinstance(x, dict)]
    now = [x for x in new.get("deliverable_items") or [] if isinstance(x, dict)]
    if not now:
        if before:
            new["deliverable_items"] = before
        return
    name = lambda x: " ".join((x.get("item") or "").lower().split())  # noqa: E731
    left = list(before)
    for i, x in enumerate(now):
        was = next((o for o in left if name(o) == name(x)), None)
        if was is None and len(now) == len(before) and not any(name(before[i]) == name(y) for y in now):
            was = before[i]  # same list, one item reworded
        if was is None:
            continue
        left = [o for o in left if o is not was]
        for k, whole in (("draft_due", "draft_due_date"), ("post_due", "post_due_date"), ("keep_live", None),
                         ("platform", None), ("draft_done", None), ("post_done", None), ("notes", None)):
            if x.get(k) in _EMPTY and was.get(k) not in _EMPTY and whole not in cleared:
                x[k] = was[k]


def fill_details(old: dict, new: dict) -> None:
    """Put back details the new answer left out. A detail an email really cancelled is listed by
    Claude in "cleared" and stays empty."""
    cleared = set(new.get("cleared") or [])
    for k in _KEEP:
        if new.get(k) in _EMPTY and old.get(k) not in _EMPTY and k not in cleared:
            new[k] = old[k]
    new["payment_history"] = _join_history(old.get("payment_history"), new.get("payment_history"))
    _fill_items(old, new, cleared)
    items = [x for x in new.get("deliverable_items") or [] if isinstance(x, dict)]
    for k, done in (("draft_due_date", "draft_done"), ("post_due_date", "post_done")):
        if new.get(k) or not old.get(k) or k in cleared or new.get("status") in ("Completed", "Declined"):
            continue
        due = [x for x in items if x.get(k.removesuffix("_date"))] or items
        if due and all(x.get(done) or (done == "draft_done" and x.get("post_done")) for x in due):
            continue  # empty because that step is finished
        new[k] = old[k]


def reconcile(data: dict, prev: dict | None, mode: str) -> None:
    """Line the new answer's deals up with the saved ones.

    "update": only new emails were read. Every saved deal stays, and left-out details are kept.
    "recheck": the whole thread was read again. Its dates and terms win, but an accepted deal is
               never lost and payment records are kept.
    "fresh": start over; only the permanent numbers carry on.
    """
    new = [d for d in data.get("deals") or [] if isinstance(d, dict)]
    old = [copy.deepcopy(d) for d in (prev or {}).get("deals") or [] if isinstance(d, dict)]
    m = match_deals(old, new, use_ids=mode != "fresh")
    for i, n in enumerate(new):
        n.pop("deal_id", None)
        if i in m:
            o = old[m[i]]
            n["deal_id"] = o.get("deal_id")
            if mode == "update":
                fill_details(o, n)
            elif mode == "recheck":
                for k in _KEEP_PAYMENT:
                    n[k] = n.get(k) or o.get(k)
                n["payment_history"] = _join_history(o.get("payment_history"), n.get("payment_history"))
        n.pop("cleared", None)
    if mode != "fresh":
        for j, o in enumerate(old):
            if j in m.values():
                continue
            if mode == "recheck" and (o.get("creator_accepted") != "Accepted" or any(_score(o, n) for n in new)):
                continue  # an old proposal the full read no longer sees, or a duplicate entry
            # back in its old place: right after the deal that came before it
            earlier = {x.get("deal_id") for x in old[:j]}
            at = max((i + 1 for i, n in enumerate(new) if n.get("deal_id") in earlier), default=0)
            new.insert(at, o)
    data["deals"] = new


def assign_ids(data: dict, prev: dict | None) -> int:
    """Number the deals that are new. Returns the next free number; numbers are never reused."""
    nxt = _int((prev or {}).get("next_deal_id")) or 0
    for d in data.get("deals") or []:
        if _int(d.get("deal_id")) is None:
            d["deal_id"] = nxt
            nxt += 1
    return nxt
