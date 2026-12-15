"""Payment status, manual edits, money totals, pay categories and scam flags for the deal pages.

Payment status comes from the emails (the extractor's payment_status per deal). Deals read
before payment tracking fall back to a guess from the pay notes until they are re-read. Your
own changes, saved from the deal page into docs/edits.enc, always win over both.
"""
from __future__ import annotations

import re
from datetime import date, datetime

PAY_STATUSES = ["Not invoiced", "Invoiced", "Partly paid", "Paid", "No payment"]
PAY_LABEL = {"Not invoiced": "Not invoiced", "Invoiced": "Waiting for payment", "Partly paid": "Partly paid",
             "Paid": "Paid", "No payment": "No payment"}
PAY_SHORT = {"Not invoiced": "To invoice", "Invoiced": "Waiting", "Partly paid": "Part paid", "Paid": "Paid",
             "No payment": "None"}
PAY_TONE = {"Not invoiced": "warn", "Invoiced": "info", "Partly paid": "info", "Paid": "good", "No payment": "mute"}
PAY_RANK = {"Not invoiced": 0, "Invoiced": 1, "Partly paid": 2, "Paid": 3, "No payment": 4}
# Deal status choices on the edit form -> (status, creator_accepted)
EDIT_STATUS = {"In progress": ("In progress", "Accepted"), "Completed": ("Completed", "Accepted"),
               "Declined": ("Declined", "Declined")}

_PAID = re.compile(r"payment (was |has been )?(received|arrived|confirmed|sent|completed|went through)"
                   r"|\b(been|was|got|were) paid\b|paid in full|\bpaid on\b|funds (received|arrived)", re.I)
_NOT_PAID = re.compile(r"\b(not|never|no|yet to|awaiting|pending|until)\b[^.;]{0,35}"
                       r"\b(paid|payment|confirm\w*|received|arrived)\b", re.I)
_INVOICED = re.compile(r"\binvoic(e|ed|ing)\b|\bw-?9\b|routing number|bank details|paypal (request|invoice)"
                       r"|processing (the )?payment|payment (is )?(processing|being processed)", re.I)


def _money_deal(r: dict) -> bool:
    """A deal that pays money (not product only)."""
    t = r.get("compensation_type") or ""
    if t == "Product only" or (r.get("partnership_type") or "").startswith("Gifting"):
        return False
    if (r.get("compensation_currency") or "") == "%":
        return False
    return True


def _notes(r: dict) -> str:
    bits = [r.get("compensation_text"), r.get("acceptance_evidence"), r.get("deadlines_text")]
    for it in r.get("deliverable_items") or []:
        if isinstance(it, dict):
            bits.append(it.get("notes"))
    return " ".join(b for b in bits if b)


def guess_payment(r: dict) -> str:
    """Best guess from the pay notes, for deals read before payment tracking."""
    if not _money_deal(r):
        return "No payment"
    text = _notes(r)
    sentences = re.split(r"(?<=[.;])\s+", text)
    if any(_PAID.search(s) and not _NOT_PAID.search(s) for s in sentences):
        return "Paid"
    if _INVOICED.search(text):
        return "Invoiced"
    return "Not invoiced"


def payment_status(r: dict, accepted: bool) -> tuple[str | None, str]:
    """(status, source) where source is "you" (your edit), "emails" or "guess"."""
    if r.get("_edit", {}).get("payment_status"):
        return r["_edit"]["payment_status"], "you"
    if not accepted:
        return None, ""
    st = r.get("payment_status")
    if st in PAY_STATUSES:
        return st, "emails"
    return guess_payment(r), "guess"


def apply_edits(rows: list[dict], edits: dict | None, deal_id) -> int:
    """Put your saved changes onto the deal rows (before they are sorted into sections).
    Returns how many rows changed."""
    by_id = (edits or {}).get("deals") or {}
    n = 0
    for r in rows:
        e = by_id.get(deal_id(r))
        if not isinstance(e, dict):
            continue
        r["_edit"] = e
        st = EDIT_STATUS.get(e.get("status") or "")
        if st:
            r["status"], r["creator_accepted"] = st
            r["fixed"] = True  # keep the status as set, whoever sent the last email
        for k in ("paid_date", "invoiced_date"):
            if e.get(k):
                r[k] = e[k]
        n += 1
    return n


def _amount(r: dict) -> float | None:
    if not _money_deal(r):
        return None
    try:
        a = float(r.get("compensation_amount"))
    except (TypeError, ValueError):
        return None
    return a if a > 0 else None


def _day(v) -> date | None:
    try:
        return datetime.strptime((v or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def money_summary(rows: list[dict], today: str, accepted) -> dict:
    """Earned this month / this year (paid deals, by paid date) and what is still owed."""
    t = _day(today) or date.today()
    out = {"month": 0.0, "year": 0.0, "waiting": 0.0, "to_invoice": 0.0, "owed": [], "paid": [],
           "other_currency": 0, "undated_paid": 0, "unpriced": 0}
    for r in rows:
        if not accepted(r):
            continue
        st, _ = payment_status(r, True)
        if st == "No payment":
            continue
        amt = _amount(r)
        cur = (r.get("compensation_currency") or "USD").upper()
        if amt is None:
            if st != "Paid":
                out["unpriced"] += 1
            continue
        if cur != "USD":
            out["other_currency"] += 1
            continue
        edit = r.get("_edit") or {}
        try:
            got = float(edit.get("amount_paid")) if edit.get("amount_paid") not in (None, "") else None
        except (TypeError, ValueError):
            got = None
        if st == "Paid" or (st == "Partly paid" and got):
            paid = amt if st == "Paid" else min(got, amt)
            when = _day(r.get("paid_date")) or _day(edit.get("paid_date"))
            if not when:
                out["undated_paid"] += 1
                when = _day(r.get("invoiced_date")) or _day(r.get("last_message_date"))
            if when and when.year == t.year:
                out["year"] += paid
                if when.month == t.month:
                    out["month"] += paid
            out["paid"].append({"r": r, "amount": paid, "when": when.isoformat() if when else ""})
            if st == "Paid":
                continue
            amt -= paid
        key = "waiting" if st in ("Invoiced", "Partly paid") else "to_invoice"
        out[key] += amt
        out["owed"].append({"r": r, "amount": amt, "status": st})
    out["owed"].sort(key=lambda x: (PAY_RANK.get(x["status"], 9) * -1, -x["amount"]))
    return out


# ---------- Unanswered pitches ----------

PAY_CATS = [("paid", "Paid"), ("affiliate", "Affiliate"), ("gifting", "Gifting"), ("none", "No pay stated")]


def pay_category(r: dict) -> str:
    t = r.get("compensation_type") or ""
    pt = r.get("partnership_type") or ""
    amt = r.get("compensation_amount")
    if (r.get("compensation_currency") or "") == "%" or t == "Commission" or pt.startswith("Affiliate"):
        return "affiliate" if t not in ("Flat fee", "Flat fee + commission", "Per deliverable") else "paid"
    if t in ("Flat fee", "Per deliverable", "Flat fee + commission") or (amt not in (None, "", 0) and t != "Product only"):
        return "paid"
    if t == "Product only" or pt.startswith("Gifting"):
        return "gifting"
    return "none"


def pay_rank(r: dict) -> tuple:
    """Sort key for the pitch list: real money first, biggest first, then newest."""
    order = {"paid": 0, "affiliate": 1, "gifting": 2, "none": 3}
    try:
        amt = float(r.get("compensation_amount")) if (r.get("compensation_currency") or "") != "%" else 0.0
    except (TypeError, ValueError):
        amt = 0.0
    return (order[pay_category(r)], -amt)


def scam_flag(r: dict) -> tuple[str, str, str] | None:
    """(label, tone, reason) when the sender check says to be careful."""
    v = r.get("verification") or {}
    label = v.get("label") or ""
    flags = [f for f in (r.get("red_flags") or []) if f]
    why = "; ".join(flags[:4]) or " ".join(v.get("reasons") or [])
    score = v.get("score")
    sc = f" (sender score {score})" if isinstance(score, (int, float)) else ""
    if label == "Likely scam":
        return "Possible scam", "bad", f"Likely scam{sc}. {why}".strip()
    if label == "Suspicious":
        return "Check sender", "info", f"Suspicious{sc}. {why}".strip()
    return None
