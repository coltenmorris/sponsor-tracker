"""Scheduled sync (once a day, noon Eastern): Gmail -> Claude extraction -> sender verification -> tracker files.

Run locally:   python -m tracker.main
Dry run:       python -m tracker.main --dry-run   (no files written, prints results)
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

import yaml

from .dates import fill_promised_drafts
from .emailparse import parse_thread, render_thread_for_llm, thread_chunks
from .extractor import Extractor
from .store import Store

ACCEPTED_STATUSES = {"Agreed", "Contract sent", "In progress", "Completed"}
# Bump whenever extraction improves in a way that should be applied to existing deals.
# Threads you've replied in (and accepted deals) read with an older version are re-read in full once.
EXTRACT_VERSION = 5
# Bump to re-read only accepted, unfinished deals (cheaper than EXTRACT_VERSION) when the
# deadline rules improve.
DEADLINE_VERSION = 2  # 2: draft_done / post_done flags
UNFINISHED_ACCEPTED = {"Agreed", "Contract sent", "In progress"}
# Long threads (careful_review_min_messages or more emails) are read in full, from scratch, with
# extra instructions and then audited in a second pass. Bump to re-read every long thread once.
CAREFUL_VERSION = 3
# Bump to re-read every accepted deal (finished ones too) once, for payment tracking.
PAYMENT_VERSION = 1  # 1: payment_status, invoiced_date, paid_date, payment_history
from .verify import verify_sender

ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger("tracker")
# GitHub Actions logs are PUBLIC on a public repo, so by default the run prints
# only counts. Set VERBOSE=1 when running on your own computer to see details.
VERBOSE = os.environ.get("VERBOSE") == "1"


def load_config(path: Path | None = None) -> dict:
    return yaml.safe_load((path or ROOT / "config.yaml").read_text())


def keyword_regex(words: list[str]) -> re.Pattern:
    return re.compile(r"\b(" + "|".join(re.escape(w).replace(r"\ ", r"\s+") for w in words) + r")", re.I)


def looks_like_partnership(msgs, me: str, kw: re.Pattern, exclude: list[str]) -> bool:
    inbound = [m for m in msgs if m.from_email != me]
    if not inbound:
        return False
    if all(any(x in m.from_email for x in exclude) for m in inbound):
        return False
    return any(kw.search(m.subject + "\n" + m.body[:5000]) for m in inbound)


def gmail_keyword_clause(words: list[str]) -> str:
    """Gmail search OR-group, e.g. (sponsor OR "brand deal" OR collab)."""
    return "(" + " OR ".join(f'"{w}"' if " " in w else w for w in words) + ")"


def brand_note(notes: dict | None, *texts: str) -> tuple[str, str] | None:
    """(note, hash) for the first brand in `notes` whose name appears, as whole words, in any of
    the given texts (brand name, sender name, subject)."""
    import hashlib

    for key, note in (notes or {}).items():
        words = re.findall(r"[a-z0-9]+", str(key).lower())
        if not words or not note:
            continue
        pat = re.compile(r"(?<![a-z0-9])" + r"\W*".join(map(re.escape, words)) + r"(?![a-z0-9])")
        if any(pat.search((t or "").lower()) for t in texts):
            note = str(note).strip()
            return note, hashlib.sha1(note.encode()).hexdigest()[:10]
    return None


def run(cfg: dict, gmail, extractor, store: Store, dry_run: bool = False, check_dns: bool = True,
        backfill_since: datetime | None = None, max_calls: int | None = None) -> dict:
    """One sync pass.

    backfill_since: historic sync. Search Gmail from this date (server-side keyword
    filter, so months of mail stay fast) instead of from the last run.
    """
    me = gmail.my_address()
    now = datetime.now(timezone.utc)
    if backfill_since:
        since = backfill_since
    elif store.state.get("last_run"):
        since = datetime.fromisoformat(store.state["last_run"]) - timedelta(minutes=cfg["lookback_overlap_minutes"])
    else:
        since = now - timedelta(days=cfg["initial_lookback_days"])
    query = f"after:{int(since.timestamp())} -in:chats"
    if not cfg.get("include_spam"):
        query += " -in:spam"
    limit = 2000
    if backfill_since:
        query += " " + gmail_keyword_clause(cfg["keywords"])
        limit = 10000
    cap = max_calls or cfg["max_llm_calls_per_run"]
    if VERBOSE:
        log.info("Account %s, searching: %s", me, query)

    listed = gmail.list_thread_ids(query, limit=limit) if backfill_since else gmail.list_thread_ids(query)
    carry = store.state.get("pending", [])  # errored or capped threads from last run
    refresh = {tid for tid, r in store.partnerships.items()
               if (r.get("i_replied") or r.get("status") in ACCEPTED_STATUSES)
               and r.get("extract_version", 0) < EXTRACT_VERSION}
    refresh |= {tid for tid, r in store.partnerships.items()
                if r.get("deadline_version", 0) < DEADLINE_VERSION
                and (r.get("status") in UNFINISHED_ACCEPTED
                     or any(isinstance(d, dict) and d.get("status") in UNFINISHED_ACCEPTED for d in r.get("deals") or []))}
    refresh |= {tid for tid, r in store.partnerships.items()
                if r.get("payment_version", 0) < PAYMENT_VERSION
                and (r.get("status") in ACCEPTED_STATUSES
                     or any(isinstance(d, dict) and d.get("status") in ACCEPTED_STATUSES for d in r.get("deals") or []))}
    careful_min = int(cfg.get("careful_review_min_messages") or 2)
    careful_chars = int(cfg.get("careful_review_max_chars") or 300000)
    refresh |= {tid for tid, r in store.partnerships.items()
                if (r.get("message_count") or 0) >= careful_min
                and r.get("careful_version", 0) < CAREFUL_VERSION}
    # A brand note that is new, changed or removed re-reads that brand's threads once.
    notes = cfg.get("brand_notes") or {}
    for tid, r in store.partnerships.items():
        bn = brand_note(notes, r.get("brand_name"))
        if (bn and r.get("note_hash") != bn[1]) or (not bn and r.get("note_hash")):
            refresh.add(tid)  # also when a note is removed, so the thread is read fresh without it
    thread_ids = list(dict.fromkeys(carry + sorted(refresh) + listed))
    pending: list[str] = []
    # Most important first, so the daily budget and call cap never hold back a live deal:
    # 0 deals that are agreed and still running, 1 tracked threads with new emails,
    # 2 new threads, 3 the backlog from earlier runs, 4 one-time re-reads.
    listed_set, carry_set = set(listed), set(carry)

    def priority(t: str) -> int:
        r = store.partnerships.get(t)
        if r and (r.get("status") in UNFINISHED_ACCEPTED or any(
                isinstance(d, dict) and d.get("status") in UNFINISHED_ACCEPTED for d in r.get("deals") or [])):
            return 0
        if t in listed_set:
            return 1 if r else 2
        return 3 if t in carry_set else 4
    thread_ids.sort(key=priority)
    kw = keyword_regex(cfg["keywords"])
    platforms = set(cfg.get("platform_domains", []))
    stats = {"seen": len(thread_ids), "llm_calls": 0, "new": 0, "updated": 0, "ignored": 0, "errors": 0}
    # Daily spending cap (New York days). Spend so far today is kept in the state file.
    budget = cfg.get("daily_budget_usd")
    day = now.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    spend = store.state.get("spend") or {}
    spent_before = float(spend.get("usd", 0)) if spend.get("day") == day else 0.0
    spent_start = getattr(extractor, "spent", 0.0)

    def spent_today() -> float:
        return spent_before + getattr(extractor, "spent", 0.0) - spent_start

    for i, tid in enumerate(thread_ids):
        if budget is not None and spent_today() >= float(budget):
            log.warning("Daily budget of $%.2f reached; %d thread(s) queued for the next run",
                        float(budget), len(thread_ids) - i)
            pending += thread_ids[i:]
            break
        if stats["llm_calls"] >= cap:
            log.warning("Hit max_llm_calls_per_run; %d thread(s) queued for next run", len(thread_ids) - i)
            pending += thread_ids[i:]
            break
        try:
            msgs = parse_thread(gmail.get_thread(tid))
            if not msgs:
                continue
            last = msgs[-1]
            prev = store.partnerships.get(tid)
            if prev and prev.get("last_message_id") == last.id and tid not in refresh:
                continue  # nothing new
            ign = store.ignored.get(tid)
            if ign and ign.get("last_message_id") == last.id:
                continue
            if not prev and not looks_like_partnership(msgs, me, kw, cfg.get("exclude_senders", [])):
                continue

            previous = {k: v for k, v in (prev or {}).items() if k not in ("history", "verification")} or None
            inbound0 = next((m for m in msgs if m.from_email != me), msgs[0])
            bn = brand_note(notes, (prev or {}).get("brand_name"), inbound0.from_name, msgs[0].subject)
            note = bn[0] if bn else None
            careful = len(msgs) >= careful_min
            if careful:
                # Long thread: read every email in full, from scratch, then audit the result.
                chunks = thread_chunks(msgs, me, max_chars=careful_chars, per_message=15000)
                if VERBOSE:
                    log.info("Careful read of a %d-email thread (%d part(s))", len(msgs), len(chunks))
                previous = None
                data = None
                timeline = None
                if len(chunks) == 1 and hasattr(extractor, "timeline"):
                    stats["llm_calls"] += 1
                    try:
                        timeline = extractor.timeline(chunks[0], now.date().isoformat()) or None
                    except Exception:
                        log.warning("Timeline pass failed for one thread; reading without it")
                for chunk in chunks:
                    stats["llm_calls"] += 1
                    before = data
                    data = extractor.extract(chunk, before, now.date().isoformat(), note=note, careful=True,
                                             **({"timeline": timeline} if timeline else {}))
                    keep_earlier_deals(data, before)
                if len(chunks) > 1 and len(data.get("deals") or []) > 1 and hasattr(extractor, "consolidate"):
                    stats["llm_calls"] += 1
                    data["deals"] = extractor.consolidate(data, now.date().isoformat(), note=note)
                if len(chunks) == 1 and hasattr(extractor, "audit"):
                    stats["llm_calls"] += 1
                    try:
                        checked = extractor.audit(chunks[0], data, now.date().isoformat(), note=note,
                                                  **({"timeline": timeline} if timeline else {}))
                        if checked.get("deals"):
                            data = checked
                    except Exception:
                        log.warning("Audit pass failed for one thread; keeping the first read")
            elif prev and tid not in refresh:
                # Ongoing deal, just a new reply: the record so far plus the latest emails is enough.
                stats["llm_calls"] += 1
                data = extractor.extract(render_thread_for_llm(msgs, me), previous, now.date().isoformat(), note=note)
            else:
                # First read or re-check: read the whole thread, part by part, oldest first, so
                # earlier deals in a long conversation are not missed.
                chunks = thread_chunks(msgs, me)
                if len(chunks) > 1 and VERBOSE:
                    log.info("Reading %d parts of a long thread", len(chunks))
                if prev and tid in refresh:
                    # re-checks start fresh, so old blended values do not leak back in
                    previous = None
                data = None
                for chunk in chunks:
                    stats["llm_calls"] += 1
                    before = data if data is not None else previous
                    data = extractor.extract(chunk, before, now.date().isoformat(), note=note)
                    keep_earlier_deals(data, before)
                if len(chunks) > 1 and data and len(data.get("deals") or []) > 1 and hasattr(extractor, "consolidate"):
                    # parts can name the same deal differently; merge them into one entry per real deal
                    stats["llm_calls"] += 1
                    data["deals"] = extractor.consolidate(data, now.date().isoformat(), note=note)
            keep_earlier_deals(data, previous if prev and tid not in refresh else None)
            drop_empty_deals(data)
            ensure_deals(data)

            enforce_acceptance(data)
            for deal in data.get("deals") or []:
                enforce_acceptance(deal)
            fix_waiting_status(data, last_from_me=last.from_email == me)
            # a draft date promised in the notes fills an empty draft due field
            fill_promised_drafts(data, ref=(last.date_iso or "")[:10] or None)

            if not data.get("is_partnership"):
                if prev:  # once tracked, keep tracking; just refresh
                    data["is_partnership"] = True
                else:
                    store.ignore(tid, last.id, data.get("reason_if_not"))
                    stats["ignored"] += 1
                    continue

            inbound = [m for m in msgs if m.from_email != me]
            ver = verify_sender(
                inbound,
                brand_name=data.get("brand_name") or "",
                official_domain=data.get("official_domain"),
                official_domain_source=data.get("official_domain_source", "unknown"),
                agency_domain=data.get("agency_domain"),
                red_flags=data.get("red_flags", []),
                platform_domains=platforms,
                check_dns=check_dns,
            ).as_dict()
            meta = {
                "subject": msgs[0].subject,
                "last_message_id": last.id,
                "last_message_date": last.date_iso,
                "message_count": len(msgs),
                "last_from_me": last.from_email == me,
                "i_replied": any(m.from_email == me for m in msgs),
                "extract_version": EXTRACT_VERSION,
                "deadline_version": DEADLINE_VERSION,
                "payment_version": PAYMENT_VERSION,
                "careful_version": CAREFUL_VERSION if len(msgs) >= careful_min else 0,
                "note_hash": bn[1] if bn else None,
            }
            changes = store.upsert(tid, data, ver, meta)
            stats["updated" if prev else "new"] += 1
            if VERBOSE:
                log.info("%s %s | %s | score=%s | %d change(s)", "UPDATED" if prev else "NEW",
                         data.get("brand_name"), data.get("status"), ver["score"], len(changes))

            if cfg.get("apply_gmail_labels") and not dry_run:
                apply_label(gmail, tid, ver, cfg["label_prefix"])
        except Exception as e:  # keep going; one bad thread should not kill the run
            stats["errors"] += 1
            pending.append(tid)
            # Error text can quote email content, so only print it when VERBOSE.
            if VERBOSE:
                log.exception("Thread %s failed: %s", tid, e)
            else:
                log.error("A thread failed (%s); it will be retried next run", type(e).__name__)

    store.state["pending"] = pending[:500]
    store.state["last_run"] = now.replace(microsecond=0).isoformat()
    store.state["spend"] = {"day": day, "usd": round(spent_today(), 6)}
    stats["spent_today_usd"] = round(spent_today(), 4)
    store.prune_ignored()
    return stats


DEAL_KEYS = ["partnership_type", "deliverables", "deliverable_items", "draft_due_date", "post_due_date",
             "start_date", "end_date", "deadlines_text", "compensation_amount", "compensation_currency",
             "compensation_type", "compensation_text", "status", "creator_accepted", "acceptance_evidence",
             "accepted_date"]


def keep_earlier_deals(data: dict | None, before: dict | None) -> None:
    """If an answer leaves out deals that were already known, keep them: append any earlier deals
    whose titles are missing, ahead of the new ones (deals are oldest first)."""
    if not data or not before:
        return
    old = [d for d in (before.get("deals") or []) if isinstance(d, dict)]
    new = [d for d in (data.get("deals") or []) if isinstance(d, dict)]
    if not old:
        return
    if not new:
        data["deals"] = old
        return
    titles = {(d.get("title") or "").strip().lower() for d in new}
    missing = [d for d in old if (d.get("title") or "").strip().lower() not in titles and d.get("title")]
    if missing:  # losing a real deal is worse than an occasional duplicate if the model renames one
        data["deals"] = missing + new


def drop_empty_deals(data: dict | None) -> None:
    """Remove deals with nothing in them (no pay, deliverables, dates or acceptance): they are
    placeholders, not deals."""
    if not data or not data.get("deals"):
        return
    def has_content(d):
        return any(d.get(k) for k in ("compensation_amount", "compensation_text", "deliverables", "deliverable_items",
                                       "start_date", "end_date", "draft_due_date", "post_due_date",
                                       "acceptance_evidence", "accepted_date"))
    kept = [d for d in data["deals"] if isinstance(d, dict) and has_content(d)]
    data["deals"] = kept


def ensure_deals(data: dict | None) -> None:
    """Never leave a partnership without a deals list: build one deal from the top-level fields."""
    if not data or not data.get("is_partnership") or data.get("deals"):
        return
    deal = {k: data.get(k) for k in DEAL_KEYS if k in data}
    deal["title"] = data.get("partnership_type") or "Deal"
    data["deals"] = [deal]


def enforce_acceptance(data: dict) -> None:
    """A deal only counts as accepted when the creator really agreed to price AND deliverables."""
    acc = data.get("creator_accepted")
    if acc == "Declined":
        data["status"] = "Declined"
    elif data.get("status") in ACCEPTED_STATUSES and acc != "Accepted":
        data["status"] = "Negotiating"
    elif acc == "Accepted" and data.get("status") not in ACCEPTED_STATUSES | {"Declined"}:
        data["status"] = "Agreed"


def fix_waiting_status(data: dict, last_from_me: bool) -> None:
    """Whoever sent the newest email decides who the deal is waiting on:
    your email last means it can't be waiting on you, the brand's email last means it
    can't be waiting on the brand."""
    deals = data.get("deals") or []
    for d in [data] + deals[-1:]:  # top level and the most recent deal
        if last_from_me and d.get("status") in ("Awaiting my reply", "New inquiry"):
            d["status"] = "Waiting on brand"
        elif not last_from_me and d.get("status") == "Waiting on brand":
            d["status"] = "Awaiting my reply"


def apply_label(gmail, tid: str, ver: dict, prefix: str) -> None:
    s = ver.get("score")
    bucket = "Unverified sender" if s == "NA" else ("Verified sender" if s >= 60 else
                                                    "Check sender" if s >= 40 else "Possible scam")
    family = [f"{prefix}/{b}" for b in ("Verified sender", "Check sender", "Possible scam", "Unverified sender")]
    gmail.set_thread_label(tid, f"{prefix}/{bucket}", family)


def rebuild_site(cfg: dict, store: Store, password: str) -> dict:
    """Build docs/ from the saved deals plus your edits (docs/edits.enc), then lock it."""
    from .site import build_site
    from .vault import lock_pages, page_key, placeholder_pages, read_edits, seal_json

    docs = ROOT / "docs"
    edits = read_edits(docs / "edits.enc", password)
    counts = build_site(store.sorted_records(), store.state.get("last_run"), docs,
                        move_to_unanswered=cfg.get("move_to_unanswered"),
                        quiet_after_days=int(cfg.get("counteroffer_quiet_after_days", 21)),
                        reply_after_days=int(cfg.get("needs_reply_unanswered_after_days", 21)),
                        fixed_deals=cfg.get("fixed_deals"), edits=edits)
    summary = counts.pop("_summary", None)
    if password:
        lock_pages(docs, password)  # publish only the password screen
        if summary is not None:
            (docs / "summary.enc").write_text(seal_json(summary, page_key(password)))  # for the homepage
    else:
        placeholder_pages(docs)  # never leave readable deal pages in docs/
        (docs / "summary.enc").unlink(missing_ok=True)
    if edits.get("_unreadable"):
        log.warning("docs/edits.enc could not be read with SITE_PASSWORD; your saved changes are not shown")
    log.info("Website rebuilt: %s", counts)
    return counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="preview only; save nothing")
    ap.add_argument("--config", type=Path)
    ap.add_argument("--since", help="historic sync: search from this date (YYYY-MM-DD, Eastern time)")
    ap.add_argument("--max-calls", type=int, help="override max_llm_calls_per_run for this run")
    ap.add_argument("--rebuild-site", action="store_true",
                    help="only rebuild the website from the saved deals and your edits (no Gmail, no AI calls)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    cfg = load_config(args.config)
    if args.rebuild_site:
        password = os.environ.get("SITE_PASSWORD", "")
        if os.environ.get("GITHUB_ACTIONS") == "true" and not password:
            log.error("The SITE_PASSWORD secret is not set, so the site can't be rebuilt.")
            return 1
        rebuild_site(cfg, Store(ROOT / "data"), password)
        return 0
    from .google_clients import Gmail, Sheet, credentials_from_env

    sheet_id = os.environ.get("GOOGLE_SHEET_ID", "").strip()
    in_repo = bool(cfg.get("save_deals_to_repo"))
    in_actions = os.environ.get("GITHUB_ACTIONS") == "true"
    if in_actions and not in_repo and not sheet_id:
        log.error("save_deals_to_repo is false, so deals are stored only in your Google Sheet, but the "
                  "GOOGLE_SHEET_ID secret is not set. Add it, or set save_deals_to_repo: true.")
        return 1
    password = os.environ.get("SITE_PASSWORD", "")
    if in_actions and in_repo and not password:
        log.error("The SITE_PASSWORD secret is not set. The repo is public, so deals are only saved and "
                  "published encrypted with it. Add it under Settings > Secrets and variables > Actions.")
        return 1

    creds = credentials_from_env()
    gmail = Gmail(creds)
    sheet = Sheet(creds, sheet_id) if sheet_id else None

    if in_repo or not sheet:
        store = Store(ROOT / "data")  # state in data/state.json (committed when save_deals_to_repo)
    else:
        store = Store(state=sheet.read_state())  # state in a hidden tab of the Sheet

    extractor = Extractor(model=os.environ.get("CLAUDE_MODEL") or cfg["model"],
                          careful_model=os.environ.get("CLAUDE_CAREFUL_MODEL") or cfg.get("careful_review_model"),
                          prices={k: tuple(v) for k, v in (cfg.get("model_prices") or {}).items()})
    since = None
    if args.since:
        from zoneinfo import ZoneInfo

        since = datetime.strptime(args.since.strip(), "%Y-%m-%d").replace(tzinfo=ZoneInfo("America/New_York"))
        log.info("Historic sync from %s", since.date())
    stats = run(cfg, gmail, extractor, store, dry_run=args.dry_run, backfill_since=since, max_calls=args.max_calls)
    log.info("Run stats: %s", stats)

    if args.dry_run:
        print(store.markdown())
        return 0

    if in_repo or not sheet:
        store.save(ROOT / "PARTNERSHIPS.md")  # the workflow commits these when save_deals_to_repo
        if in_repo:
            rebuild_site(cfg, store, password)
        log.info("Saved to data/ and PARTNERSHIPS.md")
    if sheet:
        try:
            tab = cfg.get("google_sheet_tab", "Partnerships")
            if not in_repo:
                sheet.write_state(store.to_json())  # the Sheet is the only copy of progress
            sheet.write_rows(tab, store.table_rows())
            sheet.write_rows("Change log", store.change_log_rows())
            sheet.format_header(tab)
            sheet.format_header("Change log")
            log.info("Google Sheet updated")
        except Exception as e:  # noqa: BLE001
            if not in_repo:
                raise
            log.error("Google Sheet update failed (repo files still saved): %s", type(e).__name__)
    return 1 if stats["errors"] and not (stats["new"] or stats["updated"]) and stats["llm_calls"] else 0


if __name__ == "__main__":
    sys.exit(main())
