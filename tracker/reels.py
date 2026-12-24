"""Instagram reels on the deal pages: suggest which reels are ads, link confirmed ones to deals.

The reels come from the analytics site's public data (no Instagram or AI calls). A suggestion does
nothing until it is confirmed on the Deals page, which saves the choice with your other edits:

    edits["reels"][reel_id] = {"deal": deal_id or "", "ad": bool, "brand", "date", "title", "link"}

The analytics site needs to know which reels are ads, so those reel ids and brand names, and nothing
else, are published in docs/ads.json. Which deal a reel belongs to stays in the locked pages.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import urllib.request
from datetime import date, timedelta

log = logging.getLogger(__name__)

REELS_URL = "https://raw.githubusercontent.com/coltenmorris/winter-ig/main/docs/data.js"
SUGGEST_DAYS = 180  # older reels are not suggested (they can still be linked from a deal)

_AD_START = re.compile(r"^\W*(ad|sponsored|paid partnership)\b", re.I)
_AD_TAG = re.compile(r"#(ad|sponsored|paidpartnership|\w+partner)\b", re.I)
_REEL_ITEM = re.compile(r"\b(reels?|videos?|posts?|carousels?|tutorials?)\b", re.I)
_OTHER_ITEM = re.compile(r"\b(stor(y|ies)|tiktoks?|shorts?|youtube)\b", re.I)
_NOT_CONTENT = re.compile(r"\b(outline|script|brief|usage|rights|whitelist\w*|boost\w*|ad code|partnership code|raw (files?|footage)|invoice|link in bio)\b", re.I)
# "3 videos", "2x 30-second Reels", "3-5 Instagram Reels": the number of pieces, whether it is a range, and
# what they are. A number that says something else is no match: "30-60 second video", "3 Stories and 1 Reel"
_UNIT = r"(?:s|secs?|seconds?|mins?|minutes?|h|hrs?|hours?|days?|weeks?|months?|years?)\b"
_PIECES = re.compile(rf"\s*(\d{{1,2}})(\s*[-–]\s*\d{{1,3}})?(?:\s*x\b|(?=\s))(?![\s-]*{_UNIT})\s*"
                     rf"(?:(?:\d+(?:\s*[-–]\s*\d+)?[\s-]*{_UNIT}|(?!(?:of|for|on|in|to|with|per|and|or|plus|the|rounds?|revisions?)\b)[a-z][\w&'’/-]*)\s+){{0,6}}"
                     r"(reel|video|post|carousel|tutorial)s?\b", re.I)
_SEVERAL = re.compile(r"\b(reels|videos|posts|carousels|tutorials)\b|\(s\)", re.I)
_BRAND_FILLER = re.compile(r"(official|global|cosmetics|cosmetic|beauty|skincare|makeup|world|usa|inc|llc|ltd)$")


def fetch_reels(url: str = REELS_URL) -> list[dict] | None:
    """Reels and posts from the analytics site, newest first; None if they could not be read."""
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return parse_reels(r.read().decode("utf-8"))
    except Exception as e:  # noqa: BLE001  never lose a sync over this
        log.warning("Could not read the Instagram reels: %s", type(e).__name__)
        return None


def parse_reels(text: str) -> list[dict]:
    data = json.loads(text[text.index("{"):text.rindex("}") + 1])
    out = []
    for r in data.get("reels") or []:
        link = str(r.get("link") or "")
        out.append({"id": str(r["id"]), "date": str(r.get("date") or "")[:10], "title": str(r.get("title") or "Untitled")[:80],
                    "caption": str(r.get("caption") or ""), "views": (r.get("total") or {}).get("views"),
                    "link": link if link.startswith("https://www.instagram.com/") else "",
                    "ad": bool(r.get("ad")), "brand": str(r.get("brand") or "")})
    out.sort(key=lambda r: r["date"], reverse=True)
    return out


def digest(reels: list[dict] | None) -> str:
    """Changes when a reel is added or its caption is edited (not when its views move)."""
    if reels is None:
        return ""
    return hashlib.sha256(json.dumps([[r["id"], r["caption"]] for r in reels]).encode()).hexdigest()


def clean_links(edits: dict | None) -> dict[str, dict]:
    """Your saved choices per reel, tidied. Ones that are not ads have ad False and no deal."""
    out = {}
    raw = (edits or {}).get("reels")
    for rid, x in (raw.items() if isinstance(raw, dict) else ()):
        if not isinstance(x, dict) or not re.fullmatch(r"\d{5,30}", str(rid)):
            continue
        link = str(x.get("link") or "")
        out[str(rid)] = {"ad": bool(x.get("ad")), "deal": str(x.get("deal") or "") if x.get("ad") else "",
                         "brand": str(x.get("brand") or "")[:60], "date": str(x.get("date") or "")[:10],
                         "title": str(x.get("title") or "Reel")[:80],
                         "link": link if link.startswith("https://www.instagram.com/") else ""}
    return out


def ads_file(edits: dict | None) -> dict | None:
    """What the analytics site may know: ad reel ids with a brand name, and reels marked not an ad.
    None when no choice was ever saved (or the edits could not be read), so a good file is kept."""
    if not isinstance((edits or {}).get("reels"), dict):
        return None
    links = clean_links(edits)
    return {"ads": {k: v["brand"] for k, v in sorted(links.items()) if v["ad"]},
            "not_ads": sorted(k for k, v in links.items() if not v["ad"])}


# ---------------------------------------------------------------- which reel is for which brand
def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def public_brand(name: str | None) -> str:
    """The brand name without notes in brackets, such as the agency."""
    return re.sub(r"\s*[(\[].*?[)\]]", "", name or "").strip()[:60]


def brand_spelling(name: str | None, reels: list[dict] | None) -> str:
    """The brand as Analytics already spells it, so one brand is not listed twice (KNOCK, Knock)."""
    name = public_brand(name)
    return next((r["brand"] for r in reels or [] if r["brand"] and _squash(r["brand"]) == _squash(name)), name)


def mentions(caption: str, brand: str | None) -> bool:
    """Whether a caption tags the brand (@dr.altheaglobal, #axisy) or, for longer names, says it."""
    full = _squash(public_brand(brand))
    short = _BRAND_FILLER.sub("", full)
    key = short if len(short) >= 4 else full
    if len(key) < 3:
        return False
    for tag in re.findall(r"[@#]([\w.]+)", caption):
        t = _squash(tag)
        if t == key or (len(key) >= 4 and t.startswith(key)):
            return True
    words = r"[\W_]*".join(map(re.escape, full))
    return len(full) >= 6 and bool(re.search(rf"(?<![a-z0-9]){words}(?![a-z0-9])", caption.lower()))


def _day(v) -> date | None:
    try:
        return date.fromisoformat((v or "")[:10])
    except ValueError:
        return None


def _wanted(it: dict) -> int:
    """How many reels a deliverable asks for (0 when it is not a reel, video or post)."""
    text = str(it.get("item") or "")
    if _NOT_CONTENT.search(text) or not _REEL_ITEM.search(text):
        return 0
    if _OTHER_ITEM.search(text) and not re.search(r"\b(reels?|instagram|ig)\b", text, re.I):
        return 0
    if re.search(r"\bstor(y|ies)\b", text, re.I) and not re.search(r"\b(reels?|videos?)\b", text, re.I):
        return 0
    m = _PIECES.match(text)
    return max(1, int(m[1])) if m else 1


def _is_content(it: dict) -> bool:
    text = str(it.get("item") or "")
    return bool(_REEL_ITEM.search(text) or _OTHER_ITEM.search(text)) and not _NOT_CONTENT.search(text)


def _items(r: dict) -> list[dict]:
    return [it for it in (r.get("deliverable_items") or []) if isinstance(it, dict)]


def _still_to_come(n: int, kind: str) -> dict:
    return {"item": f"{n} more {kind}{'s' if n > 1 else ''}", "unlisted": kind}


def add_unlisted(rows: list[dict]) -> None:
    """A deal for "3 videos" with only the one that has a date listed: the other two are still to come, so
    they get an entry of their own. Otherwise the deal would count as finished after the first. Only when a
    deliverable plainly counts them: a mention of the reel somewhere else is not one more reel."""
    for r in rows:
        items = [it for it in _items(r) if _is_content(it)]
        asked = [(int(m[1]), m[3].lower()) for d in r.get("deliverables") or [] if _wanted({"item": d})
                 for m in [_PIECES.match(str(d))] if m and not m[2]]
        if not items or not asked or r.get("status") in ("Completed", "Declined"):
            continue
        if any(_SEVERAL.search(t) and not _PIECES.match(t) and not re.match(r"\s*\d+\s*(of|/)\s*\d", t) for t in (str(it.get("item")) for it in items)):
            continue  # an entry for "Reels" covers them all
        n, kind = max(asked)
        more = n - sum(max(1, _wanted(it)) for it in items)
        if more > 0:
            r["deliverable_items"] = _items(r) + [_still_to_come(more, kind)]


def suggest(reels: list[dict] | None, links: dict, deals: list[dict], deal_id, today: str) -> list[dict]:
    """Reels that look like ads and are not decided yet, with the most likely deal. `deals` are the
    accepted ones. A caption that starts with "Ad" is enough; a reel that only tags a brand is
    suggested when an accepted deal with that brand still has a reel to come."""
    now = _day(today) or date.today()
    used: dict[str, int] = {}
    for x in links.values():
        if x["deal"]:
            used[x["deal"]] = used.get(x["deal"], 0) + 1
    out = []
    for reel in sorted(reels or [], key=lambda r: r["date"]):  # oldest first, so repeat deals fill in order
        posted = _day(reel["date"])
        if reel["id"] in links or not posted or posted < now - timedelta(days=SUGGEST_DAYS):
            continue
        said_ad = reel["ad"] or bool(_AD_START.search(reel["caption"]) or _AD_TAG.search(reel["caption"]))
        text = reel["caption"] + (" #" + _squash(reel["brand"]) if reel["brand"] else "")
        mine = []
        for r in deals:
            if not mentions(text, r.get("brand_name")):
                continue
            since = _day(r.get("accepted_date")) or _day(r.get("start_date"))
            if since and posted < since - timedelta(days=2):  # posted before this deal existed
                continue
            room = max(1, sum(_wanted(it) for it in _items(r))) - used.get(deal_id(r), 0)
            if room <= 0:
                continue
            due = [abs((d - posted).days) for d in [_day(it.get("post_due")) for it in _items(r)]
                   + [_day(r.get("post_due_date"))] if d]
            near = min(due) if due else ((posted - since).days if since else 999)
            mine.append((near, deal_id(r), r))
        if not said_ad and not mine:
            continue
        mine.sort(key=lambda x: x[:2])
        pick = mine[0] if mine else None
        if pick:
            used[pick[1]] = used.get(pick[1], 0) + 1
        brand = public_brand(pick[2].get("brand_name")) if pick else ""
        why = ("Tagged as an ad on Analytics" if reel["ad"] else "The caption says it is an ad" if said_ad
               else f"Tags {brand}, and you have an accepted deal with them")
        out.append({"id": reel["id"], "deal": pick[1] if pick else "", "why": why})
    return out[::-1]


def apply_links(rows: list[dict], links: dict, deal_id) -> None:
    """Mark the deliverables a linked reel covers as posted, on the day the reel really went up. The
    deal is Completed once everything to be posted is up; a status you or config.yaml set is kept."""
    by_deal: dict[str, list] = {}
    for rid, x in links.items():
        if x["deal"]:
            by_deal.setdefault(x["deal"], []).append({"id": rid, **x})
    for r in rows:
        mine = sorted(by_deal.get(deal_id(r), []), key=lambda x: x["date"])
        if not mine:
            continue
        r["_reels"] = mine
        items = _items(r)
        left = {i: _wanted(it) for i, it in enumerate(items) if _wanted(it)}
        up: dict[int, list] = {}  # the days the reels of each deliverable went up

        def gap(pair):
            x, i = pair
            due, posted = _day(items[i].get("post_due")), _day(x["date"])
            return abs((due - posted).days) if due and posted else 999, x["date"], i
        waiting = list(mine)
        while waiting and any(left.values()):  # the closest reel and due date belong together
            x, i = min(((x, i) for x in waiting for i, n in left.items() if n), key=gap)
            waiting.remove(x)
            left[i] -= 1
            up.setdefault(i, []).append(x["date"])
        for i, days in up.items():
            if left[i] == 0:
                items[i] |= {"post_done": True, "draft_done": True, "posted": max(days)}
        if any(items[i].get("unlisted") for i in up):  # "2 more videos", one of them up: "Another video" and "1 more video"
            items = [y for i, it in enumerate(items) for y in (
                [{"item": f"Another {it['unlisted']}", "unlisted": it["unlisted"], "post_done": True, "draft_done": True, "posted": day} for day in sorted(up[i])]
                + ([_still_to_come(left[i], it["unlisted"])] if left[i] else []) if it.get("unlisted") and i in up else [it])]
            r["deliverable_items"] = items
        content = [it for it in items if _is_content(it)]
        if content:
            done = all(it.get("post_done") for it in content)
        else:  # no list of deliverables: one reel finishes a deal that asks for one thing
            done = len(mine) >= max(1, sum(_wanted({"item": d}) for d in r.get("deliverables") or []))
            if done:
                r["draft_due_date"] = r["post_due_date"] = None
        if done and not r.get("fixed") and r.get("status") != "Declined":
            r["status"] = "Completed"
