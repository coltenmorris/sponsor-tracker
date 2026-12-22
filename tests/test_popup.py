"""What a deal's pop-up shows: its terms, its open questions and what each email said."""
import copy
import json
import re

from tracker.site import build_site, deal_details, deal_rows

NOTES = [
    {"id": "a1", "date": "2026-11-30", "from": "Jen Park", "note": "Offers $800 for 1 Reel by Jan 9.", "deals": [0],
     "docs": [{"label": "Campaign brief", "url": "https://docs.google.com/document/d/1AbC/edit"}],
     "more": ["We also need 60 days of usage rights for ads."]},
    {"id": "a2", "date": "2026-12-01", "from": "ME", "note": "Yes, happy to!", "deals": [0]},
    {"id": "a3", "date": "2026-12-15", "from": "Jen Park", "begins": "Next we would love a TikTok about...", "deals": [1], "files": ["terms.pdf"]},
    {"id": "a4", "date": "2026-12-16", "from": "Jen Park", "note": "Thanks!"},
]
REC = {"thread_id": "A", "brand_name": "Nike", "i_replied": True, "last_message_date": "2026-12-16", "contact": "Jen Park <jen@nike.com>",
       "verification": {"score": 90, "label": "Verified", "sender": "jen@nike.com"}, "red_flags": [], "summary": "Two deals.",
       "open_questions": ["Nike: which shoe size?", "ME: how long is the exclusivity?"], "email_notes": NOTES, "usage_rights": "30 days",
       "deals": [
           {"deal_id": 0, "title": "Air Zoom Reel", "status": "Completed", "creator_accepted": "Accepted", "compensation_amount": 800,
            "usage_rights": "Ads, 60 days", "payment_terms": "Net 30", "must_include": "#ad, link in bio", "source_emails": "#1 offer"},
           {"deal_id": 1, "title": "TikTok", "status": "Negotiating", "creator_accepted": "Not yet", "product": "Pegasus 42",
            "exclusivity": "No other shoes for 2 weeks", "revisions": "Two rounds", "source_emails": "#3 idea"}]}


def shown(rec=REC):
    return [deal_details(r) for r in deal_rows(copy.deepcopy(rec))]


def test_each_deal_shows_its_own_terms_and_only_those_it_has():
    first, second = shown()
    assert first["terms"] == [["Usage rights", "Ads, 60 days"], ["Payment terms", "Net 30"], ["Must include", "#ad, link in bio"]]
    assert second["terms"] == [["Product", "Pegasus 42"], ["Exclusivity", "No other shoes for 2 weeks"], ["Revisions", "Two rounds"]]


def test_open_questions_are_shown_until_the_deal_is_done():
    first, second = shown()
    assert first["questions"] == [] and second["questions"] == ["Nike: which shoe size?", "You: how long is the exclusivity?"]


def test_each_deal_shows_the_emails_about_it_newest_first():
    first, second = shown()
    assert [m["text"] for m in first["emails"]] == ["Yes, happy to!", "Offers $800 for 1 Reel by Jan 9."]
    assert first["emails"][0]["from"] == "You" and first["emails"][1]["date"] == "Nov 30, 2026"
    assert first["emails"][1]["more"] == ["We also need 60 days of usage rights for ads."]
    # an email that is not about a certain deal is listed once, with the newest one
    assert [m["text"] for m in second["emails"]] == ["Thanks!", "Next we would love a TikTok about..."]
    assert second["emails"][1]["files"] == ["terms.pdf"] and first["sources"] == ""  # the notes replace the old one-line list


def test_briefs_and_contracts_are_one_tap_away():
    first, second = shown()
    assert first["docs"] == [["Campaign brief", "https://docs.google.com/document/d/1AbC/edit", "Nov 30, 2026"]] and second["docs"] == []


def test_deals_without_notes_look_as_before():
    rec = {k: v for k, v in copy.deepcopy(REC).items() if k not in ("email_notes", "open_questions", "contact")}
    first, second = shown(rec)
    assert first["emails"] == first["docs"] == [] and first["sources"] == "#1 offer" and second["questions"] == [] and first["contact"] == "jen@nike.com"


def test_links_in_a_possible_scam_are_not_offered():
    rec = copy.deepcopy(REC)
    rec["red_flags"] = ["Asks for a fee up front", "Crypto payment"]
    rec["verification"] = {"score": 10, "label": "Likely scam", "sender": "jen@nike-deals.co"}
    rec["email_notes"][2]["docs"] = [{"label": "Contract", "url": "https://docs.google.com/document/d/2/edit"}]
    first, second = shown(rec)
    assert second["docs"] == [] and second["emails"]
    assert first["docs"]  # you accepted this one, so its brief stays
    rec["email_notes"][0]["docs"][0]["url"] = "javascript:alert(1)"
    assert shown(rec)[0]["docs"] == []


def test_the_page_carries_the_notes_as_plain_data(tmp_path):
    rec = copy.deepcopy(REC)
    rec["email_notes"][0]["note"] = "</script><b>bold</b>"
    build_site([rec], None, tmp_path, today="2026-12-17")
    page = (tmp_path / "index.html").read_text()
    d = json.loads(re.search(r'id="deal-json">(.*?)</script>', page, re.S).group(1))
    assert d["A-0"]["emails"][1]["text"] == "</script><b>bold</b>" and d["A-0"]["contact"] == "Jen Park, jen@nike.com"
    assert "Email by email" in page and "Documents" in page
