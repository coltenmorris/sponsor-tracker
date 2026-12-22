"""Which deals sit together under one brand, and what the closed group shows."""
import re

import pytest

from tracker.site import build_site

ELSEWHERE = {"label": "Likely scam", "score": 5, "reasons": ["Misspelled address."], "against": "Misspelled address."}
ODD = {"label": "Suspicious", "score": 30, "reasons": ["Odd address."], "against": "Odd address."}


def pitch(n, brand, domain=None, **more):
    return {"thread_id": f"T{n}", "brand_name": brand, "official_domain": domain, "status": "New inquiry", "creator_accepted": "Not yet",
            "i_replied": False, "title": f"Offer {n}", "last_message_date": f"2026-12-{16 - n:02d}T12:00:00-08:00", **more}


def inbox(tmp_path, *pitches):
    build_site(list(pitches), None, tmp_path, today="2026-12-16")
    page = (tmp_path / "unanswered.html").read_text()
    return re.findall(r'<tbody class="grp.*?</tbody>', page, re.S)


def heads(groups):
    return [g[:g.index("</tr>")] for g in groups if "group-head" in g]


def names(groups):
    return [re.sub("<.*?>", "", re.search(r'<th scope="row(?:group)?".*?</th>', g, re.S)[0]).strip("▸ ") for g in groups]


def test_an_agencys_brands_stay_apart(tmp_path):
    groups = inbox(tmp_path, pitch(1, "Rosevale", "softglow.ai"), pitch(2, "CLEVERINE", "softglow.ai"), pitch(3, "FAEN", "softglow.ai"))
    assert names(groups) == ["Rosevale", "CLEVERINE", "FAEN"] and not heads(groups)


@pytest.mark.parametrize("one, two", [
    (("KV2", "kv2.com"), ("KV2", "drinkkv2.com")), (("Rosevale", "rosevale.com"), ("ROSEVALE", None)),
    (("L'Oréal", "loreal.com"), ("L'Oreal", None)), (("Nike Inc.", "nike.com"), ("NIKE", "nike.com")),
    (("BrightVane", "brightvane.com"), ("Brightvane Beauty", "brightvane.com")), (("JELLYEE", "jellyee.com"), ("JELLYCEE", "jellyee.com")),
    (("SelfieCam (Pixtu)", "pixtu.com"), ("SelfieCam (Pixtu Inc.)", "pixtu.com"))])
def test_one_brand_is_one_group(tmp_path, one, two):
    assert len(inbox(tmp_path, pitch(1, *one), pitch(2, *two))) == 1


@pytest.mark.parametrize("one, two", [
    (("Flow", "flow.com"), ("Flow Wellness", "flowwellness.com")), (("SelfieCam (Pixtu)", "pixtu.com"), ("Blink (by Pixtu)", "pixtu.com")),
    (("Unnamed brand (via Some Agency)", "someagency.org"), ("Unnamed brand (via Some Agency)", "someagency.org")),
    ((None, "findbrands.ai"), (None, "findbrands.ai")), (("가나다", None), ("라마바", None))])
def test_different_brands_are_not_one_group(tmp_path, one, two):
    assert len(inbox(tmp_path, pitch(1, *one), pitch(2, *two))) == 2


def test_a_group_has_the_usual_name_and_says_which_deal_is_not(tmp_path):
    (group,) = inbox(tmp_path, pitch(1, "JELLYCEE", "jellyee.com"), pitch(2, "JELLYEE", "jellyee.com"), pitch(3, "JELLYEE", "jellyee.com"))
    assert names([group]) == ["JELLYEE"] and ">JELLYCEE: Offer 1<" in group and ">Offer 2<" in group


def test_a_closed_group_shows_its_worst_warning(tmp_path):
    (group,) = inbox(tmp_path, pitch(1, "Veltrise", "veltrise.com"), pitch(2, "Veltrise", "veltrise.com", verification=ODD),
                     pitch(3, "Veltrise", "veltrise.com", verification=ELSEWHERE))
    assert ">Possible scam<" in heads([group])[0]
    (group,) = inbox(tmp_path, pitch(1, "Veltrise", "veltrise.com"), pitch(2, "Veltrise", "veltrise.com", verification=ODD))
    assert ">Check sender<" in heads([group])[0]


def test_a_group_holds_only_the_deals_of_its_tab(tmp_path):
    no = {"status": "Declined", "creator_accepted": "Declined", "i_replied": True}
    groups = inbox(tmp_path, pitch(1, "Kumo", "kumo.com"), pitch(2, "Kumo", "kumo.com", verification=ELSEWHERE, **no), pitch(3, "Kumo", "kumo.com"),
                   pitch(4, "Mori", "mori.com"), pitch(5, "Mori", "mori.com", **no))
    assert len(groups) == 4 and all(len(set(re.findall('data-section="(.*?)"', g))) == 1 for g in groups)
    (head,) = heads(groups)
    assert ">2 deals<" in head and "Possible scam" not in head


def test_other_deals_are_the_brands_not_the_agencys(tmp_path):
    build_site([pitch(1, "CLEVERINE", "softglow.ai"), pitch(2, "Cleverine", "cleverine.com"), pitch(3, "FAEN", "softglow.ai")], None, tmp_path, today="2026-12-16")
    page = (tmp_path / "unanswered.html").read_text()
    data = __import__("json").loads(re.search(r'id="deal-json">(.*?)</script>', page, re.S)[1])
    assert [o["id"] for o in data["T1-0"]["others"]] == ["T2-0"] and not data["T3-0"].get("others")
