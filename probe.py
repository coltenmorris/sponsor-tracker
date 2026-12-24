"""Temporary and read-only: what today's email sync changed, and what in the live data does not add up.
Codes, list names, statuses and counts only: never a name, amount or email text. Removed again afterwards."""
import hashlib, json, os, re, sys, tempfile
from collections import Counter
from datetime import date
from pathlib import Path

SALT = os.environ.get("SALT", "x")
WHO = {"f328dd5b14422f0c": "p01", "eb591462e408630b": "p02", "30d947febcd11663": "p03", "a4e518ade7a06409": "p04", "d9ea89adf50bdb53": "p05", "8bf9636d0bfc2d3e": "p06", "fbf6243ee6680548": "p07", "e45a6c01426ffcf9": "p08", "24a123f716281264": "p09", "f1a15a4b165077e6": "p10", "bb5d061a2fc4e86d": "p11", "4bf8cc789734fd7b": "p12", "d76f5c5db7344a24": "p13", "25f0e3d6dd00e552": "p14", "7726f8c1b4ab2597": "p15", "e1cf14865b476d63": "p16", "ff897910fbe96c4f": "p17", "d42a452935740760": "p18", "6fd7df82750b1907": "p19", "fdcc254d33c6b245": "p20", "bba9244899523f09": "p21", "5f70af315543203c": "p22", "8485b83b060a5405": "p23", "3a345b0d9ec5ed61": "p24", "c60fcc849f8af520": "p25", "53a9ed3da75a8a17": "p26", "a9c190699a73c119": "p27", "c9a65bac369dd2f5": "p28", "ba294ee06895f5ed": "p29", "4ce5b0b6fe483f5e": "T", "d6aa6ffef9cc7784": "D", "a1156b79bc7e20ea": "E", "b0788feae13a1ba1": "A", "03d2e223cc0090bc": "F", "6ce132089f91270a": "C", "093b558e42a22a28": "B", "865561f95acf2de4": "G", "a99874afb0594f8b": "H", "3da3e392bf119629": "I", "fe612ced8646e13b": "J", "c6465dd13206befb": "K"}  # letters for a few known conversations
OWN = re.compile(r"winter\s*scopex|^winter$", re.I)
NONAME = re.compile(r"^(unknown|unnamed|not stated|unspecified|n/?a)\b|^$", re.I)


def load(root, day=None):
    import yaml
    from tracker import main as tm, reels as ig, site, vault, payments as pay
    from tracker.store import Store
    cfg = yaml.safe_load(Path("config.yaml").read_text())
    state = json.loads((Path(root) / "data/state.json").read_text())
    store = Store(state=state)
    pw = os.environ.get("SITE_PASSWORD") or ""
    txt = tm.load_edits_text(tm.edit_store(cfg)) if pw else ""
    edits = vault.open_json(txt, vault.page_key(pw)) if txt else {}
    reels, keep = ig.fetch_reels(), {}
    real_link, real_money = site.link_brand_deals, site.money_summary
    site.link_brand_deals = lambda rows, d1, d2: (keep.update(rows=rows), real_link(rows, d1, d2))[1]
    site.money_summary = lambda *a, **k: (keep.update(money=real_money(*a, **k)), keep["money"])[1]
    try:
        with tempfile.TemporaryDirectory() as t:
            c = site.build_site(tm.recheck_all(store.sorted_records(), set(cfg.get("platform_domains", []))), state.get("last_run"), Path(t), today=day,
                                move_to_unanswered=cfg.get("move_to_unanswered"), quiet_after_days=21, reply_after_days=14, agreed_quiet_after_days=30,
                                fixed_deals=cfg.get("fixed_deals"), edits=edits, reels=reels)
    finally:
        site.link_brand_deals, site.money_summary = real_link, real_money
    return state, keep["rows"], c, keep["money"], edits, site, pay, ig, reels


def code(t):
    return WHO.get(hashlib.sha256(t.encode()).hexdigest()[:16]) or hashlib.sha256((SALT + t).encode()).hexdigest()[:5]


def ago(v, today):
    try:
        return (today - date.fromisoformat(str(v)[:10])).days
    except ValueError:
        return None


def moves(old, new):
    _, a, ca, *_ = load(old)
    _, b, cb, _, _, site, *_ = load(new)
    show = lambda c: {k: c[k] for k in ("accepted", "past", "discussion", "unanswered", "declined", "quiet")}  # noqa: E731
    print("lists before:", show(ca), "\nlists after: ", show(cb))
    key = lambda r: f"{code(r['thread_id'])}#{r.get('deal_id')}"  # noqa: E731
    A, B = ({key(r): r for r in x} for x in (a, b))
    kinds = Counter()
    for k in sorted({*A, *B}):
        p, q = A.get(k), B.get(k)
        fresh = not p or not q or (p.get("last_message_id") or p.get("last_message_date")) != (q.get("last_message_id") or q.get("last_message_date"))
        was, now = p and (p["_section"], site.norm_status(p)), q and (q["_section"], site.norm_status(q))
        if was == now:
            continue
        kinds["new conversation or deal" if not p else "gone" if not q else ("moved after a new email" if fresh else "MOVED WITHOUT A NEW EMAIL") if was[0] != now[0] else "same list, new status"] += 1
        if p and (not q or was[0] != now[0]):
            print("  ", k, was, "->", now, "| new email:", fresh, "| days since last email", ago((q or p).get("last_message_date"), date.fromisoformat(site._today())))
    print("changes:", dict(kinds))


def look(root):
    state, rows, c, money, edits, site, pay, ig, reels = load(root)
    today = date.fromisoformat(site._today())
    by = {k: [r for r in rows if r["_section"] == k] for k in ("accepted", "past", "discussion", "unanswered", "declined", "quiet")}
    print("\nlast sync:", state.get("last_run"), "| spent today:", round((state.get("spend") or {}).get("usd", 0), 4), "| waiting to be read:", len(state.get("pending") or []))
    P = state["partnerships"]
    print("conversations:", len(P), "| still without notes:", sum(1 for r in P.values() if r.get("i_replied") and not r.get("full_read_upto")))
    print("\nagreed deals (payment, who said so, days since the last video or due date, reels linked, amount known):")
    for r in by["accepted"] + by["past"] + [r for r in by["quiet"] if site.is_accepted(r)]:
        items = [i for i in r.get("deliverable_items") or [] if isinstance(i, dict)]
        days = [ago(v, today) for i in items for v in (i.get("posted_on") or i.get("post_due"),) if v]
        st, who = pay.payment_status(r, True)
        print("  ", code(r["thread_id"]) + f"#{r.get('deal_id')}", r["_section"], "|", st, f"({who})", "| invoice date", bool(r.get("invoiced_date")), "| paid date", bool(r.get("paid_date")), "| last", min([d for d in days if d is not None and d >= 0], default=None),
              "| items", len(items), "| reels", len(r.get("_reels") or []), "| amount", site._amount_usd(r) is not None, (r.get("compensation_currency") or "USD") == "USD", "| last email", ago(r.get("last_message_date"), today), "| ME last", bool(r.get("last_from_me")))
    print("money: earned this year is above zero:", money["year"] > 0, "| payments you logged:", len(pay.clean_payments(edits)), "| paid without a date:", money["undated_paid"], "| no amount:", money["unpriced"], "| other currency:", money["other_currency"], "| owed rows:", dict(Counter(x["status"] for x in money["owed"])))
    print("\nin discussion:", [(code(r["thread_id"]) + f"#{r.get('deal_id')}", site.norm_status(r), "your turn" if not r.get("last_from_me") else "their turn", ago(r.get("last_message_date"), today)) for r in by["discussion"]])
    un = by["unanswered"]
    age = [ago(r.get("last_message_date"), today) or 0 for r in un]
    print("\nawaiting reply:", len(un), "| last email under 14 days:", sum(a < 14 for a in age), "| 14-30:", sum(14 <= a <= 30 for a in age), "| 31-60:", sum(30 < a <= 60 for a in age), "| 61-90:", sum(60 < a <= 90 for a in age), "| over 90:", sum(a > 90 for a in age))
    flags = Counter((pay.scam_flag(r) or ("none",))[0] for r in un)
    print("sender check:", dict(flags), "| pay kinds:", dict(Counter(pay.pay_category(r) for r in un)))
    good = [r for r in un if site._amount_usd(r) and not pay.scam_flag(r)]
    print("a stated fee, no sender warning:", len(good), "| of those under 30 days old:", sum((ago(r.get("last_message_date"), today) or 0) <= 30 for r in good))
    nm = lambda r: (r.get("brand_name") or "").strip()  # noqa: E731
    print("your own name as the brand:", [(code(r["thread_id"]), r["_section"]) for r in rows if OWN.search(nm(r))], "| no brand name:", sum(bool(NONAME.match(nm(r))) for r in rows))
    worked = {site._plain_name(nm(r)) for r in by["accepted"] + by["past"]}
    print("pitches from brands you already have deals with:", sum(site._plain_name(nm(r)) in worked for r in un), "| of those under 30 days:", sum(site._plain_name(nm(r)) in worked and (ago(r.get("last_message_date"), today) or 0) <= 30 for r in un))
    print("reels offered to confirm now:", len(ig.suggest(reels, ig.clean_links(edits), by["accepted"] + by["past"], site.deal_id, str(today))), "| reels linked:", len(ig.clean_links(edits)))
    print("edits that no longer match a deal:", len(set((edits.get("deals") or {})) - {site.deal_id(r) for r in rows}), "| links to a deal that is gone:", sum(1 for v in ig.clean_links(edits).values() if v["deal"] and v["deal"] not in {site.deal_id(r) for r in rows}))
    dates = [(r["_section"], ago(r.get("last_message_date"), today)) for r in rows if (ago(r.get("last_message_date"), today) or 0) < 0]
    print("last email in the future:", len(dates), "| no last email date:", sum(not r.get("last_message_date") for r in rows))
    for day in ("2027-01-01", "2027-01-15"):
        _, _, c2, m2, *_ = load(root, day)
        print(f"on {day}: lists", {k: c2[k] for k in ("accepted", "past", "discussion", "unanswered", "declined", "quiet")}, "| earned in 2027 above zero:", m2["year"] > 0)


def more(old, new):
    """Why one older conversation moved (Gmail labels only), partners who wrote again, warnings on real deals."""
    from tracker.google_clients import Gmail, credentials_from_env
    a, b = (json.loads((Path(p) / "data/state.json").read_text())["partnerships"] for p in (old, new))
    today = date.today()
    t = next((x for x in b if code(x) == "T"), None)
    f = lambda r: {k: r.get(k) for k in ("message_count", "last_from_me", "i_replied", "status", "creator_accepted")} | {"last email, days ago": ago(r.get("last_message_date"), today)}  # noqa: E731
    print("T before:", f(a[t]), "\nT now:   ", f(b[t]))
    gm = Gmail(credentials_from_env())
    ms = gm.get_thread(t).get("messages", [])
    print("T in Gmail:", [(sorted(set(m.get("labelIds") or []) & {"DRAFT", "SENT", "INBOX", "TRASH", "SPAM"}), (today - date.fromtimestamp(int(m["internalDate"]) / 1000)).days) for m in ms])
    svc = next(v for v in vars(gm).values() if hasattr(v, "users"))
    drafts, tok = [], None
    while True:
        r = svc.users().drafts().list(userId="me", maxResults=100, pageToken=tok).execute()
        drafts += [d["message"]["threadId"] for d in r.get("drafts") or []]; tok = r.get("nextPageToken")
        if not tok: break
    state, rows, *_ = load(new)
    sec = {}
    for r in rows: sec.setdefault(r["thread_id"], r["_section"])
    mine = sorted({x for x in drafts if x in b}, key=lambda x: b[x].get("last_message_date") or "", reverse=True)
    print("unsent drafts in the inbox:", len(drafts), "| in conversations the tracker follows:", [(code(x), sec.get(x), ago(b[x].get("last_message_date"), today), "brand wrote last" if not b[x].get("last_from_me") else "you wrote last") for x in mine])
    from tracker import site, payments as pay
    deals = {}
    for r in rows:
        if r["_section"] in ("accepted", "past"): deals.setdefault(site._plain_name(r.get("brand_name")), code(r["thread_id"]))
    print("unanswered, from brands with a deal:", [(deals[site._plain_name(r.get("brand_name"))], code(r["thread_id"]), ago(r.get("last_message_date"), today), pay.pay_category(r), (pay.scam_flag(r) or ("no warning",))[0], "replied before" if r.get("i_replied") else "never replied") for r in rows if r["_section"] == "unanswered" and site._plain_name(r.get("brand_name")) in deals])
    print("sender warnings on real deals:", [(code(r["thread_id"]), r["_section"], pay.scam_flag(r)[0]) for r in rows if r["_section"] in ("accepted", "past", "discussion") and pay.scam_flag(r)])
    k = next((r for r in rows if code(r["thread_id"]) == "K"), None)
    if k: print("K:", [(sorted(i), {x: (ago(i.get(x), today)) for x in ("draft_due", "post_due", "posted_on") if i.get(x)}, "post_done", bool(i.get("post_done")), "draft_done", bool(i.get("draft_done")), i.get("platform")) for i in k.get("deliverable_items") or [] if isinstance(i, dict)], site.norm_status(k))
    kinds = Counter()
    for r in rows:
        if r["_section"] == "unanswered" and r.get("i_replied"): kinds["you replied before, brand wrote last"] += 1
    print(dict(kinds))


def last(old, new):
    """Unsent replies (length only) and what kind of emails came last in two conversations (word kinds only)."""
    from tracker.google_clients import Gmail, credentials_from_env
    from tracker.emailparse import parse_message
    b = json.loads((Path(new) / "data/state.json").read_text())["partnerships"]
    today, gm = date.today(), Gmail(credentials_from_env())
    me = gm.my_address()
    svc = gm.svc
    own = lambda t: re.split(r"\n[ >]*On [^\n]{5,200}(?:\n[^\n]{0,120})?wrote:|\n-{2,} ?(?:Forwarded|Original)|\n>|\nFrom: ", "\n" + (t or ""), maxsplit=1)[0].strip()  # noqa: E731
    drafts, tok = [], None
    while True:
        r = svc.users().drafts().list(userId="me", maxResults=100, pageToken=tok).execute()
        drafts += [d["message"]["threadId"] for d in r.get("drafts") or []]; tok = r.get("nextPageToken")
        if not tok: break
    when = lambda m: (today - date.fromtimestamp(m.epoch_ms / 1000)).days  # noqa: E731
    print("unsent replies in followed conversations:")
    for t in dict.fromkeys(x for x in drafts if x in b):
        ms = [parse_message(m) for m in gm.get_thread(t).get("messages", [])]
        for m in ms:
            if "DRAFT" in m.label_ids:
                w = own(m.body)
                print("  ", code(t), "| draft from", when(m), "days ago |", len(w.split()), "words written | has a recipient", bool(m.to), "| real replies sent after or before it:", sum("SENT" in x.label_ids and "DRAFT" not in x.label_ids for x in ms), "| emails from the brand:", sum(x.from_email.lower() != me for x in ms))
    other = [t for t in dict.fromkeys(drafts) if t not in b]
    print("other drafts:", len(other), "| of those, answers to someone's email:", sum(any("DRAFT" not in (m.get("labelIds") or []) for m in svc.users().threads().get(userId="me", id=t, format="minimal").execute().get("messages", [])) for t in other))
    KINDS = {"draft": r"\bdrafts?\b", "attached/link to a file": r"\battach|drive\.google|wetransfer|dropbox", "posted/live": r"\b(posted|is live|went live|now live|just posted|published|uploaded)\b", "post link": r"(instagram|tiktok)\.com/(reel|p/|@[^ ]+/video|t/)|vm\.tiktok|/reel/",
             "approved": r"\bapprov", "changes": r"\b(revis|re-?edit|re-?shoot|re-?film|adjust)", "late/new date": r"\b(extend|extension|resched|delay|postpon|push(ed)? back|late|later|new date|after (christmas|the holidays|new year))", "invoice/pay": r"\b(invoice|payment|bank|paypal|paid)\b", "waiting for product": r"\b(package|shipment|shipping|tracking|deliver|arriv)"}
    MON = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
    def offs(t):
        out = []
        for a, d in re.findall(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? ?(\d{1,2})\b", t, re.I): out.append((MON[a.lower()], int(d)))
        for d, a in re.findall(r"\b(\d{1,2})(?:st|nd|rd|th)? (?:of )?(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", t, re.I): out.append((MON[a.lower()], int(d)))
        for a, d in re.findall(r"\b(\d{1,2})/(\d{1,2})\b", t):
            if 1 <= int(a) <= 12 and 1 <= int(d) <= 31: out.append((int(a), int(d)))
        res = []
        for m, d in out:
            try: res.append((date(2027 if m < 6 else 2026, m, d) - today).days)
            except ValueError: pass
        return sorted(set(res))
    for want in ("K", "J", "A"):
        t = next((x for x in b if code(x) == want), None)
        if not t: continue
        ms = [m for m in (parse_message(m) for m in gm.get_thread(t).get("messages", [])) if "DRAFT" not in m.label_ids][-6:]
        print(want, "last emails:")
        for m in ms:
            w = own(m.body)
            print("   ", "you  " if m.from_email.lower() == me else "brand", when(m), "days ago |", len(w.split()), "words |", [k for k, p in KINDS.items() if re.search(p, w, re.I)], "| dates named, in days from today:", offs(w), "| files", len(m.attachments))


def final(new):
    """Which finished deals are only finished by the calendar, and what kind of question the last emails ask (word kinds only)."""
    from tracker import site
    from tracker.google_clients import Gmail, credentials_from_env
    from tracker.emailparse import parse_message
    state, rows, c, money, edits, site, pay, ig, reels = load(new)
    today = date.fromisoformat(site._today())
    P = state["partnerships"]
    sec = {(r["thread_id"], str(r.get("deal_id"))): r for r in rows}
    print("agreed deals: list on the page | what the emails say | posted, by the emails | due | reel | last email after the due date | end date passed | status set by hand")
    for t, rec in P.items():
        for d in site.deal_rows(rec):
            shown = sec.get((t, str(d.get("deal_id"))))
            if not shown or not site.is_accepted(shown): continue
            items = [i for i in d.get("deliverable_items") or [] if isinstance(i, dict)]
            due = max([site._iso(i.get("post_due")) for i in items if site._iso(i.get("post_due"))] or [""])
            posted = [bool(i.get("post_done")) for i in items]
            late = bool(due and due < str(today) and (rec.get("last_message_date") or "")[:10] > due and not all(posted) and site.norm_status(d) != "Completed" and not shown.get("_reels"))
            txt = " ".join(str(d.get(k) or "") for k in ("next_step", "summary")) + " ".join(str(i.get("notes") or "") for i in items)
            print("  ", code(t) + f"#{d.get('deal_id')}", shown["_section"], "|", site.norm_status(d), "|", posted, "|", ago(due, today) if due else None, "days ago |", len(shown.get("_reels") or []), "|", (rec.get("last_message_date") or "")[:10] > due if due else None, "|", bool(d.get("end_date")) and d["end_date"][:10] < str(today), "|", bool((shown.get("_edit") or {}).get("status")), "| notes mention: draft", bool(re.search(r"draft|revis|feedback|approv", txt, re.I)), "| STILL BEING MADE" if late else "")
    gm = Gmail(credentials_from_env()); me = gm.my_address()
    own = lambda t: re.split(r"\n[ >]*On [^\n]{5,200}(?:\n[^\n]{0,120})?wrote:|\n-{2,} ?(?:Forwarded|Original)|\n>|\nFrom: ", "\n" + (t or ""), maxsplit=1)[0].strip()  # noqa: E731
    ASK = {"asks for an invoice or payment details": r"(send|share|provide|submit|issue|forward|attach|need|require|fill)[^.?!]{0,90}\b(invoice|bank|payment (details|info|information|link)|paypal|w-?9|form)\b", "says payment will follow": r"\b(will|we'll|going to|shall|expect)\b[^.?!]{0,60}\b(pay|paid|process|transfer|arrange|receive)", "says it is paid": r"\b(has been|have been|was|were|is|just) (paid|sent|processed|transferred|completed)\b", "question mark": r"\?", "thanks": r"\bthank"}
    for want in ("J", "K", "G"):
        t = next((x for x in P if code(x) == want), None)
        ms = [m for m in (parse_message(m) for m in gm.get_thread(t).get("messages", [])) if "DRAFT" not in m.label_ids][-2:]
        for m in ms:
            w = own(m.body); print(want, "you  " if m.from_email.lower() == me else "brand", (today - date.fromtimestamp(m.epoch_ms / 1000)).days, "days ago:", [k for k, p in ASK.items() if re.search(p, w, re.I)])
    drafts, tok = [], None
    while True:
        r = gm.svc.users().drafts().list(userId="me", maxResults=100, pageToken=tok).execute()
        drafts += [d["message"]["threadId"] for d in r.get("drafts") or []]; tok = r.get("nextPageToken")
        if not tok: break
    print("order of emails around each unsent answer (hours before now, oldest first):")
    for t in dict.fromkeys(drafts):
        ms = [parse_message(m) for m in gm.get_thread(t).get("messages", [])]
        if len(ms) < 2: continue
        t0 = max(m.epoch_ms for m in ms)
        print("  ", code(t) if t in P else "not followed", [("draft " + str(len(own(m.body).split())) + " words" if "DRAFT" in m.label_ids else "you" if m.from_email.lower() == me else "them") + f" -{round((t0 - m.epoch_ms) / 3600000)}h" for m in sorted(ms, key=lambda m: m.epoch_ms)][-6:], "| newest", (today - date.fromtimestamp(t0 / 1000)).days, "days ago")


def ask(new):
    """Does the brand's last email ask for something (word kinds only)?"""
    from tracker import site
    from tracker.google_clients import Gmail, credentials_from_env
    from tracker.emailparse import parse_message
    P = json.loads((Path(new) / "data/state.json").read_text())["partnerships"]
    gm = Gmail(credentials_from_env()); me = gm.my_address()
    own = lambda t: re.split(r"\n[ >]*On [^\n]{5,200}(?:\n[^\n]{0,120})?wrote:|\n-{2,} ?(?:Forwarded|Original)|\n>|\nFrom: ", "\n" + (t or ""), maxsplit=1)[0].strip()  # noqa: E731
    A = {"please/could you ... invoice": r"\b(please|could you|can you|kindly|would you|feel free to|you can|may)\b[^.?!]{0,90}\binvoice", "please/could you ... payment details": r"\b(please|could you|can you|kindly|would you|may)\b[^.?!]{0,90}\b(bank|paypal|payment (details|info|information|method)|account)", "we will send/pay": r"\b(we|i|our (team|finance))('ll| will| shall| are going to)\b[^.?!]{0,60}\b(send|pay|process|transfer|arrange)", "word invoice": r"\binvoice", "word paypal": r"paypal", "word bank": r"\bbank\b", "word payment": r"\bpayment", "within days": r"\b(within|in) \d+( business| working)? days", "already paid": r"\b(has been|have been|was|just|already) (paid|sent|processed|transferred)"}
    for want in ("J", "K"):
        t = next(x for x in P if code(x) == want); d = site.deal_rows(P[t])[0]
        ns = " ".join(str(P[t].get(k) or d.get(k) or "") for k in ("next_step",))
        print(want, "next step on the page mentions:", [w for w in ("invoice", "paypal", "bank", "payment", "draft", "feedback", "approv", "post", "wait", "reply", "confirm", "send") if w in ns.lower()], "| payment history entries:", len(d.get("payment_history") or []))
        ms = [m for m in (parse_message(m) for m in gm.get_thread(t).get("messages", [])) if "DRAFT" not in m.label_ids]
        m = [x for x in ms if x.from_email.lower() != me][-1]; w = own(m.body)
        print("   brand's last email:", m.date_iso[:16], [k for k, p in A.items() if re.search(p, w, re.I)], "| your emails after it:", sum(x.epoch_ms > m.epoch_ms and x.from_email.lower() == me for x in ms), "| you ever sent an invoice file or the word:", any(re.search(r"invoice", " ".join(str(a.get("filename")) for a in x.attachments) + own(x.body), re.I) for x in ms if x.from_email.lower() == me))


try:
    ask(sys.argv[2])
except Exception as e:  # the log is public: say where it broke, never what was in the data
    import traceback
    print("stopped:", type(e).__name__, [(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(e.__traceback__)])
    sys.exit(1)
