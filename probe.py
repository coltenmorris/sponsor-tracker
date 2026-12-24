"""Temporary and read-only: how three conversations were filed after each sync, and which conversations changed
list without a new email. Prints codes, statuses and yes/no facts only: never a name, pay, date of a deal or email text."""
import copy, hashlib, json, os, re, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from tracker import main as tm, site, vault
from tracker.dates import fill_promised_drafts

PW = os.environ["SITE_PASSWORD"]
SNAPS = [("1219", "2026-12-19", "dd28d8a899abfcb56e265c4494205322496a0b2a"), ("1220a", "2026-12-20", "5764dc782fb4c3db7d334bee4079057fe6c1a229"),
         ("1220b", "2026-12-20", "df34eac64f02a07b74ff16f9d42c0936c0e099c3"), ("1221", "2026-12-21", "2fe36b9450449abbbd26c637cc6c494f388f4d46"),
         ("1222", "2026-12-22", "3e21c65bc5fcfc446cba61324402bd787846eee5"), ("1223", "2026-12-23", "40f084e815fec25d327e59c867e53c6dd8df17e6")]
WHO = {"b0788feae13a1ba1": "A", "093b558e42a22a28": "B", "6ce132089f91270a": "C"}
h = lambda s: hashlib.sha256(s.encode()).hexdigest()  # noqa: E731
code = lambda tid: WHO.get(h(tid)[:16]) or "x" + h(PW[:3] + tid)[:4]  # noqa: E731


def load(sha):
    url = f"https://raw.githubusercontent.com/coltenmorris/sponsor-tracker/{sha}/vault/state.json.enc"
    raw = vault.decrypt_bytes(urllib.request.urlopen(url, timeout=60).read(), PW)
    if raw[:2] == b"\x1f\x8b":
        import gzip
        raw = gzip.decompress(raw)
    return json.loads(raw)["partnerships"]


def rows_of(P, today, edits, cfg):
    recs = [fill_promised_drafts(copy.deepcopy(r)) for r in P.values()]
    rows = [d for r in recs for d in site.deal_rows(r)]
    site.apply_edits(rows, edits, site.deal_id)
    for r in rows:
        r["_told"] = (site.norm_status(r), r.get("creator_accepted"))
        site.assume_done(r, today)
        r["_section"] = site.classify(r, today)
        if r["_section"] == "discussion" and site.moved_to_unanswered(r, cfg.get("move_to_unanswered")):
            r["_section"] = "unanswered"
    return rows


def when(v, today):
    v = str(v or "")[:10]
    return "-" if len(v) != 10 else "past" if v < today else "today" if v == today else "ahead"


def about(r, today):
    t = r.get("title") or ""
    n = re.search(r"(\d)\s*of\s*(\d)", t)
    items = [i for i in r.get("deliverable_items") or [] if isinstance(i, dict)]
    return (f"#{r.get('deal_id')} {r['_told'][0]}/{r['_told'][1]} -> {r['_section']}"
            f" [amt={int(r.get('compensation_amount') is not None)} draft={when(r.get('draft_due_date'), today)} post={when(r.get('post_due_date'), today)}"
            f" end={when(r.get('end_date'), today)} acc_day={int(bool(r.get('accepted_date')))} proof={int(bool(r.get('acceptance_evidence')))}"
            f" items={'/'.join(when(i.get('draft_due'), today)[0] + when(i.get('post_due'), today)[0] + ('D' if i.get('draft_done') else '') + ('P' if i.get('post_done') else '') for i in items) or '-'}"
            f" pay={r.get('payment_status') or '-'} part={n.group(0) if n else '-'} package={int('package' in t.lower() or 'long' in t.lower())}"
            f" edit={'+'.join(sorted(r.get('_edit') or {})) or '-'}{' byhand' if r.get('fixed') else ''}]")


cfg = tm.load_config()
note = tm.brand_note(cfg.get("brand_notes") or {}, "Dr. Althea")
shared = tm.edit_store(cfg)
txt = tm.load_edits_text(shared)
edits = vault.open_json(txt, vault.page_key(PW)) if txt else {}
print("edits read:", bool(edits), "deals edited:", len((edits or {}).get("deals") or {}))
with ThreadPoolExecutor(3) as ex:
    states = list(ex.map(lambda s: load(s[2]), SNAPS))
seen_hist = {}
for (name, day, _), P in zip(SNAPS, states):
    rows = rows_of(P, day, edits, cfg)
    count = {}
    for r in rows:
        count[r["_section"]] = count.get(r["_section"], 0) + 1
    print(f"\n== {name}: {len(P)} conversations {dict(sorted(count.items()))}")
    for tid, rec in P.items():
        c = code(tid)
        if len(c) > 1:
            continue
        waited = (date.fromisoformat(day) - date.fromisoformat(rec["last_message_date"][:10])).days
        print(f" {c}: emails={rec.get('message_count')} days_since_last={waited} last_from_me={rec.get('last_from_me')} v={rec.get('extract_version')}/{rec.get('careful_version')}"
              f" note={'current' if note and rec.get('note_hash') == note[1] else 'other' if rec.get('note_hash') else 'none'}"
              f" full_read={str(rec.get('full_read_at'))[:16]} read_to_end={rec.get('full_read_upto') == rec.get('last_message_id')} notes={len(rec.get('email_notes') or [])}"
              f" top={rec.get('status')}/{rec.get('creator_accepted')}")
        for r in rows:
            if r.get("thread_id") == tid:
                print("    ", about(r, day))
        hist = rec.get("history") or []
        for e in hist[seen_hist.get(tid, max(len(hist) - 3, 0)):]:
            ch = [f"{x['field']}:{x['from']}>{x['to']}" if x["field"] in ("status", "creator_accepted", "deal_count") else x["field"] for x in e["changes"]]
            print("      change", e["at"][:16], ", ".join(ch))
        seen_hist[tid] = len(hist)

print("\n== changed list with no new email (both judged on the later day)")
for ((n0, _, _), P0), ((n1, d1, _), P1) in zip(zip(SNAPS, states), list(zip(SNAPS, states))[1:]):
    a, b = {}, {}
    for out, P in ((a, P0), (b, P1)):
        for r in rows_of(P, d1, edits, cfg):
            out.setdefault(r["thread_id"], []).append(r)
    reread = 0
    for tid, rec in P1.items():
        was = P0.get(tid)
        if not was or was.get("last_message_id") != rec.get("last_message_id"):
            continue
        reread += was.get("updated_at") != rec.get("updated_at")
        s0, s1 = sorted(r["_section"] for r in a[tid]), sorted(r["_section"] for r in b[tid])
        if s0 != s1:
            waited = (date.fromisoformat(d1) - date.fromisoformat(rec["last_message_date"][:10])).days
            print(f" {n0}>{n1} {code(tid)} days_since_last={waited} mine_last={rec.get('last_from_me')}: {[r['_told'] for r in a[tid]]} {s0} -> {[r['_told'] for r in b[tid]]} {s1}")
    print(f" {n0}>{n1}: {reread} conversations re-read without a new email")

print("\n== on 2026-12-23: every agreed deal, and every one in discussion")
for r in rows_of(states[-1], "2026-12-23", edits, cfg):
    if r["_section"] in ("accepted", "past", "discussion"):
        waited = (date(2026, 12, 23) - date.fromisoformat(r["last_message_date"][:10])).days
        print(f" {r['_section']:10} {code(r['thread_id'])} days_since_last={waited} mine_last={r.get('last_from_me')}", about(r, "2026-12-23"))
