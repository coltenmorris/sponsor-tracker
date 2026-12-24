"""Temporary and read-only: what the new list rules do to the live deals. Codes, list names and counts only:
never a name, amount or email text. Removed again afterwards."""
import hashlib, json, os, re, sys, tempfile
from collections import Counter
from datetime import date
from pathlib import Path

SALT = os.environ.get("SALT", "x")
WHO = {"f328dd5b14422f0c": "p01", "eb591462e408630b": "p02", "30d947febcd11663": "p03", "a4e518ade7a06409": "p04", "d9ea89adf50bdb53": "p05", "8bf9636d0bfc2d3e": "p06", "fbf6243ee6680548": "p07", "e45a6c01426ffcf9": "p08", "24a123f716281264": "p09", "f1a15a4b165077e6": "p10", "bb5d061a2fc4e86d": "p11", "4bf8cc789734fd7b": "p12", "d76f5c5db7344a24": "p13", "25f0e3d6dd00e552": "p14", "7726f8c1b4ab2597": "p15", "e1cf14865b476d63": "p16", "ff897910fbe96c4f": "p17", "d42a452935740760": "p18", "6fd7df82750b1907": "p19", "fdcc254d33c6b245": "p20", "bba9244899523f09": "p21", "5f70af315543203c": "p22", "8485b83b060a5405": "p23", "3a345b0d9ec5ed61": "p24", "c60fcc849f8af520": "p25", "53a9ed3da75a8a17": "p26", "a9c190699a73c119": "p27", "c9a65bac369dd2f5": "p28", "ba294ee06895f5ed": "p29", "4ce5b0b6fe483f5e": "T", "d6aa6ffef9cc7784": "D", "a1156b79bc7e20ea": "E", "b0788feae13a1ba1": "A", "03d2e223cc0090bc": "F", "6ce132089f91270a": "C", "093b558e42a22a28": "B", "865561f95acf2de4": "G", "a99874afb0594f8b": "H", "3da3e392bf119629": "I", "fe612ced8646e13b": "J", "c6465dd13206befb": "K"}  # letters for a few known conversations


def code(t):
    return WHO.get(hashlib.sha256(t.encode()).hexdigest()[:16]) or hashlib.sha256((SALT + t).encode()).hexdigest()[:5]


def ago(v, today):
    try:
        return (today - date.fromisoformat(str(v)[:10])).days
    except ValueError:
        return None


def build(day=None):
    sys.path.insert(0, os.getcwd())
    import yaml
    from tracker import main as tm, reels as ig, site, vault
    from tracker.store import Store
    cfg = yaml.safe_load(Path("config.yaml").read_text())
    store = Store(state=json.loads(Path(os.environ["STATE"]).read_text()))
    txt = tm.load_edits_text(tm.edit_store(cfg))
    edits = vault.open_json(txt, vault.page_key(os.environ["SITE_PASSWORD"])) if txt else {}
    keep = {}
    real_link, real_money = site.link_brand_deals, site.money_summary
    site.link_brand_deals = lambda rows, a, b: (keep.update(rows=rows), real_link(rows, a, b))[1]
    site.money_summary = lambda *a, **k: (keep.update(money=real_money(*a, **k)), keep["money"])[1]
    try:
        with tempfile.TemporaryDirectory() as t:
            c = site.build_site(tm.recheck_all(store.sorted_records(), set(cfg.get("platform_domains", []))), store.state.get("last_run"), Path(t), today=day,
                                move_to_unanswered=cfg.get("move_to_unanswered"), quiet_after_days=21, reply_after_days=14, agreed_quiet_after_days=30,
                                fixed_deals=cfg.get("fixed_deals"), edits=edits, reels=ig.fetch_reels())
            html = (Path(t) / "unanswered.html").read_text()
            page = (Path(t) / "index.html").read_text()
    finally:
        site.link_brand_deals, site.money_summary = real_link, real_money
    return site, keep["rows"], c, keep["money"], edits, html, page


def main(out):
    site, rows, c, money, edits, html, page = build()
    today = date.fromisoformat(site._today())
    keys = ("accepted", "past", "discussion", "unanswered", "declined", "quiet")
    data = {"lists": {k: c[k] for k in keys}, "due": len(c["_summary"]["due"]), "cal": len(json.loads(re.search(r'id="cal-json">(.*?)</script>', page)[1])),
            "to do rows": page.count('class="na-item"'), "year": round(money["year"], 2), "owed": round(money["waiting"] + money["to_invoice"], 2), "rows": {}}
    for r in rows:
        items = [i for i in r.get("deliverable_items") or [] if isinstance(i, dict)]
        data["rows"][f"{code(r['thread_id'])}#{r.get('deal_id')}/{r.get('_deal_i')}"] = [
            r["_section"], site.norm_status(r), [[bool(i.get("draft_done")), bool(i.get("post_done"))] for i in items] if site.is_accepted(r) else []]
    Path(out).write_text(json.dumps(data))
    if not hasattr(site, "still_being_made"):
        return
    print("agreed deals (list, status, kept going by the emails, status set by hand, days since the due date and the last email, reels):")
    for r in rows:
        if site.is_accepted(r) and r["_section"] in ("accepted", "past"):
            items = [i for i in r.get("deliverable_items") or [] if isinstance(i, dict)]
            print("  ", code(r["thread_id"]) + f"#{r.get('deal_id')}", r["_section"], site.norm_status(r), "| kept going:", bool(r.get("_going")), "| by hand:", bool(r.get("fixed")),
                  "| due", [ago(i.get("post_due"), today) for i in items], ago(r.get("post_due_date"), today), "end", ago(r.get("end_date"), today), "| last email", ago(r.get("last_message_date"), today), "| reels", len(r.get("_reels") or []))
            if r.get("_going"):
                words = Counter(m.group(0).lower() for n in site._email_notes(r) if (ago(n.get("date"), today) or 0) <= 14 for x in [n.get("note"), *(n.get("more") or [])]
                                for p in (site._NOT_OUT, site._BEING_CHANGED) for m in p.finditer(x or "") if re.fullmatch(r"[a-z]+", m.group(0).lower()) and len(m.group(0)) < 10)
                print("      words of my own list found in its recent emails:", dict(words))
    print("statuses set on the page:", Counter(e.get("status") or "none" for e in (edits.get("deals") or {}).values() if isinstance(e, dict)))
    print("earnings: this year above zero:", money["year"] > 0, "| last year above zero:", money["last_year"] > 0, "| tiles:", page.count('class="m-l"'))
    other = [r for r in rows if site.shown_name(r) != r.get("brand_name")]
    print("rows that show the agency or sender:", len(other), dict(Counter(r["_section"] for r in other)), "| still 'Unknown brand':", sum(site.shown_name(r) == "Unknown brand" for r in rows),
          "| names shown that say unnamed:", sum(bool(site._NO_NAME.search(site.shown_name(r))) for r in rows))
    print("awaiting reply in parts:", [(re.sub("<.*?>", "", t).replace("▸", "").strip()) for t in re.findall(r'<tbody class="part".*?(<th.*?</th>)', html, re.S)], "| brands:", dict(Counter(re.findall(r'<tbody class="grp[^>]*data-part=(\w+)', html))))
    known = [r for r in rows if r["_section"] == "unanswered" and r["_brand"] in {x["_brand"] for x in rows if x["_section"] in ("accepted", "past")}]
    print("known brands waiting for a reply:", [(code(r["thread_id"]), ago(r.get("last_message_date"), today)) for r in known])


def compare(a, b):
    a, b = (json.loads(Path(p).read_text()) for p in (a, b))
    print("\nlists now:   ", a["lists"], "\nlists after: ", b["lists"])
    for k in ("due", "cal", "to do rows"):
        print(f"{k}: {a[k]} -> {b[k]}")
    print("earned this year the same:", a["year"] == b["year"], "| still owed the same:", a["owed"] == b["owed"], "| same deals:", set(a["rows"]) == set(b["rows"]))
    for k in sorted(set(a["rows"]) & set(b["rows"])):
        if a["rows"][k] != b["rows"][k]:
            print("  changed:", k, a["rows"][k], "->", b["rows"][k])


if __name__ == "__main__":
    compare(*sys.argv[2:]) if sys.argv[1] == "compare" else main(sys.argv[1])
