"""Dates in an answer: always YYYY-MM-DD on the website, however they were written."""
from datetime import date

import pytest

from tracker.dates import as_date, pacific, promised_draft, tidy_dates
from tracker.payments import guess_payment

DEC = date(2026, 12, 20)


@pytest.mark.parametrize("text, day", [
    ("2027-01-09", "2027-01-09"), ("2027-01-09T17:00:00Z", "2027-01-09"), ("2027/1/9", "2027-01-09"), ("2027-1-9", "2027-01-09"),
    ("January 9, 2027", "2027-01-09"), ("Jan 9", "2027-01-09"), ("9 January 2027", "2027-01-09"), ("Fri, Jan 9th", "2027-01-09"),
    ("1/9/2027", "2027-01-09"), ("1/9", "2027-01-09"), ("25/1/2027", "2027-01-25"),
    ("Dec 26-28", "2026-12-28"), ("2026-12-26 to 2027-01-02", "2027-01-02"), ("Dec 26 to Jan 2", "2027-01-02"),  # the last day of a window
    ("January 2027", "2027-01-31"), ("2027-02", "2027-02-28"), ("Feb", "2027-02-28"), ("end of January", "2027-01-31"), ("late Jan 2027", "2027-01-31"),
    ("week of Jan 5", "2027-01-11"), ("12/20-12/28", "2026-12-28"), ("5th of January", "2027-01-05"),
    ("early January", None), ("mid January 2027", None), ("7 days after approval", None), ("ASAP", None), ("May we post it?", None),
    ("2027-02-30", None), ("2027", None), ("1", None), ("", None), (None, None)])
def test_a_date_however_it_is_written(text, day):
    assert as_date(text, DEC) == day


def test_a_window_starts_on_its_first_day():
    assert as_date("Dec 26-28", DEC, first=True) == "2026-12-26" and as_date("January 2027", DEC, first=True) == "2027-01-01"
    assert as_date("2026-12-26 to 2027-01-02", DEC, first=True) == "2026-12-26"


def test_exact_dates_are_left_alone():
    deal = {"title": "Reel", "post_due_date": "2027-01-09", "deadlines_text": None, "accepted_date": "2026-12-01",
            "deliverable_items": [{"item": "1 Reel", "post_due": "2027-01-09", "notes": None}], "payment_history": [{"date": "2026-12-02", "event": "Invoice sent"}]}
    rec = {"post_due_date": "2027-01-09", "deals": [deal]}
    was = repr(rec)
    tidy_dates(rec, DEC)
    assert repr(rec) == was


def test_vague_dates_keep_their_words_next_to_the_deadline():
    deal = {"start_date": "January 2027", "end_date": "February 2027", "draft_due_date": "after the shoot", "deadlines_text": "Launch in spring",
            "accepted_date": "last week", "payment_history": [{"date": "Dec 2", "event": "Invoice sent"}, {"date": "soon", "event": "Payment promised"}],
            "deliverable_items": [{"item": "1 Reel", "draft_due": "mid January", "post_due": "January 2027", "notes": "With link"}]}
    tidy_dates({"deals": [deal]}, DEC)
    assert (deal["start_date"], deal["end_date"], deal["accepted_date"]) == ("2027-01-01", "2027-02-28", None)
    assert deal["deadlines_text"] == ("Launch in spring; draft: mid January; post: January 2027; draft: after the shoot; "
                                      "start: January 2027; end: February 2027")
    assert deal["deliverable_items"] == [{"item": "1 Reel", "draft_due": None, "post_due": "2027-01-31", "notes": "With link"}]
    assert deal["post_due_date"] == "2027-01-31" and deal["draft_due_date"] is None
    assert [e["date"] for e in deal["payment_history"]] == ["2026-12-02", "soon"]


@pytest.mark.parametrize("said, kept", [
    ("by Friday, January 8", None), ("on Jan 8, 2027", None), ("8 January", None), ("no later than 2027-01-08", None),
    ("after January 8", "Post: after January 8"), ("2027-01-08 (tentative)", "Post: 2027-01-08 (tentative)"),
    ("January 8, 5pm EST", "Post: January 8, 5pm EST"), ("Jan 7-8", "Post: Jan 7-8")])
def test_anything_more_than_the_day_itself_is_kept_in_words(said, kept):
    deal = {"deadlines_text": None, "deliverable_items": [{"item": "1 Reel", "post_due": said}]}
    tidy_dates({"deals": [deal]}, DEC)
    assert deal["post_due_date"] == "2027-01-08" and deal["deadlines_text"] == kept


def test_a_number_of_days_after_a_date_is_not_that_date():
    assert promised_draft("Draft: 7 days after January 9", DEC) is None
    assert promised_draft("Draft due 5 days after the product arrives, by January 9", DEC) == "2027-01-09"
    assert as_date("Jan 5, 2 weeks before launch", DEC) == "2027-01-05"


def test_with_several_deliverables_the_words_say_which_one():
    deal = {"deliverable_items": [{"item": "1 Reel", "post_due": "January 2027"}, {"item": "2 Stories", "post_due": "a day later"}]}
    tidy_dates({"deals": [deal]}, DEC)
    assert deal["deadlines_text"] == "Post (1 Reel): January 2027; post (2 Stories): a day later"


def test_words_already_there_are_not_repeated():
    deal = {"post_due_date": "January 2027", "deadlines_text": "Live in January 2027"}
    tidy_dates({"deals": [deal]}, DEC)
    assert deal == {"post_due_date": "2027-01-31", "deadlines_text": "Live in January 2027"}


def test_nothing_said_is_no_date_and_no_words():
    deal = {"post_due_date": "TBD", "end_date": "not specified", "deadlines_text": None}
    tidy_dates({"deals": [deal]}, DEC)
    assert deal == {"post_due_date": None, "end_date": None, "deadlines_text": None}


@pytest.mark.parametrize("words, status", [
    ("Post: once payment received", "Not invoiced"), ("Draft: a week after payment is confirmed", "Not invoiced"),
    ("Payment received Dec 3", "Paid"), ("You were paid in full", "Paid")])
def test_timing_that_waits_for_the_payment_is_not_a_payment(words, status):
    assert guess_payment({"compensation_type": "Flat fee", "deadlines_text": words}) == status


# ------------------------------------------------------- when an email came in
@pytest.mark.parametrize("sent, here", [
    ("2026-12-15T09:12:33+09:00", "2026-12-14T16:12:33-08:00"), ("2026-07-01T02:00:00+00:00", "2026-06-30T19:00:00-07:00"),
    ("2026-12-14T20:00:00-05:00", "2026-12-14T17:00:00-08:00"), ("2026-12-15T03:00:00", "2026-12-14T19:00:00-08:00"),  # no zone: UTC
    ("2026-12-15", "2026-12-15"), ("yesterday afternoon", "yesterday afternoon"), ("", ""), (None, None)])
def test_an_emails_time_is_the_creators(sent, here):
    assert pacific(sent) == here and pacific(here) == here


def test_newest_first_whatever_the_senders_time_zone(tmp_path):
    from tracker.site import build_site
    from tracker.store import Store

    base = {"status": "New inquiry", "creator_accepted": "Not yet", "i_replied": False}
    seoul = {**base, "thread_id": "S", "brand_name": "Seoulful", "last_message_date": "2026-12-15T09:00:00+09:00"}  # Dec 14, 4 PM in Los Angeles
    york = {**base, "thread_id": "Y", "brand_name": "Yorkies", "last_message_date": "2026-12-14T20:00:00-05:00"}  # Dec 14, 5 PM
    records = Store(state={"partnerships": {"S": seoul, "Y": york}}).sorted_records()
    assert [r["thread_id"] for r in records] == ["Y", "S"]
    build_site(records, None, tmp_path, today="2026-12-16")
    page = (tmp_path / "unanswered.html").read_text()
    assert page.index(">Yorkies<") < page.index(">Seoulful<") and page.count(">Dec 14") >= 2 and "Dec 15" not in page
