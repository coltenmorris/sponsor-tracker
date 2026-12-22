"""Claude answers with changes only; the rest of a saved deal must stay exactly as it was."""
import copy
import json

from tracker.changes import expand, slim

REEL = {"item": "1 Instagram Reel", "platform": "Instagram", "draft_due": "2026-12-13", "post_due": "2026-12-17",
        "keep_live": "30 days", "draft_done": None, "post_done": None, "notes": None}
STORIES = {"item": "2 Stories", "platform": "Instagram", "draft_due": None, "post_due": "2026-12-18",
           "keep_live": None, "draft_done": None, "post_done": None, "notes": "With link sticker"}
DEAL = {"deal_id": 0, "title": "December serum", "partnership_type": "Paid sponsorship", "status": "In progress",
        "creator_accepted": "Accepted", "acceptance_evidence": "Sounds good", "accepted_date": "2026-12-08",
        "compensation_amount": 1000, "compensation_currency": "USD", "compensation_type": "Flat fee",
        "compensation_text": "$1,000 flat", "deliverables": ["1 Instagram Reel", "2 Stories"],
        "deliverable_items": [REEL, STORIES], "draft_due_date": "2026-12-13", "post_due_date": "2026-12-17",
        "start_date": None, "end_date": None, "deadlines_text": None, "source_emails": "#1 offer; #3 ME agreed",
        "payment_status": "Not invoiced", "invoiced_date": None, "paid_date": None, "payment_history": []}
SAVED = {"thread_id": "T", "is_partnership": True, "brand_name": "KNOCK", "official_domain": "knock.kr",
         "official_domain_source": "known", "agency_name": None, "agency_domain": None, "company_type": "DTC",
         "location": "Seoul", "red_flags": [], "summary": "One Reel for $1,000.", "next_step": "Send the draft",
         "extract_version": 5, "message_count": 4, "updated_at": "x", "subject": "Hi", "last_message_id": "m4",
         **{k: v for k, v in DEAL.items() if k not in ("deal_id", "title", "source_emails")}, "deals": [DEAL]}


def saved(**deal):
    r = copy.deepcopy(SAVED)
    r["deals"][0].update(deal)
    return r


# ---------------------------------------------------------------- what Claude is sent
def test_saved_record_is_sent_without_empty_fields_copies_or_bookkeeping():
    s = slim(SAVED)
    assert s["brand_name"] == "KNOCK" and "agency_name" not in s and "thread_id" not in s and "status" not in s
    assert s["location"] == "Seoul"  # shown, so Claude does not write it again
    assert not {"extract_version", "updated_at", "message_count", "subject"} & set(s)
    d = s["deals"][0]
    assert d["deal_id"] == 0 and d["compensation_amount"] == 1000 and "start_date" not in d
    assert "deliverables" not in d and "draft_due_date" not in d  # the items say it already
    assert [x["n"] for x in d["deliverable_items"]] == [1, 2] and "notes" not in d["deliverable_items"][0]
    assert len(json.dumps(s)) < 0.5 * len(json.dumps(SAVED, indent=1))


def test_an_older_records_only_deal_is_completed_from_the_thread():
    from tracker.changes import numbered

    old = saved(usage_rights=None, compensation_text=None, draft_due_date=None)
    old.update(compensation_text="$1,000 flat, plus 10% commission", start_date="2026-12-01")
    d = numbered(old)["deals"][0]
    assert d["compensation_text"].endswith("commission") and d["start_date"] == "2026-12-01"
    assert d["draft_due_date"] is None  # its deliverables say when the draft is due (or that it is done)
    two = {**old, "deals": old["deals"] + [{"deal_id": 1, "title": "B", "compensation_text": None}]}
    assert numbered(two)["deals"][1]["compensation_text"] is None  # with several deals, the thread's fields can be another one's


# ---------------------------------------------------------------- laying changes over a saved deal
def test_no_changes_leaves_every_detail_as_it_was():
    r = expand(saved(), {"is_partnership": True})
    assert r["deals"] == [DEAL]
    for k in ("brand_name", "official_domain", "summary", "next_step", "status", "compensation_amount", "deliverables"):
        assert r[k] == SAVED[k], k


def test_only_the_changed_details_change():
    r = expand(saved(), {"next_step": "Wait for feedback", "deals": [
        {"deal_id": 0, "deliverable_items": [{"n": 1, "draft_done": True}], "usage_rights": "60 days, brand channels"}]})
    d = r["deals"][0]
    assert d["deliverable_items"] == [{**REEL, "draft_done": True}, STORIES]
    assert d["usage_rights"] == "60 days, brand channels" and r["next_step"] == "Wait for feedback"
    assert {k: v for k, v in d.items() if k not in ("deliverable_items", "usage_rights", "draft_due_date")} \
        == {k: v for k, v in DEAL.items() if k not in ("deliverable_items", "draft_due_date")}
    assert d["draft_due_date"] is None and d["post_due_date"] == "2026-12-17"  # the draft is in, the post is next


def test_a_moved_date_moves_the_deals_next_date_too():
    d = expand(saved(), {"deals": [{"deal_id": 0, "deliverable_items": [{"n": 1, "post_due": "2027-01-05"}]}]})["deals"][0]
    assert d["deliverable_items"][0]["post_due"] == "2027-01-05"
    assert d["post_due_date"] == "2026-12-18"  # the Stories are now the first to go live


def test_new_and_dropped_deliverables():
    d = expand(saved(), {"deals": [{"deal_id": 0, "deliverable_items": [
        {"n": 2, "dropped": True}, {"item": "1 TikTok", "post_due": "2027-01-10"}]}]})["deals"][0]
    assert d["deliverables"] == ["1 Instagram Reel", "1 TikTok"]
    assert [x["item"] for x in d["deliverable_items"]] == d["deliverables"] and "dropped" not in d["deliverable_items"][1]


def test_one_more_deliverable_does_not_replace_the_only_one():
    one = saved(deliverable_items=[copy.deepcopy(REEL)], deliverables=["1 Instagram Reel"])
    d = expand(one, {"deals": [{"deal_id": 0, "deliverable_items": [{"item": "1 TikTok"}]}]})["deals"][0]
    assert d["deliverables"] == ["1 Instagram Reel", "1 TikTok"]
    # the same Reel in other words is still one Reel
    d = expand(one, {"deals": [{"deal_id": 0, "deliverable_items": [{"item": "1 Reel (30-60s)", "keep_live": "60 days"}]}]})["deals"][0]
    assert len(d["deliverable_items"]) == 1 and d["deliverable_items"][0]["keep_live"] == "60 days"
    assert d["deliverables"] == ["1 Reel (30-60s)"] and d["deliverable_items"][0]["post_due"] == "2026-12-17"


def test_new_payment_events_are_added_once():
    old = [{"date": "2026-12-18", "event": "Invoice sent ($1,000)"}]
    d = expand(saved(payment_history=old, payment_status="Invoiced"), {"deals": [{"deal_id": 0, "payment_status": "Paid",
               "paid_date": "2026-12-21", "payment_history": [{"date": "2026-12-18", "event": "Invoice for $1,000 sent"},
                                                              {"date": "2026-12-21", "event": "Payment received ($1,000)"}]}]})["deals"][0]
    assert [e["event"] for e in d["payment_history"]] == ["Invoice sent ($1,000)", "Payment received ($1,000)"]
    assert d["payment_status"] == "Paid"


def test_a_cancelled_detail_is_emptied_and_stays_empty():
    from tracker.deals import reconcile

    r = expand(saved(), {"deals": [{"deal_id": 0, "cleared": ["post_due_date", "compensation_text"]}]})
    reconcile(r, saved(), "update")
    d = r["deals"][0]
    assert not d["compensation_text"] and not d["post_due_date"]
    assert not any(x["post_due"] for x in d["deliverable_items"]) and d["draft_due_date"] == "2026-12-13"


def test_a_finished_drafts_date_does_not_come_back():
    from tracker.deals import reconcile

    r = expand(saved(), {"deals": [{"deal_id": 0, "deliverable_items": [{"n": 1, "draft_done": True}]}]})
    reconcile(r, saved(), "update")
    assert r["deals"][0]["draft_due_date"] is None and r["deals"][0]["post_due_date"] == "2026-12-17"


def test_a_check_that_renames_a_deal_keeps_its_number():
    from tracker.deals import reconcile

    rec = saved(compensation_amount=None)
    r = expand(rec, {"deals": [{"deal_id": 0, "title": "Holiday barrier cream"}]}, may_drop=True)
    reconcile(r, rec, "recheck")
    assert [(d["deal_id"], d["title"]) for d in r["deals"]] == [(0, "Holiday barrier cream")]


def test_a_check_that_renames_one_of_two_deals_makes_no_duplicate():
    from tracker.deals import assign_ids, reconcile

    rec = saved(compensation_amount=None)
    rec["deals"].append({**copy.deepcopy(DEAL), "deal_id": 1, "title": "Winter tour", "compensation_amount": None, "accepted_date": "2026-12-11"})
    rec["next_deal_id"] = 2
    r = expand(rec, {"deals": [{"deal_id": 1, "title": "Store opening visit"}, {"title": "New toner", "compensation_amount": 300}]}, may_drop=True)
    reconcile(r, rec, "recheck")
    assert assign_ids(r, rec) == 3
    assert [(d["deal_id"], d["title"]) for d in r["deals"]] == [(0, "December serum"), (1, "Store opening visit"), (2, "New toner")]


def test_only_a_deal_called_by_its_number_can_be_removed():
    rec = saved()
    for guess in ({"title": "December serum", "dropped": True}, {"deal_id": 7, "title": "December serum", "dropped": True}):
        assert len(expand(rec, {"deals": [guess]}, may_drop=True)["deals"]) == 1
    assert expand(rec, {"deals": [{"deal_id": 0, "dropped": True}]}, may_drop=True)["deals"] == []


def test_a_deal_both_removed_and_updated_in_one_answer_stays():
    gone, more = {"deal_id": 0, "dropped": True}, {"deal_id": 0, "product": "Toner"}
    for answer in ([gone, more], [more, gone]):
        assert [d["product"] for d in expand(saved(), {"deals": answer}, may_drop=True)["deals"]] == ["Toner"]


def test_a_second_piece_with_its_own_date_is_not_the_first_one():
    one = saved(deliverable_items=[copy.deepcopy(REEL)], deliverables=["1 Instagram Reel"])
    d = expand(one, {"deals": [{"deal_id": 0, "deliverable_items": [{"item": "1 Instagram Reel", "post_due": "2027-01-20"}]}]})["deals"][0]
    assert [x["post_due"] for x in d["deliverable_items"]] == ["2026-12-17", "2027-01-20"] and len(d["deliverables"]) == 2


def test_a_new_deal_is_added_after_the_saved_ones():
    r = expand(saved(), {"deals": [{"title": "January cream", "status": "Awaiting my reply", "creator_accepted": "Not yet",
                                    "compensation_amount": 1500, "deliverable_items": [{"item": "1 Reel"}]}]})
    assert [d["title"] for d in r["deals"]] == ["December serum", "January cream"]
    assert r["deals"][0] == DEAL and r["deals"][1].get("deal_id") is None
    assert r["compensation_amount"] == 1500 and r["status"] == "Awaiting my reply"  # the thread shows its newest deal
    assert r["deals"][1]["compensation_currency"] == "USD"


def test_a_finished_deals_number_is_not_reused_for_a_new_offer():
    done = saved(status="Completed")
    r = expand(done, {"deals": [{"deal_id": 0, "title": "Spring launch", "status": "Negotiating",
                                 "creator_accepted": "Not yet", "compensation_amount": 1000}]})
    assert [d["title"] for d in r["deals"]] == ["December serum", "Spring launch"]
    assert r["deals"][0]["status"] == "Completed"


def test_a_deal_without_a_number_is_found_by_its_title():
    r = expand(saved(), {"deals": [{"title": "december serum", "payment_status": "Invoiced"}]})
    assert len(r["deals"]) == 1 and r["deals"][0]["payment_status"] == "Invoiced"


def test_words_that_mean_nothing_do_not_replace_a_detail():
    r = expand(saved(usage_rights="30 days"), {"summary": "", "deals": [
        {"deal_id": 0, "usage_rights": "Not stated", "compensation_text": None, "exclusivity": "None", "deliverable_items": []}]})
    d = r["deals"][0]
    assert d["usage_rights"] == "30 days" and d["compensation_text"] == "$1,000 flat" and not d.get("exclusivity")
    assert r["summary"] == SAVED["summary"] and len(d["deliverable_items"]) == 2


# ---------------------------------------------------------------- first read
def test_first_read_fills_in_what_code_can_work_out():
    r = expand(None, {"is_partnership": True, "brand_name": "Nike", "summary": "s", "deals": [
        {"title": "A", "status": "Completed", "creator_accepted": "Accepted", "compensation_amount": 300},
        {"title": "B", "status": "Agreed", "creator_accepted": "Accepted", "compensation_amount": 500, "deliverable_items": [
            {"item": "1 Reel", "draft_due": "2027-01-04", "post_due": "2027-01-09"},
            {"item": "1 TikTok", "draft_due": "2027-01-02", "draft_done": True, "post_due": "2027-01-12"}]}]})
    b = r["deals"][1]
    assert b["deliverables"] == ["1 Reel", "1 TikTok"]
    assert (b["draft_due_date"], b["post_due_date"]) == ("2027-01-04", "2027-01-09")
    assert (r["status"], r["compensation_amount"], r["deliverables"]) == ("Agreed", 500, ["1 Reel", "1 TikTok"])
    assert r["red_flags"] == [] and r["official_domain_source"] == "unknown"


def test_an_offer_without_terms_still_gets_a_status():
    r = expand(None, {"is_partnership": True, "brand_name": "Nike", "deals": [{"title": "Spring idea"}]})
    assert (r["deals"][0]["status"], r["deals"][0]["creator_accepted"]) == ("Awaiting my reply", "Not yet")
    r = expand(None, {"is_partnership": True, "brand_name": "Nike", "deals": []})
    assert r["deals"] == [] and (r["status"], r["creator_accepted"]) == ("Awaiting my reply", "Not yet")


def test_answered_questions_go_away_but_unmentioned_ones_stay():
    rec = {**saved(), "open_questions": ["Brand: which shade?"]}
    assert expand(rec, {"deals": []})["open_questions"] == ["Brand: which shade?"]
    assert expand(rec, {"deals": [], "open_questions": []})["open_questions"] == []


def test_a_list_sent_as_text_is_still_read():
    r = expand(None, {"is_partnership": True, "brand_name": "Nike",
                      "deals": json.dumps([{"title": "A", "status": "Negotiating", "creator_accepted": "Not yet"}])})
    assert r["deals"][0]["title"] == "A"
