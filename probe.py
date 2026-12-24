"""Temporary and read-only: how the entries of one conversation relate. Prints codes, email numbers and yes/no facts only."""
import hashlib, json, os, re
from tracker import main as tm, reels as ig, site, vault

PW = os.environ["SITE_PASSWORD"]
P = json.loads(open("data/state.json").read())["partnerships"]
WHO = {"b0788feae13a1ba1": "A", "093b558e42a22a28": "B"}
SAFE = "video videos reel reels package long term remaining rest total full piece pieces three two one 1 2 3 of".split()
cfg = tm.load_config()
txt = tm.load_edits_text(tm.edit_store(cfg))
edits = vault.open_json(txt, vault.page_key(PW)) if txt else {}
links = ig.clean_links(edits)
say = lambda s: [w for w in re.findall(r"[a-z]+|\d", (s or "").lower()) if w in SAFE]  # noqa: E731
for tid, r in P.items():
    who = WHO.get(hashlib.sha256(tid.encode()).hexdigest()[:16])
    if not who:
        continue
    deals = r.get("deals") or []
    top = max([d.get("compensation_amount") or 0 for d in deals] or [0])
    print(f"\n{who}: next number {r.get('next_deal_id')}, edited deals {sorted(k[len(tid):] for k in (edits.get('deals') or {}) if k.startswith(tid))}")
    for d in deals:
        amt = d.get("compensation_amount")
        print(f"  #{d.get('deal_id')} {d.get('status')}/{d.get('creator_accepted')} title-words={say(d.get('title'))} emails={d.get('from_emails')}"
              f" pay={'-' if not amt else 'largest' if amt == top else 'a third of it' if abs(amt * 3 - top) < 1 else 'other'} type={d.get('compensation_type')}"
              f" reels={[x['date'][5:] for x in links.values() if x['deal'] == site.deal_id({**r, **d})]}")
        for i in d.get("deliverable_items") or []:
            print("       item words", say(i.get("item")), "draft", bool(i.get("draft_due")), "post", bool(i.get("post_due")), "done", bool(i.get("draft_done")), bool(i.get("post_done")))
        print("       listed:", [say(x) for x in d.get("deliverables") or []], "| pay words", say(d.get("compensation_text")), "| proof set", bool(d.get("acceptance_evidence")))
left = [r for r in P.values() if r.get("i_replied") and not r.get("full_read_upto")]
print("\nstill waiting for a first note-taking read:", len(left), "of", sum(bool(r.get("i_replied")) for r in P.values()), "conversations with a reply")
print("ads by brand on Instagram, not linked to a deal:", sum(1 for x in links.values() if x["ad"] and not x["deal"]))
