"""Temporary and read-only: build the pages from the live data and note, in codes, where every deal ends up.
probe.py save <out.json> runs with whichever tracker/ is on PYTHONPATH; probe.py compare <old> <new> prints the differences.
Codes, statuses and counts only: never a name, pay or email text. (Second run: the precise count.)"""
import hashlib, json, os, re, sys, tempfile
from datetime import date, timedelta
from pathlib import Path

WHO = {"b0788feae13a1ba1": "A", "093b558e42a22a28": "B", "6ce132089f91270a": "C"}


def save(out):
    import yaml
    from tracker import main as tm, reels as ig, site, vault
    from tracker.store import Store
    pw, root = os.environ["SITE_PASSWORD"], Path(os.environ["DATA"])
    code = lambda t: WHO.get(hashlib.sha256(t.encode()).hexdigest()[:16]) or "x" + hashlib.sha256((pw[:3] + t).encode()).hexdigest()[:4]  # noqa: E731
    cfg = yaml.safe_load(Path(os.environ["CFG"]).read_text())
    state = json.loads((root / "data/state.json").read_text())
    saved = sum(len(r.get("deals") or []) for r in state["partnerships"].values())
    if len(sys.argv) > 3:  # new code only: which entries it joins, and how the names of the one pair differ (public words only)
        from tracker import changes
        public = set("one first next last final is due by on for in posting posted post live draft with and of the january february march april may june july august "
                     "september october november december jan feb mar apr jun jul aug sep oct nov dec video videos package long term reel reels".split())
        show = lambda ws: [w if w in public or w.isdigit() else "?" for w in ws]  # noqa: E731
        for t, r in state["partnerships"].items():
            ds = [d for d in r.get("deals") or [] if isinstance(d, dict)]
            for d in ds:
                for a in ds:
                    if changes._repeats(d, a):
                        print("joined:", code(t), f"#{d.get('deal_id')} into #{a.get('deal_id')}")
            if code(t) == "A":
                names = [re.findall(r"[a-z]+|\d+", (d.get("title") or "").lower()) for d in ds[-2:]]
                print("last two names:", [show(n) for n in names], "| dates", [sorted(map(str, changes._offer(d)[1])) for d in ds[-2:]],
                      "| same pay", ds[-1].get("compensation_amount") == ds[-2].get("compensation_amount"), "| same words", changes._offer(ds[-1])[0] == changes._offer(ds[-2])[0])
    store = Store(state=state)
    txt = tm.load_edits_text(tm.edit_store(cfg))
    edits = vault.open_json(txt, vault.page_key(pw)) if txt else {}
    reels = ig.fetch_reels()
    keep = {}
    real = site.link_brand_deals
    site.link_brand_deals = lambda rows, d1, d2: (keep.update(rows=rows, d={**d1, **d2}), real(rows, d1, d2))[1]
    extra = {"agreed_quiet_after_days": int(cfg.get("agreed_quiet_after_days", 30))} if "agreed_quiet_after_days" in cfg else {}
    result = {"saved_deals": saved, "loaded_deals": sum(len(r.get("deals") or []) for r in store.partnerships.values()), "days": {}}
    for ahead in (0, 7, 21, 45):
        day = (date.fromisoformat(site._today()) + timedelta(days=ahead)).isoformat()
        with tempfile.TemporaryDirectory() as t:
            c = site.build_site(tm.recheck_all(store.sorted_records(), set(cfg.get("platform_domains", []))), store.state.get("last_run"), Path(t), today=day,
                                move_to_unanswered=cfg.get("move_to_unanswered"), quiet_after_days=21, reply_after_days=14, edits=edits, reels=reels, **extra)
        summary = c.pop("_summary")
        rows = {}
        for r in keep["rows"]:
            d = keep["d"][site.deal_id(r)]
            items = [i for i in r.get("deliverable_items") or [] if isinstance(i, dict)]
            rows[f"{code(r['thread_id'])}#{r.get('deal_id')}"] = dict(
                section=r["_section"], status=site.norm_status(r), agreed=site.is_accepted(r), pay=site.payment_status(r, site.is_accepted(r))[0],
                items=len(items), done=sum(bool(i.get("post_done")) for i in items), more=next((i["item"] for i in items if i.get("unlisted")), ""),
                silent=(date.fromisoformat(day) - date.fromisoformat((r.get("last_message_date") or day)[:10])).days, reels=len(r.get("_reels") or []),
                next=bool(re.match(r"Went quiet: you agreed", d["next"])), editable=d["editable"], amt=r.get("compensation_amount") or 0)
        result["days"][str(ahead)] = {"counts": c, "rows": rows, "owed": summary["owed"], "due": len(summary["due"]), "suggest": len(ig.suggest(
            reels, ig.clean_links(edits), [r for r in keep["rows"] if r["_section"] in ("accepted", "past")], site.deal_id, day))}
    Path(out).write_text(json.dumps(result))


def compare(old, new):
    a, b = (json.loads(Path(p).read_text()) for p in (old, new))
    print("deals saved:", a["saved_deals"], "| read by the old code:", a["loaded_deals"], "| by the new code:", b["loaded_deals"])
    for ahead in a["days"]:
        x, y = a["days"][ahead], b["days"][ahead]
        print(f"\n== {'today' if ahead == '0' else 'in ' + ahead + ' days'}\n old {x['counts']}\n new {y['counts']}")
        for k in sorted({*x["rows"], *y["rows"]}):
            p, q = x["rows"].get(k), y["rows"].get(k)
            hide = lambda r: r and {n: v for n, v in r.items() if n != "amt"}  # noqa: E731
            if hide(p) != hide(q) and (ahead == "0" or (p or {}).get("section") != (q or {}).get("section")):
                print("  ", k, "\n      old", hide(p), "\n      new", hide(q))
        gone = [q["amt"] for k, q in x["rows"].items() if q["section"] == "accepted" and y["rows"].get(k, {}).get("section") == "quiet"]
        print("  still owed: changed by exactly the pay of the deals that went quiet:", abs(x["owed"] - y["owed"] - sum(gone)) < 0.01, "| due soon", x["due"], y["due"], "| reels suggested", x["suggest"], y["suggest"])
    print("\nwith videos not listed:", [(k, r["section"], r["more"]) for k, r in b["days"]["0"]["rows"].items() if r["more"]])
    print("active now:", [(k, {n: v for n, v in r.items() if n != "amt"}) for k, r in b["days"]["0"]["rows"].items() if r["section"] == "accepted"])


try:
    save(sys.argv[2]) if sys.argv[1] == "save" else compare(*sys.argv[2:4])
except Exception as e:  # the log is public: say where it broke, never what was in the data
    import traceback
    print("stopped:", type(e).__name__, [(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(e.__traceback__)])
    sys.exit(1)
