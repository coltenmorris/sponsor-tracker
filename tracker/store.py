"""State file plus the human-readable outputs (CSV and Markdown table)."""
from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .changes import COPIED, join_repeats
from .dates import pacific
from .deals import number_deals

TRACKED_FIELDS = [
    "brand_name", "company_type", "location", "partnership_type", "deliverables",
    "start_date", "end_date", "deadlines_text", "compensation_amount", "compensation_currency",
    "compensation_type", "compensation_text", "status", "creator_accepted", "accepted_date", "draft_due_date", "post_due_date",
]

# Payment records are never erased by an answer that leaves them out.
KEEP_IF_EMPTY = {"payment_status", "invoiced_date", "paid_date", "payment_history", "deliverable_items"}

CSV_COLUMNS = [
    ("Brand", lambda r: r.get("brand_name")),
    ("Company type", lambda r: r.get("company_type")),
    ("Location", lambda r: r.get("location")),
    ("Deal type", lambda r: r.get("partnership_type")),
    ("Status", lambda r: r.get("status")),
    ("Deliverables", lambda r: "; ".join(r.get("deliverables") or [])),
    ("Start", lambda r: r.get("start_date")),
    ("End", lambda r: r.get("end_date")),
    ("Deadlines", lambda r: r.get("deadlines_text")),
    ("Compensation", lambda r: fmt_comp(r)),
    ("Sender score", lambda r: r.get("verification", {}).get("score")),
    ("Sender check", lambda r: r.get("verification", {}).get("label")),
    ("Sender", lambda r: r.get("verification", {}).get("sender")),
    ("Brand domain", lambda r: r.get("verification", {}).get("official_domain")),
    ("Red flags", lambda r: "; ".join(r.get("red_flags") or [])),
    ("Next step", lambda r: r.get("next_step")),
    ("Subject", lambda r: r.get("subject")),
    ("First seen", lambda r: (r.get("first_seen") or "")[:10]),
    ("Last email", lambda r: (r.get("last_message_date") or "")[:10]),
    ("Gmail link", lambda r: f"https://mail.google.com/mail/#all/{r['thread_id']}"),
]


def fmt_comp(r: dict) -> str:
    amt, cur = r.get("compensation_amount"), r.get("compensation_currency") or "USD"
    parts = []
    if amt is not None:
        parts.append(f"{cur} {amt:,.0f}" if float(amt).is_integer() else f"{cur} {amt:,.2f}")
    if r.get("compensation_type") and r["compensation_type"] != "Not stated":
        parts.append(r["compensation_type"])
    if r.get("compensation_text") and amt is None:
        parts.append(r["compensation_text"])
    return ", ".join(parts) or "Not stated"


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Store:
    """Holds tracker state.

    Two ways to persist it:
      * file mode (local runs): Store(data_dir) reads/writes data_dir/state.json
      * external mode (GitHub Actions on a public repo): Store(state=dict) and the
        caller saves store.to_json() somewhere private (the Google Sheet).
    """

    def __init__(self, data_dir: Path | None = None, state: dict | None = None):
        self.dir = Path(data_dir) if data_dir else None
        self.path = self.dir / "state.json" if self.dir else None
        self.state = {"last_run": None, "partnerships": {}, "ignored": {}, "pending": []}
        if state:
            self.state.update(state)
        elif self.path and self.path.exists():
            self.state.update(json.loads(self.path.read_text()))
        for r in self.state.get("partnerships", {}).values():  # industry is no longer tracked
            r.pop("industry", None)
            if r.get("last_message_date"):
                r["last_message_date"] = pacific(r["last_message_date"])
            number_deals(r)
            join_repeats(r)

    def to_json(self) -> str:
        return json.dumps(self.state, sort_keys=True, default=str, separators=(",", ":"))

    @property
    def partnerships(self) -> dict:
        return self.state["partnerships"]

    @property
    def ignored(self) -> dict:
        return self.state["ignored"]

    def upsert(self, thread_id: str, extracted: dict, verification: dict, meta: dict) -> list[dict]:
        """Merge a fresh extraction into the record; return list of changes."""
        old = self.partnerships.get(thread_id)
        rec = dict(old or {"thread_id": thread_id, "first_seen": now_iso(), "history": []})
        changes = []
        for f in TRACKED_FIELDS:
            new = extracted.get(f)
            if f in ("deliverables",):
                new = new or []
            if old is not None and old.get(f) != new and not (new in (None, [], "") and old.get(f)):
                changes.append({"field": f, "from": old.get(f), "to": new})
            # don't erase a known value with an empty one
            if new in (None, [], "") and rec.get(f):
                continue
            rec[f] = new
        for f in ("official_domain", "official_domain_source", "via_agency_or_platform", "agency_name",
                  "agency_domain", "location_source", "next_step", "summary", "red_flags", "open_questions", "acceptance_evidence",
                  "deliverable_items", "payment_status", "invoiced_date", "paid_date", "payment_history"):
            new = extracted.get(f, rec.get(f))
            if f in KEEP_IF_EMPTY and new in (None, "", []) and rec.get(f):
                continue
            rec[f] = new
        new_deals = extracted.get("deals")
        if new_deals:
            old_n = len(rec.get("deals") or [])
            if old is not None and old_n and len(new_deals) != old_n:
                changes.append({"field": "deal_count", "from": old_n, "to": len(new_deals)})
            rec["deals"] = new_deals
            if len(new_deals) == 1:  # the thread's own fields are a copy of its only deal: a cancelled date goes here too
                rec |= {k: v for k, v in new_deals[0].items() if k in COPIED and (v or k not in KEEP_IF_EMPTY)}
        old_score = (old or {}).get("verification", {}).get("score")
        if old is not None and old_score != verification.get("score"):
            changes.append({"field": "sender_score", "from": old_score, "to": verification.get("score")})
        rec["verification"] = verification
        rec.update(meta)
        rec["updated_at"] = now_iso()
        if changes:
            rec["history"] = (rec.get("history") or []) + [{"at": now_iso(), "changes": changes}]
        self.partnerships[thread_id] = rec
        self.ignored.pop(thread_id, None)
        return changes

    def ignore(self, thread_id: str, last_message_id: str, reason: str | None) -> None:
        self.ignored[thread_id] = {"last_message_id": last_message_id, "reason": reason, "at": now_iso()}

    def prune_ignored(self, days: int = 60) -> None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        for k in [k for k, v in self.ignored.items() if v.get("at", "") < cutoff]:
            del self.ignored[k]

    def sorted_records(self) -> list[dict]:
        return sorted(self.partnerships.values(), key=lambda r: r.get("last_message_date") or "", reverse=True)

    def table_rows(self) -> list[list]:
        rows = [[c for c, _ in CSV_COLUMNS]]
        for r in self.sorted_records():
            rows.append(["" if (v := fn(r)) is None else v for _, fn in CSV_COLUMNS])
        return rows

    def change_log_rows(self, limit: int = 2000) -> list[list]:
        rows = []
        for r in self.partnerships.values():
            for h in r.get("history", []):
                for c in h["changes"]:
                    rows.append([h["at"][:16].replace("T", " "), r.get("brand_name") or "", c["field"],
                                 _cell(c["from"]), _cell(c["to"])])
        rows.sort(key=lambda x: x[0], reverse=True)
        return [["When (UTC)", "Brand", "Field", "From", "To"]] + rows[:limit]

    def save(self, markdown_path: Path) -> None:
        """File mode only: write state.json, partnerships.csv and the Markdown table."""
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.state, indent=2, sort_keys=True, default=str))
        rows = self.table_rows()
        with open(self.dir / "partnerships.csv", "w", newline="") as f:
            csv.writer(f).writerows(rows)
        markdown_path.write_text(self.markdown())

    def markdown(self) -> str:
        recs = self.sorted_records()
        out = [
            "# Partnership tracker",
            "",
            f"Last sync: {self.state.get('last_run') or 'never'} (UTC). {len(recs)} partnership thread(s).",
            "",
            "Sender check: score 0 to 100 for how confidently the sender's address belongs to the brand. "
            "NA means the brand's real domain could not be established.",
            "",
        ]
        flagged = [r for r in recs if _risky(r)]
        if flagged:
            out += ["## Needs caution", ""]
            for r in flagged:
                v = r.get("verification", {})
                out.append(f"- **{r.get('brand_name') or 'Unknown brand'}**: {v.get('label')} ({v.get('score')}). "
                           + " ".join(v.get("reasons", [])[:3]))
            out.append("")
        out += ["## All partnerships", "",
                "| Brand | Company type | Location | Deal | Status | Deliverables | Dates | Compensation | Sender check | Last email |",
                "|---|---|---|---|---|---|---|---|---|---|"]
        for r in recs:
            v = r.get("verification", {})
            dates = " to ".join(x for x in (r.get("start_date"), r.get("end_date")) if x) or (r.get("deadlines_text") or "")
            cells = [
                f"[{r.get('brand_name') or 'Unknown'}](https://mail.google.com/mail/#all/{r['thread_id']})",
                r.get('company_type') or '',
                r.get("location") or "",
                r.get("partnership_type") or "",
                r.get("status") or "",
                "<br>".join(r.get("deliverables") or []),
                dates,
                fmt_comp(r),
                f"{v.get('score')} {v.get('label', '')}",
                (r.get("last_message_date") or "")[:10],
            ]
            out.append("| " + " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in cells) + " |")
        return "\n".join(out) + "\n"


def _cell(v) -> str:
    if isinstance(v, list):
        return "; ".join(map(str, v))
    return "" if v is None else str(v)


def _risky(r: dict) -> bool:
    return (r.get("verification") or {}).get("label") in ("Suspicious", "Likely scam")
