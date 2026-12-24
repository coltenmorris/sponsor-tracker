"""A passed due date means the video was done, unless the emails since then say it is still being made. A status you set always wins."""
import json
import re

import pytest

from tracker.site import build_site, still_being_made


def deal(**kw):
    """An agreed reel due on December 21. The brand wrote on the 23rd, and you sent a new draft on the 24th."""
    return {"thread_id": "T1", "brand_name": "Aurel", "title": "Lip reel", "status": "In progress", "creator_accepted": "Accepted", "i_replied": True,
            "last_from_me": True, "last_message_date": "2026-12-24", "compensation_amount": 500, "compensation_type": "Flat fee", "payment_status": "Not invoiced",
            "deliverables": ["1 Instagram Reel"], "deliverable_items": [{"item": "1 Instagram Reel", "draft_due": "2026-12-21", "post_due": "2026-12-21",
                                                                         "draft_done": True, "post_done": False}],
            "next_step": "Wait for the brand's answer.",
            "email_notes": [note("2026-12-15", "Agrees to the price."), note("2026-12-23", "Asks to redo the first three seconds."), note("2026-12-24", "Sent the new draft.")], **kw}


def note(day, text, **kw):
    return {"id": day + text[:4], "date": day, "from": "Kim", "note": text, **kw}


def lists(folder, *records, today="2026-12-25", **kw):
    c = build_site(list(records), None, folder, today=today, **kw)
    return {k: c[k] for k in ("accepted", "past") if c[k]}


def pop_up(folder, i="T1-0"):
    return json.loads(re.search(r'id="deal-json">(.*?)</script>', (folder / "index.html").read_text(), re.S)[1])[i]


def test_a_video_still_being_made_after_its_due_date_keeps_the_deal_active(tmp_path):
    assert lists(tmp_path, deal()) == {"accepted": 1}
    assert [(it["draft_done"], it["post_done"]) for it in pop_up(tmp_path)["items"]] == [(True, False)]


def test_so_does_one_with_an_end_date_and_a_part_without_a_date(tmp_path):
    items = [*deal()["deliverable_items"], {"item": "2 Stories", "post_done": False}]
    assert lists(tmp_path, deal(end_date="2026-12-21", deliverable_items=items)) == {"accepted": 1}


def test_and_one_with_only_a_date_for_the_whole_deal(tmp_path):
    assert lists(tmp_path, deal(deliverable_items=[], post_due_date="2026-12-21")) == {"accepted": 1}


@pytest.mark.parametrize("notes, next_step", [
    ([note("2026-12-20", "Sent the draft."), note("2026-12-21", "Asks for a new draft.")], "Post the reel on December 21."),  # nothing after the due date
    ([note("2026-12-23", "Thanks for the lovely video, asks for the invoice.")], "Send the invoice."),
    ([note("2026-12-23", "Asks for the ad code and a screenshot of the insights.")], "Send the ad code."),
    ([note("2026-12-23", "Merry Christmas!")], "Reply to the brand.")])
def test_without_such_an_email_a_passed_due_date_means_done(tmp_path, notes, next_step):
    assert lists(tmp_path, deal(email_notes=notes, next_step=next_step)) == {"past": 1}


def test_what_the_emails_or_a_linked_reel_say_is_posted_is_done(tmp_path):
    posted = [{**deal()["deliverable_items"][0], "post_done": True}]
    assert lists(tmp_path, deal(deliverable_items=posted)) == {"past": 1}
    assert lists(tmp_path, deal(), edits={"reels": {"10001": {"ad": True, "deal": "T1-0", "date": "2026-12-24", "brand": "Aurel"}}}) == {"past": 1}


@pytest.mark.parametrize("today, expected", [("2027-01-07", {"accepted": 1}), ("2027-01-08", {"past": 1})])
def test_after_two_weeks_without_an_email_the_due_date_counts_again(tmp_path, today, expected):
    assert lists(tmp_path, deal(), today=today) == expected


def test_emails_about_another_deal_in_the_conversation_do_not_count(tmp_path):
    first = {"deal_id": 0, "title": "November reel", "status": "In progress", "creator_accepted": "Accepted",
             "deliverable_items": [{"item": "Reel", "post_due": "2026-11-10"}]}
    second = {**first, "deal_id": 1, "title": "January reel", "deliverable_items": [{"item": "Reel", "post_due": "2027-01-10"}]}
    notes = [note("2026-12-23", "Asks for a draft of the January reel.", deals=[1]), note("2026-12-24", "Sent the draft.", deals=[1])]
    assert lists(tmp_path, deal(deals=[first, second], email_notes=notes, next_step="Wait for feedback on the draft.")) == {"accepted": 1, "past": 1}
    assert pop_up(tmp_path, "T1-0")["items"][0]["post_done"] is True


def test_an_older_conversation_without_notes_goes_by_its_next_step(tmp_path):
    assert lists(tmp_path, deal(email_notes=None, next_step="Wait for feedback on the new draft.")) == {"accepted": 1}
    assert lists(tmp_path, deal(email_notes=None, next_step="Wait for feedback on the new draft.", last_message_date="2026-12-20")) == {"past": 1}


def test_a_late_video_and_a_missing_invoice_are_not_things_to_do(tmp_path):
    """Needs action, the calendar and the homepage list drafts and posts that are still ahead, nothing else."""
    done = deal(thread_id="T2", brand_name="Birch", status="Completed")
    c = build_site([deal(), done], None, tmp_path, today="2026-12-25")
    page = (tmp_path / "index.html").read_text()
    assert c["accepted"] == 1 and c["past"] == 1
    assert 'class="na-item"' not in page and json.loads(re.search(r'id="cal-json">(.*?)</script>', page)[1]) == [] and c["_summary"]["due"] == []


# --------------------------------------------------------------- a status set on the page
def set_to(status):
    return {"deals": {"T1-0": {"status": status, "at": "2026-12-25T10:00:00Z"}}}


@pytest.mark.parametrize("kw", [{}, {"end_date": "2026-12-21"}, {"end_date": "2026-12-21", "deliverable_items": []}])
def test_in_progress_set_by_you_stays_active_whatever_the_dates_say(tmp_path, kw):
    old = deal(email_notes=[], next_step="", **kw)
    assert lists(tmp_path, old, today="2027-03-01") == {"past": 1}
    assert lists(tmp_path, old, today="2027-03-01", edits=set_to("In progress")) == {"accepted": 1}
    assert not any(it.get("post_done") for it in pop_up(tmp_path)["items"])


def test_completed_set_by_you_wins_over_the_emails(tmp_path):
    assert lists(tmp_path, deal(), edits=set_to("Completed")) == {"past": 1}


# --------------------------------------------------------------- the wording
@pytest.mark.parametrize("text", [
    "Sent the new draft for review.", "Here is the revised video, let me know what you think!", "Could you re-edit the first 3 seconds?",
    "Asks for changes to the caption before posting.", "Please hold off on posting until the client has seen it.", "The parcel has not arrived, so filming starts next week.",
    "Approved! You can go ahead and post.", "Post the reel and send the link.", "Waiting for feedback on the video.", "The reel isn't posted yet.", "I will post it tomorrow."])
def test_words_that_say_it_is_not_out_yet(text):
    assert still_being_made(text)


@pytest.mark.parametrize("text", [
    "Thank you for the amazing video! Please send your invoice.", "Asks for the ad code and a screenshot of the insights.", "The payment was sent today.",
    "Asks for the link to the post.", "Happy holidays!", "Would love to work together on another video next month.", "Asks to extend the usage rights by 30 days.",
    "Confirm that the revised invoice is approved and the payment is scheduled.", "The reel was approved and posted, and the ad code was sent.",
    "Please keep the post up for 90 days.", "Sent the draft contract for the next campaign.", "Asks for changes to the invoice.", "", None])
def test_words_that_do_not(text):
    assert not still_being_made(text)
