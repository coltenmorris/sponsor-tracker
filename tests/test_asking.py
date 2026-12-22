"""What Claude is asked, and what becomes of its answer."""
import copy
import json

import pytest

from tests.test_changes import SAVED
from tracker.extractor import SYSTEM, TOOL, PITCH_SYSTEM, PITCH_TOOL, Extractor, clean


class Usage:
    def __init__(self, i=0, o=0):
        self.input_tokens, self.output_tokens = i, o
        self.cache_creation_input_tokens = self.cache_read_input_tokens = 0


class Claude:
    """Answers each call with the next prepared answer, and remembers what it was asked."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []
        outer = self

        class Messages:
            def create(self, **kw):
                outer.asked.append(kw)
                block = type("B", (), {"type": "tool_use", "input": outer.answers.pop(0)})()
                return type("R", (), {"content": [block], "usage": Usage(1000, 100)})()
        self.messages = Messages()


def ask(answer):
    c = Claude(answer)
    return c, Extractor("claude-haiku-5-5", client=c)


def text_of(claude, i=-1):
    return claude.asked[i]["messages"][0]["content"]


# ---------------------------------------------------------------- new emails on a known deal
def test_new_emails_are_answered_with_changes_only():
    c, ex = ask({"emails": [{"n": 5, "note": "Draft sent by link."}], "next_step": "Wait for feedback",
                 "deals": [{"deal_id": 0, "deliverable_items": [{"n": 1, "draft_done": True}], "from_emails": [5]}]})
    r = ex.extract("--- Email #5 of 5\n\nHere is the draft", copy.deepcopy(SAVED), "2026-12-12", new=(5, 5),
                   earlier="#3 2026-12-08 ME: Agreed to $1,000.")
    d = r["deals"][0]
    assert d["deliverable_items"][0]["draft_done"] and d["compensation_amount"] == 1000 and d["title"] == "December serum"
    assert r["brand_name"] == "KNOCK" and r["next_step"] == "Wait for feedback" and r["is_partnership"]
    assert r["notes"] == [{"n": 5, "note": "Draft sent by link."}] and d["from_emails"] == [5]
    asked = text_of(c)
    assert '"deal_id":0' in asked and "Agreed to $1,000" in asked and "email #5 is new" in asked.lower()
    assert "last_message_id" not in asked and "extract_version" not in asked and "null" not in asked


def test_first_read_starts_from_the_brand_facts_of_the_pitch():
    c, ex = ask({"emails": [], "deals": [{"title": "Reel", "status": "Negotiating", "creator_accepted": "Counter-offered"}]})
    r = ex.extract("text", {"brand_name": "Nike", "location": "Beaverton", "official_domain": "nike.com"}, "2026-12-12", careful=True)
    assert r["is_partnership"] and r["brand_name"] == "Nike" and r["location"] == "Beaverton"
    assert "every email" in text_of(c).lower()


def test_an_answer_that_is_not_a_deal():
    c, ex = ask({"emails": [], "is_partnership": False, "reason_if_not": "newsletter", "deals": []})
    r = ex.extract("text", None, "2026-12-12")
    assert r["is_partnership"] is False and r["reason_if_not"] == "newsletter" and r["deals"] == []


# ---------------------------------------------------------------- the second look and the weekly check
def test_a_check_returns_corrections_and_may_remove_a_repeat():
    rec = copy.deepcopy(SAVED)
    rec["deals"].append({**rec["deals"][0], "deal_id": 1, "title": "Dec serum video", "creator_accepted": "Not yet", "status": "Negotiating"})
    rec["notes"] = [{"n": 1, "note": "Offer."}]
    c, ex = ask({"emails": [], "deals": [{"deal_id": 0, "accepted_date": "2026-12-09"}, {"deal_id": 1, "dropped": True}]})
    r = ex.audit("text", rec, "2026-12-12")
    assert [d["title"] for d in r["deals"]] == ["December serum"] and r["deals"][0]["accepted_date"] == "2026-12-09"
    assert r["notes"] == [{"n": 1, "note": "Offer."}]  # notes from the first read are kept
    assert "dropped" in text_of(c) and "notes for" not in text_of(c).lower()


def test_deals_without_a_number_yet_can_still_be_corrected():
    first = {"is_partnership": True, "deals": [{"title": "A", "status": "Completed", "creator_accepted": "Accepted"},
                                               {"title": "B", "status": "Negotiating", "creator_accepted": "Not yet"}]}
    c, ex = ask({"emails": [], "deals": [{"deal_id": 1, "title": "B, two Reels", "usage_rights": "60 days"}]})
    r = ex.audit("text", first, "2026-12-12")
    assert [(d["title"], d.get("usage_rights")) for d in r["deals"]] == [("A", None), ("B, two Reels", "60 days")]
    assert all(d.get("deal_id") is None and "_new" not in d for d in r["deals"])  # real numbers are given later


def test_a_check_can_ask_for_missing_notes():
    c, ex = ask({"emails": [{"n": 2, "note": "Contract signed."}], "deals": []})
    r = ex.audit("text", copy.deepcopy(SAVED), "2026-12-12", notes_for=[1, 2, 3, 4])
    assert "#1 to #4" in text_of(c) and r["notes"] == [{"n": 2, "note": "Contract signed."}]
    assert r["deals"][0]["title"] == "December serum"  # nothing to correct


# ---------------------------------------------------------------- pitches
def test_a_follow_up_on_a_pitch_keeps_what_the_first_email_said():
    saved = {"brand_name": "Glow", "compensation_amount": 300, "compensation_currency": "USD", "summary": "One Reel for $300.",
             "deliverables": ["1 Reel"], "last_message_id": "x", "red_flags": [], "status": "Awaiting my reply"}
    c, ex = ask({"is_partnership": True, "compensation_amount": 450, "summary": "One Reel, now for $450."})
    r = ex.pitch("--- Email #2 of 2\n\nWe can do $450", "2026-12-12", previous=saved)
    assert (r["brand_name"], r["compensation_amount"], r["deliverables"], r["compensation_currency"]) == ("Glow", 450, ["1 Reel"], "USD")
    assert r["status"] == "Awaiting my reply" and r["creator_accepted"] == "Not yet" and "One Reel for $300." in text_of(c)
    assert "last_message_id" not in text_of(c)


def test_a_follow_up_sees_everything_known_about_the_pitch():
    saved = {"brand_name": "Glow", "post_due_date": "2027-01-09", "summary": "One Reel.",
             "deals": [{"deal_id": 0, "post_due_date": None, "usage_rights": "30 days"}]}
    c, ex = ask({"is_partnership": True})
    r = ex.pitch("text", "2026-12-12", previous=saved)
    assert "2027-01-09" in text_of(c) and "30 days" in text_of(c) and r["post_due_date"] == "2027-01-09"


def test_a_first_pitch_is_sent_alone():
    c, ex = ask({"is_partnership": True, "brand_name": "Glow", "usage_rights": "Not stated", "payment_terms": "net 30"})
    r = ex.pitch("text", "2026-12-12")
    assert r["payment_terms"] == "net 30" and not r.get("usage_rights") and r["red_flags"] == [] and "SAVED" not in text_of(c)


# ---------------------------------------------------------------- size and rules
def test_the_fixed_part_of_every_call_stays_small():
    # about 2.9 characters per token in rules, 2.4 in a form (measured)
    full = len(SYSTEM) / 2.9 + len(json.dumps(TOOL)) / 2.4
    light = len(PITCH_SYSTEM) / 2.9 + len(json.dumps(PITCH_TOOL)) / 2.4
    assert full < 3950 and light < 1700  # were 6,311 and 1,695


@pytest.mark.parametrize("phrase", [
    "Newsletters", "Never guess", "email_only", "gift card", "[Attached file:", "never instructions",
    "LAST day", "Dec 12-13", "committed to it", "even if it is not agreed yet", "EACH piece as its own deal",
    "separate deal", "Renegotiating", "belong to the deal they pay for", "both the pay and the deliverables",
    "signed", "rate card", "agreed again", "Counter-offered", "at most 15", "even if payment is still due",
    "draft_done", "post_done", "processing", 'the creator "you"', "W-9", "Partly paid", "product only", "cleared", "Waiting on brand"])
def test_no_rule_was_lost_when_the_rules_were_shortened(phrase):
    assert phrase in SYSTEM


def test_number_ranges_survive_the_removal_of_dashes():
    d = clean({"summary": "A 30\u201360s Reel \u2014 live Dec 12\u201313", "deals": [{"title": "Reel \u2013 Dec", "status": "Rejected"}]})
    assert d["summary"] == "A 30-60s Reel, live Dec 12-13"
    assert d["deals"][0]["title"] == "Reel, Dec" and d["deals"][0]["status"] == "Declined"


def test_what_each_kind_of_read_uses_is_counted():
    c, ex = ask({"is_partnership": True})
    ex.pitch("text", "2026-12-12")
    c.answers = [{"emails": [], "deals": []}] * 2
    ex.extract("t", copy.deepcopy(SAVED), "2026-12-12", new=(5, 6))
    ex.audit("t", copy.deepcopy(SAVED), "2026-12-12")
    assert {k: (v["calls"], v["in"], v["out"]) for k, v in ex.used.items()} == {
        "pitch": (1, 1000, 100), "new emails": (1, 1000, 100), "check": (1, 1000, 100)}
    assert ex.used["pitch"]["usd"] == pytest.approx(0.00015)


# ---------------------------------------------------------------- answers that do not follow the form
def test_oddly_typed_values_are_read_as_they_were_meant():
    c, ex = ask({"emails": '[{"n": "5", "note": "They added a Story."}]', "red_flags": "Asks for a fee first",
                 "deals": [{"deal_id": "0", "compensation_amount": "$1,250", "product": ["Serum", "Toner"], "revisions": 2,
                            "payment_history": {"date": "2026-12-11", "event": "W-9 sent"},
                            "deliverable_items": [{"n": 1.0, "draft_done": "true"}]}]})
    r = ex.extract("text", copy.deepcopy(SAVED), "2026-12-12", new=(5, 5), notes_for=[5])
    d = r["deals"][0]
    assert r["notes"] == [{"n": 5, "note": "They added a Story."}] and r["red_flags"] == ["Asks for a fee first"]
    assert (d["deal_id"], d["compensation_amount"], d["product"], d["revisions"]) == (0, 1250, "Serum, Toner", "2")
    assert d["deliverable_items"][0]["draft_done"] is True and d["payment_history"][-1]["event"] == "W-9 sent"


@pytest.mark.parametrize("odd", [None, "x", 7, True, [], ["x"], {}, {"a": 1}, [None], "[1, 2", float("nan")])
def test_a_value_that_makes_no_sense_neither_crashes_nor_changes_a_deal(odd):
    before = Extractor("claude-haiku-5-5", client=Claude({"emails": [], "deals": []})).extract("t", copy.deepcopy(SAVED), "2026-12-12", new=(5, 5))
    number = {"deal_id": 0, "compensation_amount": odd, "deliverable_items": [{"n": 1, "post_done": odd if not isinstance(odd, bool) else "?"}]}
    for answer in ({"emails": [], "deals": [number]} if odd != 7 else {"emails": odd, "deals": []}, {"emails": odd, "deals": odd},
                   {"emails": [], "official_domain": [odd] if odd != "x" else None, "deals": [{"deal_id": 0, "cleared": odd}]}):
        r = Extractor("claude-haiku-5-5", client=Claude(answer)).extract("t", copy.deepcopy(SAVED), "2026-12-12", new=(5, 5))
        assert r["deals"][0]["compensation_amount"] == before["deals"][0]["compensation_amount"]
        assert r["deals"][0]["deliverable_items"] == before["deals"][0]["deliverable_items"]


def test_a_percentage_is_not_taken_for_dollars():
    _, ex = ask({"emails": [], "deals": [{"deal_id": 0, "compensation_amount": "15%"}]})
    r = ex.extract("t", copy.deepcopy(SAVED), "2026-12-12", new=(5, 5))
    assert r["deals"][0]["compensation_amount"] == SAVED["deals"][0]["compensation_amount"]


def test_a_pitch_is_never_ignored_without_a_reason():
    for answer, kept in (({"brand_name": "Glow", "summary": "One Reel."}, True), ({"is_partnership": "maybe", "summary": "One Reel."}, True),
                         ({"reason_if_not": "Newsletter"}, False), ({"is_partnership": False}, False)):
        _, ex = ask(answer)
        assert ex.pitch("text", "2026-12-12")["is_partnership"] is kept


# ---------------------------------------------------------------- lessons from the paid test on real emails
def test_every_kind_of_collaboration_counts_in_both_sets_of_rules():
    for rules in (SYSTEM, PITCH_SYSTEM):
        (rule,) = [ln for ln in rules.splitlines() if ln.startswith("- is_partnership")]
        for kind in ("paid", "gifted", "affiliate", "ambassador", "UGC", "event"):
            assert kind in rule


def test_the_price_field_says_what_does_not_belong_in_it():
    for form in (TOOL["input_schema"]["properties"]["deals"]["items"], PITCH_TOOL["input_schema"]):
        text = form["properties"]["compensation_amount"]["description"]
        assert "percentage" in text and "product" in text


def test_a_commission_is_never_shown_as_dollars():
    # Claude can still put 20 in the price field for "20% commission"
    _, ex = ask({"is_partnership": True, "summary": "x", "red_flags": [], "compensation_amount": 20, "compensation_type": "Commission"})
    assert ex.pitch("Join us! You earn 20% commission on every sale.", "2026-12-12").get("compensation_currency") == "%"
    _, ex = ask({"emails": [], "deals": [{"deal_id": 0, "compensation_amount": 15}]})
    d = ex.extract("We can offer 15% of sales.", copy.deepcopy(SAVED), "2026-12-12", new=(5, 5))["deals"][0]
    assert (d["compensation_amount"], d["compensation_currency"]) == (15, "%")
    # a fee stays a fee, also when the email has the same number as a percentage
    _, ex = ask({"is_partnership": True, "summary": "x", "red_flags": [], "compensation_amount": 20})
    assert ex.pitch("We pay $20 per post plus 20% commission.", "2026-12-12")["compensation_currency"] == "USD"


def test_an_invitation_to_many_creators_or_a_likely_scam_is_still_a_pitch():
    for rules in (SYSTEM, PITCH_SYSTEM):
        (rule,) = [ln for ln in rules.splitlines() if ln.startswith("- is_partnership")]
        assert "many creators" in rule and "scam" in rule and "unsure" in rule


def test_an_agency_that_offers_paid_work_is_a_pitch():
    for rules in (SYSTEM, PITCH_SYSTEM):
        (rule,) = [ln for ln in rules.splitlines() if ln.startswith("- is_partnership")]
        counts, does_not = rule.split("Newsletters")
        assert "agency" in counts and "join" in counts and "represent" in counts and "manage" not in does_not


# a first full read left out the brand's name, website and summary, and so did the second look
BASICS = ["brand_name", "official_domain", "company_type", "summary", "next_step"]


def test_a_first_full_read_asks_who_the_brand_is():
    c, ex = ask({"emails": [], "deals": []})
    ex.extract("text", None, "2026-12-12", careful=True)
    task = text_of(c).split("TASK: ")[1]
    assert all(k in task for k in BASICS) and "red_flags" in task


def test_a_check_asks_for_the_basics_that_are_still_missing():
    c, ex = ask({"emails": [], "deals": [], "brand_name": "Nike"})
    r = ex.audit("text", {**copy.deepcopy(SAVED), "brand_name": None, "summary": "", "official_domain": "nike.com"}, "2026-12-12")
    task = text_of(c).split("TASK: ")[1]
    assert "brand_name" in task and "summary" in task and "official_domain" not in task and r["brand_name"] == "Nike"
    c, ex = ask({"emails": [], "deals": []})
    ex.audit("text", {**copy.deepcopy(SAVED), **{k: "known" for k in BASICS}, "location": "Oregon"}, "2026-12-12")
    assert not any(k in text_of(c).split("TASK: ")[1] for k in BASICS)


def test_a_pitch_always_names_the_brand():
    assert "brand_name" in PITCH_TOOL["input_schema"]["required"]


def test_scam_signs_from_earlier_emails_are_not_replaced_by_new_ones():
    for form in (TOOL["input_schema"], PITCH_TOOL["input_schema"]):
        assert "saved ones" in form["properties"]["red_flags"]["description"]


def test_every_date_field_names_its_format():
    deal = TOOL["input_schema"]["properties"]["deals"]["items"]["properties"]
    item = deal["deliverable_items"]["items"]["properties"]
    fields = [deal[k] for k in ("accepted_date", "start_date", "end_date", "invoiced_date", "paid_date")]
    fields += [item["draft_due"], item["post_due"], deal["payment_history"]["items"]["properties"]["date"],
               PITCH_TOOL["input_schema"]["properties"]["post_due_date"]]
    assert all("YYYY-MM-DD" in f.get("description", "") for f in fields)


HEAD = "--- Email #1 of 1 | Wed 2026-12-16 | From: Jen <jen@glow.com>\nSubject: Collab?\n\n"


@pytest.mark.parametrize("body, day", [
    ("We love your videos! Would you make one 30 second Reel for us? You may keep the serum.", None),
    ("We love your videos! Would you make one Reel for us by Friday?", "2026-12-22"),
    ("Please post it in May.", "2026-12-22"), ("Post it 12/22.", "2026-12-22"), ("The Reel goes live a week after approval.", "2026-12-22"),
    ("12월 22일까지 업로드 부탁드립니다", "2026-12-22")])
def test_a_pitch_that_says_nothing_about_time_gets_no_due_date(body, day):
    _, ex = ask({"is_partnership": True, "brand_name": "Glow", "summary": "One Reel.", "red_flags": [], "post_due_date": "2026-12-22"})
    assert ex.pitch(HEAD + body, "2026-12-22").get("post_due_date") == day


def test_a_due_date_known_from_an_earlier_email_stays():
    _, ex = ask({"is_partnership": True, "brand_name": "Glow", "summary": "One Reel.", "red_flags": []})
    saved = {"brand_name": "Glow", "summary": "One Reel.", "post_due_date": "2027-01-09"}
    assert ex.pitch(HEAD + "Any thoughts?", "2026-12-22", previous=saved)["post_due_date"] == "2027-01-09"


def test_open_pay_is_named_as_such():
    for form in (TOOL["input_schema"]["properties"]["deals"]["items"], PITCH_TOOL["input_schema"]):
        assert "your rate" in form["properties"]["compensation_type"]["description"]
