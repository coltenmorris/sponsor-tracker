"""Awaiting reply starts with brands you have worked with, and folds away what is older than 90 days."""
import json
import re

from tracker.site import build_site

TODAY = "2026-12-16"


def pitch(n, brand, day, **more):
    return {"thread_id": f"T{n}", "brand_name": brand, "status": "New inquiry", "creator_accepted": "Not yet", "i_replied": False,
            "last_from_me": False, "last_message_date": f"{day}T12:00:00-08:00", **more}


def agreed(n, brand, **more):
    return pitch(n, brand, "2026-12-01", status="In progress", creator_accepted="Accepted", i_replied=True, last_from_me=True, **more)


def parts(folder, *records):
    """[(heading, [brands under it])], top to bottom. Brands without a heading are under ""."""
    build_site(list(records), None, folder, today=TODAY)
    out = [("", [])]
    for body in re.findall(r"<tbody.*?</tbody>", (folder / "unanswered.html").read_text(), re.S):
        text = re.sub("<.*?>", "", re.search(r"<th.*?</th>|<td.*?</td>", body, re.S)[0]).replace("▸", "").strip()
        if 'class="part"' in body:
            out.append((text, []))
        elif 'class="grp' in body:
            out[-1][1].append(text)
    return [x for x in out if x[0] or x[1]]


KNOWN, OTHER, OLD = "Brands you have worked with", "Other brands", "Older than 90 days"


def test_brands_you_have_worked_with_come_first(tmp_path):
    got = parts(tmp_path, agreed(1, "Mori"), agreed(2, "Kumo", post_due_date="2026-11-01", deliverables=["1 Reel"]), pitch(3, "Nova", "2026-12-15"),
                pitch(4, "MORI", "2026-12-10"), pitch(5, "Vela", "2026-12-09"), pitch(6, "Kumo", "2026-12-12"))
    assert got == [(f"{KNOWN} 2", ["Kumo", "MORI"]), (f"{OTHER} 2", ["Nova", "Vela"])]


def test_a_deal_you_only_talked_about_or_declined_is_not_work(tmp_path):
    got = parts(tmp_path, pitch(1, "Mori", "2026-12-12", i_replied=True, status="Negotiating"), pitch(2, "Mori", "2026-12-01"),
                pitch(3, "Kumo", "2026-12-12", i_replied=True, status="Declined", creator_accepted="Declined"), pitch(4, "Kumo", "2026-11-01"), pitch(5, "Nova", "2026-12-15"))
    assert got[0] == ("", ["Nova", "Mori", "Kumo", "Kumo"])  # the last one is under Declined


def test_what_is_older_than_90_days_goes_last(tmp_path):
    got = parts(tmp_path, agreed(1, "Mori"), pitch(2, "Vela", "2026-09-16"), pitch(3, "Nova", "2026-12-15"), pitch(4, "Mori", "2026-06-01"), pitch(5, "Lumi", "2026-09-17"),
                pitch(6, "Vela", "2026-08-01"), pitch(7, "Tara", "2026-09-17"), pitch(8, "Tara", "2026-02-01"))
    assert got == [("", ["Nova", "Lumi", "Tara"]), (f"{OLD} 3", ["Vela", "Mori"])]  # one recent email keeps a brand's older ones with it


def test_the_parts_add_up_to_the_number_on_the_button(tmp_path):
    parts(tmp_path, agreed(1, "Mori"), pitch(2, "Mori", "2026-12-10"), pitch(3, "Nova", "2026-12-15"), pitch(4, "Nova", "2026-12-14"), pitch(5, "Vela", "2026-01-15"))
    html = (tmp_path / "unanswered.html").read_text()
    total = int(re.search(r'data-section="unanswered"[^>]*>Awaiting reply <span>(\d+)', html)[1])
    assert total == sum(map(int, re.findall(r'class="part".*?class="count">(\d+)', html, re.S))) == 4


def test_declined_and_quiet_deals_have_no_headings(tmp_path):
    no = dict(i_replied=True, status="Declined", creator_accepted="Declined")
    assert parts(tmp_path, pitch(1, "Mori", "2026-02-01", **no), pitch(2, "Nova", "2026-12-01", **no)) == [("", ["Nova", "Mori"])]


def test_the_page_says_how_it_is_sorted(tmp_path):
    parts(tmp_path, pitch(1, "Nova", "2026-12-15"))
    hint = lambda: re.search(r'<p class="hint">(Newest.*?)</p>', (tmp_path / "unanswered.html").read_text())[1]  # noqa: E731
    assert hint() == "Newest email first. Tap Pay to see the biggest offers first, or any column name to sort by it."
    parts(tmp_path, agreed(1, "Mori"), pitch(2, "Mori", "2026-12-10"))
    assert hint().startswith("Newest email first, starting with brands you have worked with. Tap Pay")


def test_other_deals_of_a_folded_brand_are_still_in_the_pop_up(tmp_path):
    parts(tmp_path, agreed(1, "Mori"), pitch(2, "Mori", "2026-01-10"))
    data = json.loads(re.search(r'id="deal-json">(.*?)</script>', (tmp_path / "unanswered.html").read_text(), re.S)[1])
    assert [o["id"] for o in data["T2-0"]["others"]] == ["T1-0"]
