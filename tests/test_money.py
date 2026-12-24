"""What a deal counts for once money has come in."""
import re

import pytest

from tracker.payments import money_summary, payment_status
from tracker.site import build_site

DEAL = {"thread_id": "T1", "brand_name": "Nike", "status": "In progress", "creator_accepted": "Accepted", "compensation_type": "Flat fee",
        "compensation_amount": 1000, "compensation_currency": "USD", "payment_status": "Invoiced"}


def after(*amounts, **more):
    """(status, earned this year, still owed) once these amounts came in."""
    r = {**DEAL, "_payments": [{"amount": a, "date": "2026-12-10", "note": ""} for a in amounts], **more}
    m = money_summary([r], "2026-12-16", lambda r: True)
    return payment_status(r, True)[0], round(m["year"], 2), round(m["waiting"] + m["to_invoice"], 2)


@pytest.mark.parametrize("amounts, says", [
    ((1000,), ("Paid", 1000, 0)), ((955,), ("Paid", 955, 0)), ((500, 470), ("Paid", 970, 0)),  # PayPal kept its part
    ((500,), ("Partly paid", 500, 500)), ((900,), ("Partly paid", 900, 100)), ((1200,), ("Paid", 1200, 0))])
def test_a_payment_services_fee_does_not_leave_a_deal_partly_paid(amounts, says):
    assert after(*amounts) == says


def test_the_fixed_part_of_a_fee_counts_on_small_deals():
    assert after(94.6, compensation_amount=100)[0] == "Paid" and after(94, compensation_amount=100)[0] == "Partly paid"


def test_what_you_set_yourself_wins():
    assert after(955, _edit={"payment_status": "Partly paid"}) == ("Partly paid", 955, 45)
    assert after(955, _edit={"payment_status": "Paid", "paid_date": "2026-12-12"}) == ("Paid", 955, 0)
    assert after(500, _edit={"payment_status": "Paid", "paid_date": "2026-12-12"}) == ("Paid", 1000, 0)  # the rest was not logged


def test_the_note_about_missing_dates_says_which_date_counts(tmp_path):
    build_site([{**DEAL, "payment_status": "Paid", "invoiced_date": "2026-11-20", "last_message_date": "2026-12-14T12:00:00-08:00"}], None, tmp_path, today="2026-12-16")
    money = (tmp_path / "index.html").read_text().split('id="money"')[1]
    note = re.search(r'<p class="hint">(1 paid deal.*?)</p>', money)[1]
    assert note == ("1 paid deal has no payment date, so its invoice date or last email counts instead. "
                    "Set the date in the deal if that puts it in the wrong year.")


# --------------------------------------------------------------- the totals
def tiles(folder, *records, today):
    build_site(list(records), None, folder, today=today)
    money = (folder / "index.html").read_text().split('id="money"')[1]
    return {label: value for value, label in re.findall(r'<span class="m-v">(.*?)</span><span class="m-l">(.*?)</span>', money)}


def test_last_years_earnings_stay_next_to_this_years(tmp_path):
    first = {**DEAL, "payment_status": "Paid", "paid_date": "2026-12-10"}
    second = {**DEAL, "thread_id": "T2", "compensation_amount": 300, "payment_status": "Paid", "paid_date": "2027-01-04"}
    assert tiles(tmp_path, first, today="2026-12-31") == {"Earned in 2026": "$1,000", "Still owed": "$0"}
    new_year = tiles(tmp_path, first, today="2027-01-01")
    assert new_year == {"Earned in 2027": "$0", "Earned in 2026": "$1,000", "Still owed": "$0"}
    assert list(new_year) == ["Earned in 2027", "Earned in 2026", "Still owed"]
    assert tiles(tmp_path, first, second, today="2027-06-01") == {"Earned in 2027": "$300", "Earned in 2026": "$1,000", "Still owed": "$0"}


def test_a_year_without_earnings_before_it_has_two_tiles(tmp_path):
    assert list(tiles(tmp_path, {**DEAL, "payment_status": "Paid", "paid_date": "2027-02-01"}, today="2027-03-01")) == ["Earned in 2027", "Still owed"]


def test_a_missing_invoice_is_not_shown_as_something_to_do(tmp_path):
    """Someone else may send it, or it may come from another PayPal account: the emails here cannot tell."""
    late = {**DEAL, "payment_status": "Not invoiced", "status": "Completed", "post_due_date": "2026-11-02", "last_message_date": "2026-11-03T12:00:00-08:00"}
    build_site([late, {**DEAL, "thread_id": "T2", "brand_name": "Vans", "payment_status": "Not invoiced", "post_due_date": "2026-12-18", "last_from_me": False}],
               None, tmp_path, today="2026-12-16")
    page = (tmp_path / "index.html").read_text()
    badges = re.findall(r'class="pill (\w+)">(?:<span class="full">)?Not invoiced(?:</span><span class="short">(.*?)</span>)?<', page)
    assert len(badges) == 4 and {tone for tone, _ in badges} == {"info"}  # each deal in its own table and under Money; amber is for things to do
    assert {short for _, short in badges} == {"", "No invoice"}
    assert '"Not invoiced": "info"' in page  # the deal's own page
    todo = re.search(r'<table class="deals compact" id="needs">.*?</table>', page, re.S)[0]
    assert "Vans" in todo and "Nike" not in todo and "nvoice" not in todo  # Vans has a video due, Nike only lacks an invoice
