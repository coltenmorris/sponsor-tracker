"""A whole sync with a stand-in for Claude: which emails are sent, how often, and what is saved."""
import json
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from tests.test_asking import Claude
from tests.test_tracker import CFG, ME, FakeGmail, raw_msg
from tracker.extractor import Extractor
from tracker.main import run
from tracker.store import Store

JEN = "Jen Park <jen@nike.com>"
OFFER = ("Hi! We are Nike and would love a paid partnership for the new Air Zoom. We can offer $800 for 1 Instagram Reel, to go "
         "live by January 9. We also need 60 days of usage rights for ads, and your followers get 15% off with a code. "
         "Would that work for you, and which size do you wear?")
FIRST = {"emails": [{"n": 1, "note": "Nike offers $800 for 1 Reel about the Air Zoom, live by Jan 9, with 60 days of ad usage. Asks for shoe size."}],
         "is_partnership": True, "brand_name": "Nike", "official_domain": "nike.com", "official_domain_source": "known",
         "summary": "Air Zoom Reel for $800, agreed.", "next_step": "Send the draft", "open_questions": ["Nike: which shoe size?"],
         "deals": [{"title": "Air Zoom Reel", "status": "In progress", "creator_accepted": "Accepted", "accepted_date": "2026-11-30",
                    "acceptance_evidence": "Yes, happy to!", "compensation_amount": 800, "usage_rights": "Ads, 60 days", "from_emails": [1, 2],
                    "deliverable_items": [{"item": "1 Instagram Reel", "post_due": "2027-01-09"}]}]}
SAME = {"emails": [], "deals": []}


def at(i):
    return 1_700_000_000_000 + i * 1000


def conversation():
    return [raw_msg("a1", "A", JEN, OFFER, ts=at(0)), raw_msg("a2", "A", ME, "Yes, happy to!", ts=at(1))]


def sync(threads, store, *answers, cfg=CFG, **kw):
    c = Claude(*answers)
    ex = Extractor("claude-haiku-5-5", client=c)
    stats = run(cfg, FakeGmail(threads), ex, store, check_dns=False, **kw)
    assert not stats["errors"], stats
    c.stats, c.ex = stats, ex
    return c


def sent(c, i=-1):
    return c.asked[i]["messages"][0]["content"]


def started():
    """A conversation that was read in full."""
    store, t = Store(state={}), {"A": conversation()}
    c = sync(t, store, json.loads(json.dumps(FIRST)), SAME)
    return store, t, c


# ---------------------------------------------------------------- first read
def test_a_conversation_is_read_once_and_checked_once():
    store, t, c = started()
    assert len(c.asked) == 2 and "first full read" in sent(c, 0) and "check the saved record" in sent(c, 1)
    d = store.partnerships["A"]["deals"][0]
    assert d["deal_id"] == 0 and d["usage_rights"] == "Ads, 60 days" and d["post_due_date"] == "2027-01-09" and "from_emails" not in d
    assert store.partnerships["A"]["open_questions"] == ["Nike: which shoe size?"]
    assert len(sync(t, store).asked) == 0  # nothing new: nothing is asked


def test_every_email_gets_a_note_with_its_sender_and_date():
    store, _, _ = started()
    one, two = store.partnerships["A"]["email_notes"]
    assert (one["id"], one["date"], one["from"], one["deals"]) == ("a1", "2026-11-30", "Jen Park", [0])
    assert one["note"].startswith("Nike offers $800") and one["more"] == ["We also need 60 days of usage rights for ads, and your "
                                                                         "followers get 15% off with a code."]  # 15% was left out
    assert (two["from"], two["note"]) == ("ME", "Yes, happy to!")  # short: kept word for word
    assert store.partnerships["A"]["contact"] == "Jen Park <jen@nike.com>"


def in_seoul(raw):
    """The same email as it would come from Korea, sent at 9 in the morning of December 1."""
    head = [h if h["name"] != "Date" else {"name": "Date", "value": "Tue, 01 Dec 2026 09:00:00 +0900"} for h in raw["payload"]["headers"]]
    return {**raw, "payload": {**raw["payload"], "headers": head}}


def test_dates_are_the_creators_but_claude_sees_the_senders():
    store, t = Store(state={}), {"A": [in_seoul(m) for m in conversation()]}
    c = sync(t, store, json.loads(json.dumps(FIRST)), SAME)
    r = store.partnerships["A"]
    assert r["last_message_date"] == "2026-11-30T16:00:00-08:00" and {n["date"] for n in r["email_notes"]} == {"2026-11-30"}
    assert "Tue 2026-12-01" in sent(c, 0)  # "by tomorrow" means the day after the sender's today
    r["email_notes"][0]["date"] = "2026-12-01"  # saved by an earlier version
    t["A"].append(raw_msg("a3", "A", JEN, "Great, thanks!", ts=at(2)))
    sync(t, store, SAME)
    assert store.partnerships["A"]["email_notes"][0]["date"] == "2026-11-30"


def test_claude_only_writes_notes_for_longer_emails():
    _, _, c = started()
    assert "note for email #1," in sent(c, 0)


# ---------------------------------------------------------------- new emails
def test_a_new_email_is_read_alone_and_changes_only_what_it_says():
    store, t, _ = started()
    long = "Hi Jen, here is the first draft of the Reel for you to review: https://drive.google.com/file/d/abc123 . " + "I kept the hook short. " * 8
    t["A"].append(raw_msg("a3", "A", ME, long, ts=at(2)))
    c = sync(t, store, {"emails": [{"n": 3, "note": "Sends the first draft by Drive link."}], "next_step": "Wait for feedback",
                        "deals": [{"deal_id": 0, "deliverable_items": [{"n": 1, "draft_done": True}], "from_emails": [3]}]})
    assert len(c.asked) == 1 and "Email #3 of 3" in sent(c) and "Would that work for you" not in sent(c)
    assert "Email #3 is new" in sent(c).replace("email #3", "Email #3") and "#1 2026-11-30 Jen Park: Nike offers $800" in sent(c)
    r = store.partnerships["A"]
    d = r["deals"][0]
    assert d["deliverable_items"][0]["draft_done"] and d["compensation_amount"] == 800 and d["usage_rights"] == "Ads, 60 days"
    assert [n["id"] for n in r["email_notes"]] == ["a1", "a2", "a3"] and r["email_notes"][0]["note"].startswith("Nike offers")
    assert r["email_notes"][2]["docs"] == [{"label": "Google Drive file", "url": "https://drive.google.com/file/d/abc123"}]
    assert r["email_notes"][2]["deals"] == [0]


def shown_on_the_site(store):
    from tracker.site import deadlines, deal_rows

    (row,) = deal_rows(store.partnerships["A"])
    return row, deadlines(row)


def test_a_cancelled_date_does_not_linger_on_the_website():
    store, t, _ = started()
    assert shown_on_the_site(store)[1]
    t["A"].append(raw_msg("a3", "A", JEN, "Please hold the post, the launch has moved and has no date yet.", ts=at(2)))
    sync(t, store, {"emails": [], "deals": [{"deal_id": 0, "cleared": ["post_due"]}]})
    row, due = shown_on_the_site(store)
    assert due == [] and not row.get("post_due_date") and row["compensation_amount"] == 800


def test_a_sent_draft_is_not_due_again_on_the_website():
    store, t, _ = started()
    t["A"].append(raw_msg("a3", "A", JEN, "Please send the draft by January 3.", ts=at(2)))
    sync(t, store, {"emails": [], "deals": [{"deal_id": 0, "deliverable_items": [{"n": 1, "draft_due": "2027-01-03"}]}]})
    assert [k for _, k, _ in shown_on_the_site(store)[1]] == ["Draft", "Post"]
    t["A"].append(raw_msg("a4", "A", ME, "Here is the draft!", ts=at(3)))
    sync(t, store, {"emails": [], "deals": [{"deal_id": 0, "deliverable_items": [{"n": 1, "draft_done": True}]}]})
    row, due = shown_on_the_site(store)
    assert [k for _, k, _ in due] == ["Post"] and not row.get("draft_due_date")


# ---------------------------------------------------------------- a deal nothing is known about yet
def just_talking():
    """A conversation with one deal that has a name and a status, and nothing else yet."""
    store, t = Store(state={}), {"A": [raw_msg("a1", "A", JEN, "Hi, we would love to collaborate!", ts=at(0)), raw_msg("a2", "A", ME, "Hi Jen, tell me more!", ts=at(1))]}
    sync(t, store, {"emails": [], "is_partnership": True, "brand_name": "Nike", "summary": "Early talks.",
                    "deals": [{"title": "Possible collab", "status": "Waiting on brand", "creator_accepted": "Not yet"}]}, SAME)
    return store, t


def deals_of(store, *fields):
    return [tuple(d.get(k) for k in ("deal_id", "title", *fields)) for d in store.partnerships["A"]["deals"]]


def test_a_deal_nothing_is_known_about_yet_keeps_its_name_and_number():
    store, t = just_talking()
    assert deals_of(store) == [(0, "Possible collab")]
    t["A"].append(raw_msg("a3", "A", JEN, "Just checking in, are you still interested?", ts=at(2)))
    sync(t, store, SAME)
    assert deals_of(store) == [(0, "Possible collab")]  # your edits and payments are saved under this number


def test_the_first_real_offer_goes_to_the_deal_nothing_was_known_about():
    store, t = just_talking()
    t["A"].append(raw_msg("a3", "A", JEN, "We can offer $500 for a Reel in January and $600 for one in March.", ts=at(2)))
    sync(t, store, {"emails": [], "deals": [{"title": "January Reel", "compensation_amount": 500}, {"title": "March Reel", "compensation_amount": 600}]})
    assert deals_of(store, "compensation_amount") == [(0, "January Reel", 500), (1, "March Reel", 600)]


@pytest.mark.parametrize("status, accepted", [("Declined", "Declined"), ("Agreed", "Accepted")])
def test_an_offer_after_a_declined_or_agreed_one_is_a_deal_of_its_own(status, accepted):
    store, t = just_talking()
    store.partnerships["A"]["deals"][0].update(status=status, creator_accepted=accepted)
    t["A"].append(raw_msg("a3", "A", JEN, "We can offer $500 for a Reel in January.", ts=at(2)))
    sync(t, store, {"emails": [], "deals": [{"title": "January Reel", "compensation_amount": 500}]})
    assert deals_of(store, "compensation_amount") == [(0, "Possible collab", None), (1, "January Reel", 500)]


# ---------------------------------------------------------------- dates written in words
def test_a_due_date_in_words_still_shows_on_the_website():
    store, t, _ = started()
    t["A"].append(raw_msg("a3", "A", JEN, "The launch moved, please post in February instead.", ts=at(2)))
    sync(t, store, {"emails": [], "deals": [{"deal_id": 0, "deliverable_items": [{"n": 1, "post_due": "February 2027"}]}]})
    row, due = shown_on_the_site(store)
    assert due == [("2027-02-28", "Post", "1 Instagram Reel")] and row["post_due_date"] == "2027-02-28"
    assert "February 2027" in row["deadlines_text"]  # what the email really says


def test_timing_that_is_no_date_is_kept_as_words_and_keeps_the_known_date():
    store, t, _ = started()
    t["A"].append(raw_msg("a3", "A", JEN, "Please post 7 days after we approve it.", ts=at(2)))
    sync(t, store, {"emails": [], "deals": [{"deal_id": 0, "deliverable_items": [{"n": 1, "post_due": "7 days after approval"}]}]})
    row, due = shown_on_the_site(store)
    assert due == [("2027-01-09", "Post", "1 Instagram Reel")] and "7 days after approval" in row["deadlines_text"]


def test_words_about_timing_never_mark_a_step_as_done():
    from tracker.site import step_done

    store, t, _ = started()
    t["A"].append(raw_msg("a3", "A", JEN, "Draft once the concept is approved. Post after our own post is published.", ts=at(2)))
    sync(t, store, {"emails": [], "deals": [{"deal_id": 0, "deliverable_items": [
        {"n": 1, "draft_due": "once the concept is approved", "post_due": "after our own post is published"}]}]})
    row, _ = shown_on_the_site(store)
    assert not any(step_done(it, k) for it in row["deliverable_items"] for k in ("Draft", "Post"))


def test_a_pitch_with_a_month_for_a_due_date():
    store, t = Store(state={}), {"P": [raw_msg("p1", "P", JEN, "We would love a paid partnership, live in January.", ts=at(0))]}
    sync(t, store, {"is_partnership": True, "brand_name": "Nike", "summary": "One Reel.", "red_flags": [], "post_due_date": "January 2027"})
    d = store.partnerships["P"]["deals"][0]
    assert d["post_due_date"] == "2027-01-31" and "January 2027" in d["deadlines_text"]


# ---------------------------------------------------------------- the weekly check
def week_later(store, tid="A", **fields):
    old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    store.partnerships[tid].update(full_read_at=old, last_message_date=datetime.now(timezone.utc).isoformat(), **fields)


def test_the_weekly_check_is_free_when_nothing_was_added():
    store, t, _ = started()
    week_later(store)
    assert len(sync(t, store).asked) == 0


def test_the_weekly_check_reads_the_thread_once_and_only_corrects():
    store, t, _ = started()
    t["A"].append(raw_msg("a3", "A", JEN, "Great!", ts=at(2)))
    sync(t, store, SAME)
    week_later(store)
    c = sync(t, store, {"emails": [], "deals": [{"deal_id": 0, "payment_terms": "net 30"}]})
    assert len(c.asked) == 1 and "check the saved record" in sent(c) and "Email #1 of 3" in sent(c)
    d = store.partnerships["A"]["deals"][0]
    assert d["payment_terms"] == "net 30" and d["compensation_amount"] == 800 and d["deal_id"] == 0
    assert datetime.fromisoformat(store.partnerships["A"]["full_read_at"]) > datetime.now(timezone.utc) - timedelta(minutes=5)
    assert len(sync(t, store).asked) == 0


def test_the_weekly_check_never_removes_an_accepted_deal():
    store, t, _ = started()
    t["A"].append(raw_msg("a3", "A", JEN, "Great!", ts=at(2)))
    sync(t, store, SAME)
    week_later(store)
    sync(t, store, {"emails": [], "deals": [{"deal_id": 0, "dropped": True}]})
    assert [d["title"] for d in store.partnerships["A"]["deals"]] == ["Air Zoom Reel"]


def test_a_deal_saved_before_notes_existed_gets_them_at_its_weekly_check():
    store, t, _ = started()
    week_later(store, email_notes=None, full_read_upto=None)
    c = sync(t, store, {"emails": FIRST["emails"], "deals": []})
    assert len(c.asked) == 1 and "Write a note for email #1." in sent(c)
    assert [n["id"] for n in store.partnerships["A"]["email_notes"]] == ["a1", "a2"]


# ---------------------------------------------------------------- deals saved before notes existed
def saved_the_old_way(*tids):
    """Conversations read by the earlier version: a full record, but no notes."""
    store, t = Store(state={}), {}
    for tid in tids:
        t[tid] = [raw_msg(f"{tid}1", tid, JEN, OFFER, ts=at(0)), raw_msg(f"{tid}2", tid, ME, "Yes, happy to!", ts=at(1))]
        sync({tid: t[tid]}, store, json.loads(json.dumps(FIRST)), SAME)
        r = store.partnerships[tid]
        for k in ("email_notes", "full_read_upto", "contact", "open_questions"):
            r.pop(k)
        r["last_message_date"] = datetime.now(timezone.utc).isoformat()
    return store, t


def test_older_emails_show_their_exact_facts_as_soon_as_anything_new_comes_in():
    store, t = saved_the_old_way("A")
    t["A"].append(raw_msg("A3", "A", JEN, "Great!", ts=at(2)))
    c = sync(t, store, SAME)
    assert len(c.asked) == 1 and "Would that work for you" not in sent(c)  # nothing old is sent or paid for
    one, two, three = store.partnerships["A"]["email_notes"]
    assert one["begins"].startswith("Hi! We are Nike") and one["more"][0].startswith("We also need 60 days")
    assert (two["note"], three["note"]) == ("Yes, happy to!", "Great!")


def test_saved_conversations_get_notes_once_if_switched_on():
    store, t = saved_the_old_way("A", "B")
    assert len(sync(t, store).asked) == 0  # off: nothing is spent
    on = {**CFG, "notes_for_saved_deals": True}
    note = {"emails": FIRST["emails"], "deals": []}
    c = sync(t, store, note, json.loads(json.dumps(note)), cfg=on)
    assert len(c.asked) == 2 and all("check the saved record" in sent(c, i) for i in (0, 1))
    for tid in "AB":
        r = store.partnerships[tid]
        assert r["email_notes"][0]["note"].startswith("Nike offers") and r["deals"][0]["compensation_amount"] == 800
    assert len(sync(t, store, cfg=on).asked) == 0


def test_saved_conversations_get_their_notes_a_few_per_sync_newest_first():
    store, t = saved_the_old_way("A", "B", "C")
    for days, tid in enumerate("BCA"):
        store.partnerships[tid]["last_message_date"] = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    cfg = {**CFG, "notes_for_saved_deals": True, "notes_per_run": 2}
    note = {"emails": FIRST["emails"], "deals": []}
    sync(t, store, *[json.loads(json.dumps(note)) for _ in "BC"], cfg=cfg)
    assert [tid for tid in "ABC" if store.partnerships[tid].get("full_read_upto")] == ["B", "C"]
    sync(t, store, note, cfg=cfg)
    assert store.partnerships["A"].get("full_read_upto") and not sync(t, store, cfg=cfg).asked


def test_adding_notes_to_saved_conversations_stays_within_the_daily_budget():
    store, t = saved_the_old_way("A", "B", "C")
    cfg = {**CFG, "notes_for_saved_deals": True, "daily_budget_usd": 0.05}
    store.state["spend"] = {"day": datetime.now(ZoneInfo("America/New_York")).date().isoformat(), "usd": 0.0492}
    note = {"emails": FIRST["emails"], "deals": []}
    c = sync(t, store, *[json.loads(json.dumps(note)) for _ in "ABC"], cfg=cfg)
    done = [tid for tid in "ABC" if store.partnerships[tid].get("full_read_upto")]
    assert 0 < len(done) < 3 and len(c.asked) == len(done) and c.stats["spent_today_usd"] <= 0.05
    store.state["spend"]["usd"] = 0  # the next day
    c = sync(t, store, *[json.loads(json.dumps(note)) for _ in range(3 - len(done))], cfg=cfg)
    assert all(store.partnerships[tid].get("full_read_upto") for tid in "ABC")


def test_a_second_look_without_a_new_email_changes_no_deals_standing():
    """It is there for the notes and missing details. Which deals there are, and whether each is agreed, stays."""
    store, t = saved_the_old_way("A", "B")
    b = store.partnerships["B"]
    for d in (b, b["deals"][0]):
        d.update(status="Waiting on brand", creator_accepted="Not yet", accepted_date=None, acceptance_evidence=None)
    agrees = {"emails": FIRST["emails"], "deals": [{"deal_id": 0, "status": "Agreed", "creator_accepted": "Accepted", "accepted_date": "2026-10-01",
                                                    "acceptance_evidence": "Works for me", "payment_terms": "Net 30"}]}
    doubts = {"emails": FIRST["emails"], "deals": [
        {"deal_id": 0, "status": "Awaiting my reply", "creator_accepted": "Not yet", "exclusivity": "No other shoe brand, 30 days"},
        {"title": "Spring package, 3 videos", "status": "Awaiting my reply", "creator_accepted": "Not yet", "compensation_amount": 3000}]}
    on = {**CFG, "notes_for_saved_deals": True}
    sync(t, store, doubts, agrees, cfg=on)  # the running deal, A, comes first
    a, b = store.partnerships["A"], store.partnerships["B"]
    for r, status, accepted in ((a, "In progress", "Accepted"), (b, "Waiting on brand", "Not yet")):
        assert [(d["status"], d["creator_accepted"]) for d in r["deals"]] == [(status, accepted)]
        assert (r["status"], r["creator_accepted"]) == (status, accepted) and r["full_read_upto"]
        assert r["email_notes"][0]["note"].startswith("Nike offers")
    assert b["deals"][0]["payment_terms"] == "Net 30" and a["deals"][0]["exclusivity"].startswith("No other shoe brand")
    assert not b["deals"][0]["accepted_date"] and a["deals"][0]["accepted_date"] == "2026-11-30"
    # a new email can change it
    t["B"].append(raw_msg("B3", "B", ME, "Yes, $800 works for me, let's do it!", ts=at(2)))
    sync(t, store, {"emails": [], "deals": [{"deal_id": 0, "status": "Agreed", "creator_accepted": "Accepted"}]}, cfg=on)
    assert store.partnerships["B"]["deals"][0]["creator_accepted"] == "Accepted"


def test_a_second_look_at_a_long_conversation_changes_no_deals_standing_either():
    """Too long for one request, it is read from scratch in parts. That is still nothing new."""
    store, t = saved_the_old_way("A")
    first = {**json.loads(json.dumps(FIRST)), "deals": [{**FIRST["deals"][0], "status": "Awaiting my reply", "creator_accepted": "Not yet"}]}
    last = json.loads(json.dumps(first))
    last["deals"].append({"title": "Spring package, 3 videos", "status": "Awaiting my reply", "creator_accepted": "Not yet", "compensation_amount": 3000})
    c = sync(t, store, first, last, {"deals": last["deals"]}, cfg={**CFG, "notes_for_saved_deals": True, "max_tokens_per_read": 20})
    r = store.partnerships["A"]
    assert "[Part 1 of 2" in sent(c, 0) and r["full_read_upto"]
    assert [(d["status"], d["creator_accepted"]) for d in r["deals"]] == [("In progress", "Accepted")] and r["creator_accepted"] == "Accepted"


def test_what_a_second_look_says_about_a_deal_it_may_not_add_stays_in_the_notes():
    store, t = saved_the_old_way("A")
    t["A"][0] = raw_msg("A1", "A", JEN, OFFER + " We could also do a spring package of 3 videos for $3,000 in total.", ts=at(0))
    extra = {"emails": [{"n": 1, "note": "Nike offers $800 for 1 Reel, live by January 9, with 60 days of ad usage and a 15% code."}],
             "deals": [{"title": "Spring package, 3 videos", "status": "Awaiting my reply", "creator_accepted": "Not yet", "compensation_amount": 3000}]}
    sync(t, store, extra, cfg={**CFG, "notes_for_saved_deals": True})
    r = store.partnerships["A"]
    assert len(r["deals"]) == 1 and any("$3,000" in x for x in r["email_notes"][0]["more"])


# ---------------------------------------------------------------- pitches
def test_a_follow_up_on_a_pitch_sends_only_the_follow_up():
    store, t = Store(state={}), {"P": [raw_msg("p1", "P", JEN, OFFER, ts=at(0))]}
    pitch = {"is_partnership": True, "brand_name": "Nike", "summary": "One Reel for $800.", "red_flags": [], "deliverables": ["1 Instagram Reel"],
             "compensation_amount": 800, "usage_rights": "Ads, 60 days", "post_due_date": "2027-01-09"}
    sync(t, store, pitch)
    d = store.partnerships["P"]["deals"][0]
    assert d["usage_rights"] == "Ads, 60 days" and d["post_due_date"] == "2027-01-09" and store.partnerships["P"]["light"]
    t["P"].append(raw_msg("p2", "P", JEN, "Hi again! We can go up to $950 now.", ts=at(1)))
    c = sync(t, store, {"is_partnership": True, "summary": "One Reel, now $950.", "red_flags": [], "compensation_amount": 950})
    assert "$950" in sent(c) and "Would that work for you" not in sent(c) and "One Reel for $800." in sent(c)
    r = store.partnerships["P"]
    assert r["deals"][0]["compensation_amount"] == 950 and r["deals"][0]["usage_rights"] == "Ads, 60 days" and r["brand_name"] == "Nike"
    assert [n["note"] for n in r["email_notes"] if n["id"] == "p2"] == ["Hi again! We can go up to $950 now."]


def test_a_pitch_keeps_facts_and_links_but_gets_its_notes_once_you_reply():
    store, t = Store(state={}), {"P": [raw_msg("p1", "P", JEN, OFFER + " Brief: https://docs.google.com/document/d/1AbC/edit", ts=at(0))]}
    sync(t, store, {"is_partnership": True, "brand_name": "Nike", "summary": "One Reel for $800.", "red_flags": [], "compensation_amount": 800,
                    "deliverables": ["1 Instagram Reel"], "usage_rights": "60 days", "post_due_date": "2027-01-09"})
    (one,) = store.partnerships["P"]["email_notes"]
    assert "note" not in one and one["more"] == ["We also need 60 days of usage rights for ads, and your followers get 15% off with a code."]
    assert one["docs"][0]["label"] == "Google Doc"
    t["P"].append(raw_msg("p2", "P", ME, "Yes, happy to!", ts=at(1)))
    c = sync(t, store, json.loads(json.dumps(FIRST)), SAME)
    assert "Write a note for email #1," in sent(c, 0) and store.partnerships["P"]["email_notes"][0]["note"].startswith("Nike offers")


def test_an_email_claude_forgot_is_not_empty_and_is_asked_for_again():
    store, t = Store(state={}), {"A": conversation()}
    sync(t, store, {**json.loads(json.dumps(FIRST)), "emails": []}, SAME)
    one = store.partnerships["A"]["email_notes"][0]
    assert "note" not in one and one["begins"].startswith("Hi! We are Nike") and one["begins"].endswith("...")
    t["A"].append(raw_msg("a3", "A", JEN, "Great!", ts=at(2)))
    sync(t, store, SAME)
    week_later(store)
    c = sync(t, store, {"emails": FIRST["emails"], "deals": []})
    assert "Write a note for email #1." in sent(c) and store.partnerships["A"]["email_notes"][0]["note"].startswith("Nike offers")


def test_notes_of_a_removed_repeat_are_not_lost():
    store, t, _ = started()
    store.partnerships["A"]["deals"].append({"deal_id": 1, "title": "Nike Reel", "status": "Negotiating", "creator_accepted": "Not yet",
                                             "compensation_amount": 800})
    store.partnerships["A"].update(next_deal_id=2)
    store.partnerships["A"]["email_notes"][0]["deals"] = [1]
    t["A"].append(raw_msg("a3", "A", JEN, "Great!", ts=at(2)))
    sync(t, store, SAME)
    assert store.partnerships["A"]["email_notes"][0]["deals"] == [1]
    week_later(store)
    sync(t, store, {"emails": [], "deals": [{"deal_id": 1, "dropped": True}]})
    r = store.partnerships["A"]
    assert [d["deal_id"] for d in r["deals"]] == [0] and all(set(n.get("deals") or [0]) <= {0} for n in r["email_notes"])


def test_a_new_email_is_shown_with_its_subject():
    store, t, _ = started()
    t["A"].append(raw_msg("a3", "A", JEN, "See attached.", ts=at(2)))
    assert "Subject: Collab?" in sent(sync(t, store, SAME))


def test_a_long_thread_read_in_parts_keeps_deals_a_later_part_does_not_mention():
    words = " ".join(f"Shoot update {i}, all fine so far." for i in range(700))
    t = {"L": [raw_msg(f"m{i}", "L", ME if i % 2 else JEN, f"Nike partnership part {i}. {words} {i}", ts=at(i)) for i in range(4)]}
    store = Store(state={})
    c = sync(t, store, json.loads(json.dumps(FIRST)), {"emails": [], "deals": [{"deal_id": 0, "title": "Air Zoom Reel, January"}]}, SAME, SAME,
             cfg={**CFG, "max_tokens_per_read": 12000})
    assert "[Part 1 of" in sent(c, 0) and [d["title"] for d in store.partnerships["L"]["deals"]] == ["Air Zoom Reel, January"]


# ---------------------------------------------------------------- the public log
def test_the_log_shows_what_was_spent_and_nothing_from_the_emails(caplog):
    caplog.set_level(logging.INFO)
    started()
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("Claude:"))
    assert "full read 1 call" in line and "check 1 call" in line and "1,000 in" in line and "$" in line
    assert not any(w in caplog.text for w in ("Nike", "Jen", "Reel", "800"))
