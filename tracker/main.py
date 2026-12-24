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

from . import notes as email_notes
from .changes import COPIED, bare, hold_standing, join_repeats, slim
from .deals import assign_ids, reconcile
from .dates import fill_promised_drafts, pacific, tidy_dates
from .attachments import read_attachments
from .emailparse import parse_thread, render_thread_for_llm, thread_chunks, tokens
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


def is_live(r: dict | None) -> bool:
    """An accepted deal that is still running."""
    return bool(r) and (r.get("status") in UNFINISHED_ACCEPTED or any(
        isinstance(d, dict) and d.get("status") in UNFINISHED_ACCEPTED for d in r.get("deals") or []))


# Conversations (careful_review_min_messages or more emails) get a second look after their full read.
# Bump to read every one of them again once.
CAREFUL_VERSION = 3
# Bump to re-read every accepted deal (finished ones too) once, for payment tracking.
ATTACH_VERSION = 1   # 1: relevant attachments (invoices, contracts, briefs) are read too
PAYMENT_VERSION = 1  # 1: payment_status, invoiced_date, paid_date, payment_history
from .verify import recheck_all, verify_sender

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
    query = f"after:{int(since.timestamp())} -in:chats -in:drafts"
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
    part_tokens = int(cfg.get("max_tokens_per_read") or 75000)
    refresh |= {tid for tid, r in store.partnerships.items()
                if (r.get("message_count") or 0) >= careful_min
                and r.get("careful_version", 0) < CAREFUL_VERSION}
    # One time: deals you replied to are checked for attachments; only those with a relevant one
    # (invoice, contract, brief...) are read again, the rest are just marked as checked.
    attach_check = {tid for tid, r in store.partnerships.items()
                    if (r.get("i_replied") or r.get("status") in ACCEPTED_STATUSES)
                    and r.get("attach_version", 0) < ATTACH_VERSION} - refresh
    refresh |= attach_check
    # A brand note that is new, changed or removed re-reads that brand's threads once.
    notes = cfg.get("brand_notes") or {}
    for tid, r in store.partnerships.items():
        bn = brand_note(notes, r.get("brand_name"))
        if (bn and r.get("note_hash") != bn[1]) or (not bn and r.get("note_hash")):
            refresh.add(tid)  # also when a note is removed, so the thread is read fresh without it
    recheck = weekly_recheck(cfg, store, now) - refresh
    for_notes: set[str] = set()
    newest = lambda tids: sorted(tids, key=lambda t: store.partnerships[t].get("last_message_date") or "", reverse=True)  # noqa: E731
    if cfg.get("notes_for_saved_deals"):  # once, a few per sync: conversations read before every email had a note
        without = newest(tid for tid, r in store.partnerships.items() if r.get("i_replied") and not r.get("full_read_upto") and tid not in refresh)
        for_notes = set(without[:int(cfg.get("notes_per_run") or len(without))]) - recheck
        recheck |= for_notes
    thread_ids = list(dict.fromkeys(carry + sorted(refresh) + listed + newest(recheck)))
    pending: list[str] = []
    # Most important first, so the daily budget and call cap never hold back a live deal:
    # 0 deals that are agreed and still running, 1 tracked threads with new emails,
    # 2 new threads, 3 the backlog from earlier runs, 4 one-time re-reads.
    listed_set, carry_set = set(listed), set(carry)

    def priority(t: str) -> int:
        r = store.partnerships.get(t)
        if t in recheck and t not in listed_set and t not in carry_set:
            return 5  # the weekly re-check waits until all new email is read
        if is_live(r):
            return 0
        if t in listed_set:
            return 1 if r else 2
        return 3 if t in carry_set else 4
    thread_ids.sort(key=priority)
    kw = keyword_regex(cfg["keywords"])
    platforms = set(cfg.get("platform_domains", []))
    # facts: amounts, dates, percentages and lengths of time in the emails read; facts_added: the ones
    # Claude's answers left out, kept word for word instead
    stats = {"seen": len(thread_ids), "llm_calls": 0, "new": 0, "updated": 0, "ignored": 0, "errors": 0,
             "facts": 0, "facts_added": 0}
    # Daily spending cap (New York days). Spend so far today is kept in the state file.
    budget = cfg.get("daily_budget_usd")
    day = now.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    spend = store.state.get("spend") or {}
    spent_before = float(spend.get("usd", 0)) if spend.get("day") == day else 0.0
    spent_start = getattr(extractor, "spent", 0.0)

    def spent_today() -> float:
        return spent_before + getattr(extractor, "spent", 0.0) - spent_start

    held = {"usd": 0.0, "threads": 0}  # estimated cost of threads being read, threads that did not fit

    def reserve(cost: float) -> bool:
        """Set aside a thread's estimated cost before reading it, so threads read side by side
        can't overshoot the daily budget together."""
        if budget is not None and cost and spent_today() + held["usd"] + cost > float(budget):
            return False
        held["usd"] += cost
        return True

    def estimate(calls: list[tuple[int, int]]) -> float:
        """Estimated dollars for calls of (tokens sent, tokens answered). Capped below the daily
        budget, so one very long thread can still be read on a quiet day."""
        if budget is None or not hasattr(extractor, "estimate"):
            return 0.0
        return min(sum(extractor.estimate(c, o) for c, o in calls), 0.7 * float(budget))

    stopped = None  # why Claude calls stopped for this run (budget or call cap)

    def gate(tid: str) -> bool:
        """Whether to look at this thread now. Once the budget or call cap is hit, only threads
        that still need the free attachment check are looked at; the rest wait for the next run."""
        nonlocal stopped
        if not stopped and budget is not None and spent_today() >= float(budget):
            stopped = f"Daily budget of ${float(budget):.2f} reached"
        if not stopped and stats["llm_calls"] >= cap:
            stopped = "Hit max_llm_calls_per_run"
        if stopped and tid not in attach_check:
            pending.append(tid)
            return False
        return True

    def handle(tid: str) -> None:
        reserved = 0.0
        try:
            msgs = parse_thread(gmail.get_thread(tid))
            if not msgs:
                return
            last = msgs[-1]
            prev = store.partnerships.get(tid)
            if prev and prev.get("last_message_id") == last.id and tid not in refresh and tid not in recheck:
                return  # nothing new
            ign = store.ignored.get(tid)
            if ign and ign.get("last_message_id") == last.id:
                return
            if not prev and not looks_like_partnership(msgs, me, kw, cfg.get("exclude_senders", [])):
                return

            # What to read. A pitch you have not replied to gets the light read. A conversation gets one
            # full read when it starts; after that only its new emails are read, laid over the saved
            # record. Once a week a running deal is checked against its whole thread.
            ids = [m.id for m in msgs]
            new_from = ids.index(prev["last_message_id"]) + 1 if prev and prev.get("last_message_id") in ids else None
            light = (hasattr(extractor, "pitch") and not any(m.from_email == me for m in msgs)
                     and (not prev or bool(prev.get("light"))))
            if tid in refresh or (prev and prev.get("light") and not light):
                new_from = None  # everything, from scratch
            check = tid in recheck and new_from is not None
            nothing_new = tid in for_notes and new_from == len(msgs)
            if check:
                ask = email_notes.needed(msgs, 0, prev.get("email_notes"))
                need = estimate([(sum(tokens(m.body[:15000]) for m in msgs) + tokens(str(slim(prev))), 500 + 90 * len(ask))])
                if reserve(need):
                    reserved = need
                elif new_from == len(msgs):
                    return  # no room today; still due, so the next run tries again
                else:
                    check = False  # read just the new emails instead
            start = 0 if check or new_from is None else new_from  # the first email to read
            n_files = read_attachments(msgs[start:], gmail.get_attachment) if hasattr(gmail, "get_attachment") else 0
            if n_files and VERBOSE:
                log.info("Read %d attached file(s)", n_files)
            if tid in attach_check and prev and prev.get("last_message_id") == last.id and not n_files:
                prev["attach_version"] = ATTACH_VERSION  # nothing attached worth reading; no new read needed
                return
            if stopped:  # this one needs Claude; the attachment check above was free
                pending.append(tid)
                return

            saved = {k: v for k, v in (prev or {}).items() if k not in ("history", "verification", "next_deal_id", "full_read_at")} or None
            inbound0 = next((m for m in msgs if m.from_email != me), msgs[0])
            bn = brand_note(notes, (prev or {}).get("brand_name"), inbound0.from_name, msgs[0].subject)
            note = bn[0] if bn else None
            in_depth = len(msgs) >= careful_min
            had = (prev or {}).get("email_notes") or []
            ask = email_notes.needed(msgs, start, had if check else None)  # emails Claude writes a note for
            update = start > 0
            if light or update:
                text = render_thread_for_llm(msgs, me, start=start if light else start - 1)
                calls = [(tokens(text) + (tokens(str(slim(saved))) if update else 0), 500 if light else 400 + 90 * len(ask))]
            else:
                parts = thread_chunks(msgs, me, max_tokens=part_tokens)
                check = check and len(parts) == 1 and hasattr(extractor, "audit")
                calls = [(tokens(p), 1200 + 90 * len(ask)) for p in parts]
                if not check and in_depth and len(parts) == 1:
                    calls += [(calls[0][0] + 1200, 500)]
            if not reserved:
                cost = estimate(calls)
                if not reserve(cost):
                    pending.append(tid)
                    held["threads"] += 1
                    return
                reserved = cost

            today = now.date().isoformat()
            mode = "update"  # how the answer is lined up with the saved deals (see deals.reconcile)
            stats["llm_calls"] += 1
            if light:
                data = extractor.pitch(text, today, **({"previous": saved} if update else {}))
                mode = "fresh"  # a pitch is always one deal
            elif update:
                # Only the new emails, with the one before for context; the record carries the rest.
                if VERBOSE:
                    log.info("Reading %d new email(s) of a tracked thread", len(msgs) - start)
                data = extractor.extract(text, saved, today, note=note, new=(start + 1, len(msgs)),
                                         earlier=email_notes.earlier(msgs, had, start - 1), notes_for=ask)
            elif check:
                data = extractor.audit(parts[0], saved, today, note=note, notes_for=ask)
                mode = "recheck"
            else:
                # The whole thread, from scratch (old mistakes do not leak back in), then a second look.
                mode = "fresh" if tid in refresh or (prev or {}).get("light") else "recheck"
                data = {k: prev[k] for k in BRAND_FACTS if prev.get(k)} if prev else None
                for i, p in enumerate(parts):
                    stats["llm_calls"] += i > 0
                    data = extractor.extract(p, data or None, today, note=note, careful=in_depth,
                                             notes_for=[n for n in ask if f"--- Email #{n} of" in p])
                if len(parts) > 1 and len(data.get("deals") or []) > 1 and hasattr(extractor, "consolidate"):
                    # parts can name the same deal differently; merge them into one entry per real deal
                    stats["llm_calls"] += 1
                    data["deals"] = extractor.consolidate(data, today, note=note)
                elif len(parts) == 1 and in_depth and data.get("is_partnership") and hasattr(extractor, "audit"):
                    stats["llm_calls"] += 1
                    try:
                        checked = extractor.audit(parts[0], data, today, note=note)
                        if checked.get("deals"):
                            data = checked
                    except Exception:
                        log.warning("The second look failed for one thread; keeping the first read")
            written = datetime.fromisoformat(last.date_iso).date() if last.date_iso else now.date()
            tidy_dates(data, written)
            # numbers from before a pitch became a conversation start over (its one deal was number 0)
            known = None if prev and prev.get("light") and not light else prev
            reconcile(data, known, mode)
            drop_empty_deals(data)
            ensure_deals(data)
            if light:
                for d in data.get("deals") or []:
                    d["deal_id"] = 0  # a pitch is always one deal
            next_deal_id = assign_ids(data, known)
            if nothing_new:  # read again for its notes: details only
                hold_standing(data, prev)

            enforce_acceptance(data)
            for deal in data.get("deals") or []:
                enforce_acceptance(deal)
            fix_waiting_status(data, last_from_me=last.from_email == me)
            join_repeats(data)
            # a draft date promised in the notes fills an empty draft due field
            fill_promised_drafts(data, ref=written.isoformat())

            entries, found, added = email_notes.build(msgs, me, had, data.pop("notes", None), data, start, pitch=light)
            stats["facts"] += found
            stats["facts_added"] += added

            if not data.get("is_partnership"):
                if prev:  # once tracked, keep tracking; just refresh
                    data["is_partnership"] = True
                else:
                    store.ignore(tid, last.id, data.get("reason_if_not"))
                    stats["ignored"] += 1
                    return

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
                agency_name=data.get("agency_name"),
            ).as_dict()
            meta = {
                "subject": msgs[0].subject,
                "last_message_id": last.id,
                "last_message_date": pacific(last.date_iso),
                "message_count": len(msgs),
                "last_from_me": last.from_email == me,
                "i_replied": any(m.from_email == me for m in msgs),
                "extract_version": EXTRACT_VERSION,
                "deadline_version": DEADLINE_VERSION,
                "payment_version": PAYMENT_VERSION,
                "attach_version": ATTACH_VERSION,
                "careful_version": CAREFUL_VERSION if (len(msgs) >= careful_min or light) else 0,
                "light": light,
                "next_deal_id": next_deal_id,
                "full_read_at": now.isoformat() if not start and not light else (prev or {}).get("full_read_at"),
                "full_read_upto": last.id if not start and not light else (prev or {}).get("full_read_upto"),
                "email_notes": entries,
                "contact": f"{inbound[-1].from_name} <{inbound[-1].from_email}>".strip() if inbound else None,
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
        finally:
            held["usd"] -= reserved

    batcher = getattr(extractor, "batcher", None)
    if batcher is None:
        for tid in thread_ids:
            if gate(tid):
                handle(tid)
    else:
        # Batch mode: threads are read side by side in waves, and each round of Claude calls
        # goes out as one Message Batch (half price). The budget is checked between waves.
        import time as _time

        wave = max(1, int(cfg.get("batch_wave_size") or 15))
        limit = float(cfg.get("batch_time_limit_minutes") or 80) * 60
        t0 = _time.monotonic()
        todo = list(thread_ids)
        while todo:
            if _time.monotonic() - t0 > limit:
                log.warning("Batch time limit reached; %d thread(s) queued for the next run", len(todo))
                pending.extend(todo)
                break
            group = []
            while todo and len(group) < wave:
                tid = todo.pop(0)
                if gate(tid):
                    group.append(tid)
            batcher.run_all([(lambda t=t: handle(t)) for t in group])

    if stopped:
        log.warning("%s; %d thread(s) queued for the next run", stopped, len(pending))
    if held["threads"]:
        log.warning("%d thread(s) queued for the next run to stay within the daily budget", held["threads"])
    store.state["pending"] = pending[:500]
    store.state["last_run"] = now.replace(microsecond=0).isoformat()
    store.state["spend"] = {"day": day, "usd": round(spent_today(), 6)}
    stats["spent_today_usd"] = round(spent_today(), 4)
    if getattr(extractor, "used", None):
        log.info("Claude: %s", "; ".join(
            f"{kind} {u['calls']} call{'s' if u['calls'] != 1 else ''}, {u['in']:,} in, {u['out']:,} out, ${u['usd']:.4f}"
            for kind, u in extractor.used.items()))
    store.prune_ignored()
    return stats


def weekly_recheck(cfg: dict, store: Store, now: datetime) -> set[str]:
    """Live accepted deals due for a full re-read, longest-waiting first, a few per run at most.
    Everyday reads only see new emails; this catches anything they got wrong or missed."""
    days = int(cfg.get("recheck_live_deals_days") or 0)
    if not days:
        return set()
    cutoff = (now - timedelta(days=days)).isoformat()
    active = (now - timedelta(days=int(cfg.get("recheck_active_within_days") or 60))).isoformat()
    due = [(r.get("full_read_at") or "", tid) for tid, r in store.partnerships.items()
           if is_live(r) and (r.get("full_read_at") or "") < cutoff and (r.get("last_message_date") or "") > active
           # nothing came in since the last full read: there is nothing the quick reads could have missed
           and not (r.get("full_read_upto") and r["full_read_upto"] == r.get("last_message_id"))]
    return {tid for _, tid in sorted(due)[:int(cfg.get("recheck_per_run") or 1)]}


# Known about the brand before a conversation starts, so the first full read does not write it again
BRAND_FACTS = ["brand_name", "official_domain", "official_domain_source", "agency_name", "agency_domain", "company_type", "location"]


def drop_empty_deals(data: dict | None) -> None:
    """Remove new entries that are only a name and a status: they are placeholders, not deals.
    A saved deal stays, and so does a thread's only one."""
    deals = [d for d in (data or {}).get("deals") or [] if isinstance(d, dict)]
    if deals:
        data["deals"] = [d for d in deals if d.get("deal_id") is not None or not bare(d)] or deals[-1:]


def ensure_deals(data: dict | None) -> None:
    """Never leave a partnership without a deals list: build one deal from the top-level fields."""
    if not data or not data.get("is_partnership") or data.get("deals"):
        return
    deal = {k: data.get(k) for k in COPIED if k in data}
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


EDITS_REPO = "coltenmorris/sponsor-tracker-edits"


def edit_store(cfg: dict) -> dict | None:
    """Where the deal pages save your changes. With the EDITS_TOKEN secret set, changes go to a
    small private repo that holds nothing but the encrypted edits file, and the token is built
    into the (encrypted) pages, so anyone with the site password can save without a GitHub
    account. Without it, each device needs its own GitHub token (the older way)."""
    token = os.environ.get("EDITS_TOKEN", "").strip()
    if not token:
        return None
    return {"repo": (cfg.get("edits_repo") or EDITS_REPO).strip(), "token": token}


def fetch_shared_edits(store: dict) -> str | None:
    """The encrypted edits file from the edits repo; None if it has no edits yet."""
    import urllib.error
    import urllib.request

    req = urllib.request.Request(f"https://api.github.com/repos/{store['repo']}/contents/edits.enc",
                                 headers={"Authorization": f"Bearer {store['token']}",
                                          "Accept": "application/vnd.github.raw",
                                          "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read().decode()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise RuntimeError(f"GitHub answered {e.code} for {store['repo']}/edits.enc. Check that the "
                           "EDITS_TOKEN secret can read and write that repo's contents.") from e


def load_edits_text(store: dict | None) -> str | None:
    """Your saved changes: from the edits repo if set up, else docs/edits.enc (the older place)."""
    legacy = ROOT / "docs" / "edits.enc"
    if store:
        text = fetch_shared_edits(store)
        if text is not None:
            return text
    return legacy.read_text() if legacy.exists() else None


def rebuild_site(cfg: dict, store: Store, password: str, edits_text: str | None = None,
                 shared: dict | None = None) -> dict:
    """Build docs/ from the saved deals plus your edits, then lock it."""
    import hashlib
    import json

    from . import reels as ig
    from .site import build_site
    from .vault import lock_pages, open_json, page_key, placeholder_pages, seal_json

    docs = ROOT / "docs"
    edits: dict = {}
    if edits_text and password:
        try:
            edits = open_json(edits_text, page_key(password))
        except Exception:  # wrong password or damaged file; never crash over it
            edits = {"_unreadable": True}
        if not isinstance(edits, dict):
            edits = {}
    reels = ig.fetch_reels()
    counts = build_site(recheck_all(store.sorted_records(), set(cfg.get("platform_domains", []))), store.state.get("last_run"), docs,
                        move_to_unanswered=cfg.get("move_to_unanswered"),
                        quiet_after_days=int(cfg.get("counteroffer_quiet_after_days", 21)),
                        reply_after_days=int(cfg.get("needs_reply_unanswered_after_days", 14)),
                        agreed_quiet_after_days=int(cfg.get("agreed_quiet_after_days", 30)),
                        fixed_deals=cfg.get("fixed_deals"), edits=edits, reels=reels,
                        edit_store=shared if password else None)  # the token only ever goes in locked pages
    summary = counts.pop("_summary", None)
    if password:
        lock_pages(docs, password)  # publish only the password screen
        if summary is not None:
            (docs / "summary.enc").write_text(seal_json(summary, page_key(password)))  # for the homepage
    else:
        placeholder_pages(docs)  # never leave readable deal pages in docs/
        (docs / "summary.enc").unlink(missing_ok=True)
    ads = ig.ads_file(edits)
    if password and ads is not None:  # reel ids and brand names only, for the analytics site
        (docs / "ads.json").write_text(json.dumps(ads, indent=1, ensure_ascii=False) + "\n")
    seen = ROOT / "vault" / "edits_seen.txt"
    seen.parent.mkdir(exist_ok=True)
    seen.write_text(hashlib.sha256((edits_text or "").encode()).hexdigest() + "\n" + ig.digest(reels) + "\n")
    if edits.get("_unreadable"):
        log.warning("Your saved changes could not be read with SITE_PASSWORD; they are not shown")
    log.info("Website rebuilt: %s", counts)
    return counts


def anything_new(edits_text: str | None) -> bool:
    """Whether a change was saved, or a reel posted, since the pages were last built."""
    import hashlib

    from .reels import digest as reels_digest, fetch_reels

    seen = ROOT / "vault" / "edits_seen.txt"
    digest = hashlib.sha256((edits_text or "").encode()).hexdigest()
    if not seen.exists():
        return True
    was = (seen.read_text().split() + ["", ""])[:2]
    now = reels_digest(fetch_reels())  # empty if they can't be read; the next check tries again
    return was[0] != digest or now not in ("", was[1])


def rebuild_from_edits(cfg: dict, store: Store, password: str, only_if_changed: bool = False) -> int:
    shared = edit_store(cfg)
    edits_text = load_edits_text(shared)
    if only_if_changed and not anything_new(edits_text):
        log.info("No new changes saved from the site and no new reels; nothing to rebuild.")
        return 0
    rebuild_site(cfg, store, password, edits_text, shared)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="preview only; save nothing")
    ap.add_argument("--config", type=Path)
    ap.add_argument("--since", help="historic sync: search from this date (YYYY-MM-DD, Eastern time)")
    ap.add_argument("--max-calls", type=int, help="override max_llm_calls_per_run for this run")
    ap.add_argument("--rebuild-site", action="store_true",
                    help="only rebuild the website from the saved deals and your edits (no Gmail, no AI calls)")
    ap.add_argument("--edits-changed", action="store_true",
                    help="print run=yes if the website needs a rebuild, else run=no")
    ap.add_argument("--if-edits-changed", action="store_true",
                    help="with --rebuild-site: skip unless someone saved a change since the last build")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    cfg = load_config(args.config)
    if args.edits_changed:
        print("run=" + ("yes" if anything_new(load_edits_text(edit_store(cfg))) else "no"))
        return 0
    if args.rebuild_site:
        password = os.environ.get("SITE_PASSWORD", "")
        if os.environ.get("GITHUB_ACTIONS") == "true" and not password:
            log.error("The SITE_PASSWORD secret is not set, so the site can't be rebuilt.")
            return 1
        return rebuild_from_edits(cfg, Store(ROOT / "data"), password, args.if_edits_changed)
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
                          prices={k: tuple(v) for k, v in (cfg.get("model_prices") or {}).items()},
                          batch=bool(cfg.get("use_batch_api")) and not args.dry_run)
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
            shared = edit_store(cfg)
            try:
                edits_text = load_edits_text(shared)
            except Exception as e:  # don't lose this sync over it; the hourly rebuild catches up
                log.warning("Could not read your saved changes: %s", e)
                legacy = ROOT / "docs" / "edits.enc"
                edits_text = legacy.read_text() if legacy.exists() else None
            rebuild_site(cfg, store, password, edits_text, shared)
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
