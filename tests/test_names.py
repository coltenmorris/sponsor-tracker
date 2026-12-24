"""Emails that do not name their brand, or that were read with your own name as the brand, are shown under the agency or the sender."""
import json
import re

import pytest

from tracker.site import build_site, shown_name


def pitch(n, brand, agency=None, sender=None, **more):
    return {"thread_id": f"T{n}", "brand_name": brand, "agency_name": agency, "verification": {"label": "Unverified", "score": 50, "sender": sender},
            "status": "New inquiry", "creator_accepted": "Not yet", "i_replied": False, "last_message_date": f"2026-12-{16 - n:02d}T12:00:00-08:00", **more}


@pytest.mark.parametrize("brand, agency, sender, shown", [
    ("Rosevale", "Otterly", "kim@otterly.example.com", "Rosevale"),
    ("Winter Scopex", "Loud Music Group", "bo@loud.com", "Loud Music Group"), ("@winterscopex", "Loud Music Group", "bo@loud.com", "Loud Music Group"),
    (None, "Otterly", "kim@otterly.com", "Otterly"), ("", "Otterly", "kim@otterly.com", "Otterly"),
    ("Unnamed leggings brand (ranked #1)", "Otterly", "kim@otterly.com", "Otterly"), ("Unknown (via Otterly)", "Otterly", "kim@otterly.com", "Otterly"),
    ("Unnamed brand(s) via Otterly", "Otterly", "kim@otterly.com", "Otterly"), ("(not disclosed)", "Otterly", "kim@otterly.com", "Otterly"),
    ("N/A", "Unknown agency", "kim@invite.otterly.com", "otterly.com"),
    (None, None, "kim@invite.otterly.co.uk", "otterly.co.uk"), (None, None, "Kim.Lee@gmail.com", "kim.lee@gmail.com"),
    (None, None, None, "Unknown brand"), ("Unknown brand", None, None, "Unknown brand"),
    ("Smilers (influencer platform; unnamed brands)", "Smilers", "kim@smilers.com", "Smilers (influencer platform; unnamed brands)"),
    ("freeapps.com (unnamed)", None, "kim@freeapps.com", "freeapps.com (unnamed)"), ("Winter Glow", None, "kim@glow.com", "Winter Glow")])
def test_who_is_shown(brand, agency, sender, shown):
    assert shown_name(pitch(1, brand, agency, sender)) == shown


def test_a_record_without_a_sender_check_still_has_a_name():
    assert shown_name({"brand_name": None}) == "Unknown brand"


def page(folder, *records, name="unanswered.html"):
    build_site(list(records), None, folder, today="2026-12-16")
    return (folder / name).read_text()


def names(html):
    return [re.sub("<.*?>", "", x).strip("▸ ") for x in re.findall(r'<th scope="row(?:group)?" class="c-brand(?: child)?".*?</th>', html, re.S)]


def test_the_list_and_the_pop_up_say_who_wrote(tmp_path):
    html = page(tmp_path, pitch(1, "Unnamed leggings brand", "Otterly", "kim@otterly.com"))
    assert names(html) == ["Otterly"]
    assert json.loads(re.search(r'id="deal-json">(.*?)</script>', html, re.S)[1])["T1-0"]["brand"] == "Otterly"


def test_pitches_from_one_sender_are_one_group_that_tells_them_apart(tmp_path):
    html = page(tmp_path, pitch(1, "Unnamed fashion retailer", "Otterly", "kim@otterly.com"), pitch(2, None, "Otterly", "bo@invite.otterly.com"),
                pitch(3, "Winter Scopex", "Otter Ly", "bo@otterly.com"), pitch(4, None, None, "kim@freeapps.com"), pitch(5, None, None, "kim@gmail.com"))
    assert names(html) == ["Otterly", "Unnamed fashion retailer: Deal 1", "Deal 1", "Deal 1", "freeapps.com", "kim@gmail.com"]


def test_nobody_is_grouped_with_a_stranger(tmp_path):
    assert names(page(tmp_path, pitch(1, None), pitch(2, "Unknown brand"))) == ["Unknown brand"] * 2


def test_an_agreed_deal_has_the_name_everywhere(tmp_path):
    agreed = pitch(1, None, "Otterly", "kim@otterly.com", status="In progress", creator_accepted="Accepted", i_replied=True, compensation_amount=500,
                   compensation_type="Flat fee", payment_status="Invoiced", deliverable_items=[{"item": "Reel", "post_due": "2026-12-20"}])
    html = page(tmp_path, agreed, name="index.html")
    due = build_site([agreed], None, tmp_path, today="2026-12-16")["_summary"]["due"]
    assert "Unknown brand" not in html and [x["brand"] for x in due] == ["Otterly"]
    assert json.loads(re.search(r'id="cal-json">(.*?)</script>', html)[1])[0]["brand"] == "Otterly"
    for part in ('class="na-head"', 'class="mo-brand"'):
        assert "Otterly" in html[html.index(part):][:400]
