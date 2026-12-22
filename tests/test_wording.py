"""Older deal notes say "the creator" or "ME #17"; the pages say "you"."""
import copy

import pytest

from tracker import site
from tracker.wording import to_you


@pytest.mark.parametrize("before, after", [
    ("Kumo invited the creator to a free campaign and the creator has not replied.", "Kumo invited you to a free campaign and you have not replied."),
    ("The creator quoted $500 for one Reel; creator asked for details.", "You quoted $500 for one Reel; you asked for details."),
    ("No pay stated. Creator was asked to share a rate.", "No pay stated. You were asked to share a rate."),
    ("Kumo asks whether the creator is based in Canada", "Kumo asks whether you are based in Canada"),
    ("The creator did not reply; the brand is waiting", "You did not reply; the brand is waiting"),
    ("Creator does not post it herself", "You do not post it yourself"),
    ("Final link due 10 days after the creator submits the draft", "Final link due 10 days after you submit the draft"),
    ("No creator reply yet; no reply from the creator is on file.", "No reply from you yet; no reply from you is on file."),
    ("Posted on the creator's Instagram, plus products of creator's choice", "Posted on your Instagram, plus products of your choice"),
    ("Brand asked creator for rate", "Brand asked you for rate"),
    ("Kumo invites creator winterscopex to test a lamp", "Kumo invites you to test a lamp"),
    ("Kumo (Dana) offered $300 to the creator.", "Kumo (Dana) offered $300 to you."),
    ("Kumo invited creator WINTER (winterfan2) to apply", "Kumo invited you to apply"),
    # short notes leave words out: "creator asked to quote" means "is asked to quote"
    ("Not stated; creator asked to share their rate.", "Not stated; you are asked to share your rate."),
    ("The creator asked to move the date; creator asked for rates", "You asked to move the date; you are asked for rates"),
    ("Creator open to a lower price. Creator away until Dec 3.", "You are open to a lower price. You are away until Dec 3."),
    ("Campaign full, creator not accepted; creator told details would follow", "Campaign full, you were not accepted; you were told details would follow"),
    ("", ""), ("Brand sent the brief", "Brand sent the brief")])
def test_the_creator_is_you(before, after):
    assert to_you(before) == after


@pytest.mark.parametrize("text", [
    "Lumio, a creator agency, runs the creator program", "$50 per creator and 200 creators in total", "Join the Creator Growth Program",
    "Budget is below creator rates", "Dana from the creator partnerships team replied", "Apply through the creator form", "Kumo's Creator Lab event",
    "Content creators only", "Creator.example, a Kumo site, replied; see kumo.creator.example or creator.example", "A gifted UGC creator role", "Early Winter launch in Portland, ME", "Winter package, video 1 of 3"])
def test_creators_in_general_stay(text):
    assert to_you(text) == text


@pytest.mark.parametrize("before, after", [
    ("ME #17 (Nov 22): agreed to the new date.", "You (Nov 22): agreed to the new date."),
    ("Kim Ode #16 said the fee was $900; ME #17 agreed to correct it.", "Kim Ode said the fee was $900; you agreed to correct it."),
    ("Fee covered by the brand (#10). Down from ME's $2,000 ask (#6, #7).", "Fee covered by the brand. Down from your $2,000 ask."),
    ('#7 brand confirmed $900; #8 ME: "Yay"', 'Brand confirmed $900; you: "Yay"'), ("On #3 (Oct 15) the brand asked", "On Oct 15 the brand asked"),
    ("Sent again on Aug 5 (#2, 2026-08-05).", "Sent again on Aug 5 (2026-08-05)."), ('ME: \\"Deal\\"', 'You: "Deal"'),
    ("ME (Winter) asked for more details", "You asked for more details"),
    ("Ranked #1 on Amazon; free #13 Rose Palette", "Ranked #1 on Amazon; free #13 Rose Palette")])
def test_me_and_email_numbers(before, after):
    assert to_you(before) == after


def test_the_list_of_emails_keeps_its_numbers():
    assert to_you("#1 Kim offered $900; #2 ME countered $1,000; #3-#4 ME sent the draft", numbered=True) == \
        "#1 Kim offered $900; #2 you countered $1,000; #3-#4 you sent the draft"


def test_exact_words_stay_as_they_were_written():
    assert to_you('ME: "Yay, the creator is in!"; brand: “ask ME again”') == 'You: "Yay, the creator is in!"; brand: “ask ME again”'


@pytest.mark.parametrize("before, after", [
    ("The creator receives a kit, picks a style and posts one Reel. The brand then shares it.",
     "You receive a kit, pick a style and post one Reel. The brand then shares it."),
    ("Free pack (creator keeps all products) plus ads", "Free pack (you keep all products) plus ads"),
    ("creator buys one lamp and is reimbursed up to USD 30", "You buy one lamp and are reimbursed up to USD 30"),
    ("Kumo ships the kit to the creator and pays $500", "Kumo ships the kit to you and pays $500"),
    ("Kumo asks whether the creator will do a Reel and requests a rate", "Kumo asks whether you will do a Reel and requests a rate"),
    ("Kumo asks if the creator is free and offers $500", "Kumo asks if you are free and offers $500"),
    ("The creator asked for details but has not agreed", "You asked for details but have not agreed"),
    ("ME said she looks forward to details; Kumo sent the creator two links", "You said you look forward to details; Kumo sent you two links")])
def test_the_verbs_follow(before, after):
    assert to_you(before) == after


@pytest.mark.parametrize("before, after", [
    ("Creator said she only takes paid work and that she was away.", "You said you only take paid work and that you were away."),
    ("Kumo asked the creator for her rate and wants to help her sell more.", "Kumo asked you for your rate and wants to help you sell more."),
    ("Creator never confirmed; they asked for the budget first.", "You never confirmed; they asked for the budget first."),
    ("Creator has not accepted; she had asked for the budget.", "You have not accepted; you had asked for the budget."),
    ("Creator said she focuses on Reels; Kumo will keep her contact on file.", "You said you focus on Reels; Kumo will keep your contact on file."),
    ("Asks creator to share their rate.", "Asks you to share your rate."), ("One Reel reflecting creator's unique style", "One Reel reflecting your unique style"),
    # "she" is somebody else here
    ("Dana Ode invited the creator on Monday. She will share the brief, and she asked whether the creator is interested.",
     "Dana Ode invited you on Monday. She will share the brief, and she asked whether you are interested."),
    ("Creator quoted $900; Dana said she will ask her client.", "You quoted $900; Dana said she will ask her client."),
    ("Kumo invited Winter to a gifted campaign with a code on her page. Creator must reply.",
     "Kumo invited you to a gifted campaign with a code on your page. You must reply.")])
def test_she_is_you_only_when_it_is_the_creator(before, after):
    assert to_you(before) == after


def test_the_page_shows_the_new_words_and_the_saved_deal_keeps_its_own():
    rec = {"thread_id": "t1", "deal_id": 0, "brand_name": "Kumo", "status": "In progress", "creator_accepted": "Accepted", "last_message_date": "2026-12-01",
           "summary": "Kumo invited the creator to a campaign.", "next_step": "Creator must send the draft", "compensation_text": "ME's $900 ask (#4)",
           "deadlines_text": "ME chose December", "acceptance_evidence": "ME #5: \"Deal, ask the creator\"", "usage_rights": "On the creator's page",
           "open_questions": ["Creator: which shade?"], "deliverable_items": [{"item": "1 Reel on creator's page", "notes": "ME promised a draft"}],
           "payment_history": [{"date": "2026-12-02", "event": "ME sent invoice"}],
           "email_notes": [{"id": "1", "date": "2026-12-01", "from": "ME", "note": "Creator accepted.", "more": ["The creator is great"]}]}
    was = copy.deepcopy(rec)
    d = site.deal_details(rec)
    assert (d["summary"], d["next"], d["pay"], d["deadlines"]) == ("Kumo invited you to a campaign.", "You must send the draft", "Your $900 ask", "You chose December")
    assert d["accepted"] == 'You: "Deal, ask the creator"' and ["Usage rights", "On your page"] in d["terms"] and d["questions"] == ["You: which shade?"]
    assert (d["items"][0]["item"], d["items"][0]["notes"]) == ("1 Reel on your page", "You promised a draft") and d["payhist"][0]["event"] == "You sent invoice"
    assert (d["emails"][0]["text"], d["emails"][0]["more"]) == ("You accepted.", ["The creator is great"])
    hover = site._cell(rec, "brand") + site._cell(rec, "status") + site._cell(rec, "pay") + site._cell(rec, "deliverables")
    assert "Kumo invited you to a campaign. | Next: You must send the draft" in hover and "Your $900 ask" in hover and "You promised a draft" in hover
    assert ">1 Reel on your page<" in hover and "the creator&#x27;s" not in hover and rec == was


def test_the_calendar_names_the_deliverable_in_your_words():
    assert site.deadlines({"deliverable_items": [{"item": "Reel on creator's page", "post_due": "2027-01-09"}]}) == [("2027-01-09", "Post", "Reel on your page")]
