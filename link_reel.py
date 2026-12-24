"""Temporary, removed after use: confirm one posted reel for its deal, the way the Deals page does when you tap Confirm.
Stops without saving if anything is not as expected. Prints codes, counts and yes/no facts only."""
import base64, hashlib, json, os, re, sys, tempfile, traceback, types, urllib.request
from datetime import datetime, timezone
from pathlib import Path

import yaml

from tracker import main as tm, reels as ig, site, vault
from tracker.store import Store

REEL, DAY, WHO = "17952634197374846", "2026-12-23", "b0788feae13a1ba1"
KEY = vault.page_key(os.environ["SITE_PASSWORD"])
cfg = yaml.safe_load(Path("config.yaml").read_text())
code = lambda t: "A" if hashlib.sha256(t.encode()).hexdigest()[:16] == WHO else "x" + hashlib.sha256((os.environ["SITE_PASSWORD"][:3] + t).encode()).hexdigest()[:4]  # noqa: E731


def gh(method, body=None):
    st = tm.edit_store(cfg)
    req = urllib.request.Request(f"https://api.github.com/repos/{st['repo']}/contents/edits.enc", method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": f"Bearer {st['token']}", "Accept": "application/vnd.github+json", "User-Agent": "sponsor-tracker"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def saved():
    j = gh("GET")
    return j["sha"], vault.open_json(base64.b64decode(j["content"]).decode(), KEY)


def pages(edits, reels):
    keep, real = {}, site.link_brand_deals
    site.link_brand_deals = lambda rows, d1, d2: (keep.update(rows=rows), real(rows, d1, d2))[1]
    try:
        with tempfile.TemporaryDirectory() as t:
            store = Store(state=json.loads(Path("data/state.json").read_text()))
            n = site.build_site(tm.recheck_all(store.sorted_records(), set(cfg.get("platform_domains", []))), None, Path(t), move_to_unanswered=cfg.get("move_to_unanswered"), edits=edits, reels=reels)
            box = json.loads(re.search(r'id="reel-data">(.*?)</script>', (Path(t) / "index.html").read_text(), re.S).group(1))
    finally:
        site.link_brand_deals = real
    n.pop("_summary")
    linked = {f"{code(r['thread_id'])}#{r.get('deal_id')}": (r["_section"], site.norm_status(r), len(r["_reels"]), [(bool(i.get("post_done")), i.get("posted"), i["item"] if i.get("unlisted") else "")
              for i in r.get("deliverable_items") or [] if isinstance(i, dict)]) for r in keep["rows"] if r.get("_reels")}
    return n, linked, box, {site.deal_id(r): r for r in keep["rows"]}


def main():
    reels = ig.fetch_reels()
    sha, edits = saved()
    reel = next((x for x in reels or [] if x["id"] == REEL), None)
    if not reel or reel["date"] != DAY:
        return print("stopped: the reel is not in the published list with that date")
    old = types.ModuleType("old_reels"); exec(compile(Path(os.environ["OLD"]).read_text().replace("from .", "from tracker."), "old", "exec"), old.__dict__)  # noqa: E702
    new_link, new_add = ig.apply_links, ig.add_unlisted
    ig.apply_links, ig.add_unlisted = old.apply_links, old.add_unlisted
    _, was, _, _ = pages(edits, reels)
    ig.apply_links, ig.add_unlisted = new_link, new_add
    n, now, box, rows = pages(edits, reels)
    print("deals with a linked reel:", len(now), "| read differently by the new matching:", [(k, was[k], now[k]) for k in now if was[k] != now[k]])
    print("before:", n, "|", {k: v for k, v in now.items() if k.startswith("A#")})
    if REEL in (edits.get("reels") or {}):
        x = ig.clean_links(edits)[REEL]
        return print("already saved by the owner: ad", x["ad"], "| deal", (code(rows[x["deal"]]["thread_id"]) + f"#{rows[x['deal']].get('deal_id')}") if x["deal"] in rows else "none")
    hit = next((s for s in box["suggest"] if s["id"] == REEL), None)
    r = rows.get(hit["deal"]) if hit and hit["deal"] else None
    if not r or code(r["thread_id"]) != "A" or r["_section"] != "accepted" or not any(isinstance(i, dict) and i.get("unlisted") for i in r["deliverable_items"]):
        return print("stopped: the page does not offer it for the running package", bool(hit), bool(r))
    print("the page offers it for", f"A#{r.get('deal_id')}")
    after = json.loads(json.dumps(edits))
    after.setdefault("reels", {})[REEL] = {"ad": True, "deal": hit["deal"], "brand": reel["brand"] or box["brands"].get(hit["deal"], ""), "date": reel["date"], "title": reel["title"],
                                           "link": reel["link"], "at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
    n, now, box, _ = pages(after, reels)
    print("after: ", n, "|", {k: v for k, v in now.items() if k.startswith("A#")}, "| still asked about:", REEL in [s["id"] for s in box["suggest"]])
    if "--save" not in sys.argv:
        return print("trial only, nothing saved")
    gh("PUT", {"message": "Update deal edits", "content": base64.b64encode(vault.seal_json(after, KEY).encode()).decode(), "sha": sha})
    _, check = saved()
    same = check == after
    rest = json.loads(json.dumps(check)); rest["reels"].pop(REEL, None)  # noqa: E702
    before = json.loads(json.dumps(edits)); before.setdefault("reels", {})  # noqa: E702
    print("saved:", same, "| everything else as it was:", rest == before, "| brand set:", bool(check["reels"][REEL]["brand"]))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # the log is public
        print("stopped:", type(e).__name__, getattr(e, "code", ""), [(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(e.__traceback__)][-4:])
        sys.exit(1)
