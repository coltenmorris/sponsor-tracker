"""Deal identity, kept details, weekly re-checks, the daily budget, the sync gate and page size."""
import copy
from datetime import datetime, timedelta, timezone

import pytest

from tests.test_tracker import CFG, ME, FakeExtractor, FakeGmail, raw_msg
from tracker import changes
from tracker.deals import assign_ids, reconcile
from tracker.gate import should_run
from tracker.main import run
from tracker.payments import apply_edits
from tracker.site import deal_id, deal_rows
from tracker.store import Store

A = {"title": "Sept Reel", "compensation_amount": 1000, "status": "Completed", "creator_accepted": "Accepted",
     "deliverables": ["Reel"]}
B = {"title": "Dec Reel", "compensation_amount": 1500, "status": "In progress", "creator_accepted": "Accepted",
     "deliverables": ["Reel"], "post_due_date": "2027-01-10", "accepted_date": "2026-11-20",
     "payment_history": [{"date": "2026-12-01", "event": "Invoice sent"}]}


def saved(*deals):
    return Store(state={"partnerships": {"T": {"thread_id": "T", "deals": copy.deepcopy(list(deals))}}}).partnerships["T"]


def merged(prev, deals, mode="update"):
    data = {"deals": copy.deepcopy(deals)}
    reconcile(data, prev, mode)
    data["next_deal_id"] = assign_ids(data, prev)
    return data


def test_edits_stay_on_their_deal():
    prev = saved(A, B)
    assert [deal_id(r) for r in deal_rows(prev)] == ["T-0", "T-1"]  # same ids edits already use
    nov = {"title": "Nov Story", "compensation_amount": 300, "status": "Completed", "creator_accepted": "Accepted",
           "deliverables": ["Story"]}
    data = merged(prev, [A, nov, B])
    rows = deal_rows({"thread_id": "T", **data})
    apply_edits(rows, {"deals": {"T-1": {"payment_status": "Paid"}}}, deal_id)
    assert [r["title"] for r in rows if r.get("_edit")] == ["Dec Reel"]
    assert [d["deal_id"] for d in data["deals"]] == [0, 2, 1] and data["next_deal_id"] == 3


def test_numbers_are_never_reused():
    data = merged({**saved(A, B), "next_deal_id": 9}, [A, B, {"title": "New", "status": "Negotiating"}])
    assert [d["deal_id"] for d in data["deals"]] == [0, 1, 9]


@pytest.mark.parametrize("given", [None, 1])
def test_renamed_deal_is_not_counted_twice(given):
    data = merged(saved(A, B), [A, {**B, "title": "December Reel", "deal_id": given}])
    assert [(d["title"], d["deal_id"]) for d in data["deals"]] == [("Sept Reel", 0), ("December Reel", 1)]


def test_similar_but_separate_deals_are_both_kept():
    v = [{**B, "title": f"Winter package, video {i} of 3"} for i in (1, 2, 3)]
    data = merged(saved(*v), [v[0], v[2]])  # the answer forgot video 2
    assert [d["title"][-6:] for d in data["deals"]] == ["1 of 3", "2 of 3", "3 of 3"]
    # a new offer at the same price is not the finished deal, even if Claude reuses its number
    new = {"title": "Serum Reel", "compensation_amount": 1000, "status": "Negotiating", "creator_accepted": "Not yet",
           "deal_id": 0}
    assert [d["deal_id"] for d in merged(saved(A), [new])["deals"]] == [0, 1]


def test_left_out_details_are_kept_but_cancelled_ones_go():
    bare = {"title": "Dec Reel", "status": "In progress", "creator_accepted": "Accepted", "deliverables": []}
    d = merged(saved(B), [bare])["deals"][0]
    assert d["post_due_date"] == "2027-01-10" and d["compensation_amount"] == 1500
    assert d["payment_history"] == B["payment_history"] and d["deliverables"] == ["Reel"]
    d = merged(saved(B), [{**bare, "cleared": ["post_due_date"]}])["deals"][0]
    assert not d.get("post_due_date") and "cleared" not in d
    assert merged(saved(B), [{**bare, "post_due_date": "2027-02-01"}])["deals"][0]["post_due_date"] == "2027-02-01"
    done = {**bare, "deliverable_items": [{"item": "Reel", "post_done": True}]}
    assert not merged(saved(B), [done])["deals"][0].get("post_due_date")  # posted, so nothing is due


def test_lining_up_deals_leaves_the_saved_record_alone():
    prev = saved({"title": "A", "creator_accepted": "Accepted", "deliverable_items": [{"item": "1 Reel", "draft_due": None}]},
                 {"title": "B", "creator_accepted": "Accepted", "deliverable_items": [{"item": "1 Story"}]})
    before = copy.deepcopy(prev)
    out = merged(prev, [{"deal_id": 0, "title": "A"}])
    for d in out["deals"]:  # later steps fill in dates and statuses
        d["status"] = "Agreed"
        d["deliverable_items"][0]["draft_due"] = "2027-01-03"
    assert prev == before  # or the change log would miss it


def test_full_recheck_corrects_dates_and_keeps_payments():
    dup = {**B, "title": "December Barrier Reel"}
    data = merged(saved(B, dup), [{**B, "title": "Dec Barrier Reel", "post_due_date": "2026-12-20", "payment_history": []}],
                  "recheck")
    assert len(data["deals"]) == 1  # an old duplicate goes away
    assert data["deals"][0]["post_due_date"] == "2026-12-20"
    assert data["deals"][0]["payment_history"] == B["payment_history"]
    assert len(merged(saved(A, B), [A], "recheck")["deals"]) == 2  # an accepted deal is never lost


def live_thread(tid, n=1):
    return [raw_msg(f"{tid}a", tid, "jen@nike.com", "Nike sponsored Reel $800"),
            raw_msg(f"{tid}b", tid, ME, "Yes, agreed", ts=int(datetime.now().timestamp() * 1000))]


class Costly(FakeExtractor):
    def __init__(self, each, est):
        super().__init__()
        self.spent, self.each, self.est, self.seen = 0.0, each, est, []

    def estimate(self, chars, out):
        return self.est

    def extract(self, text, *a, **k):
        self.spent += self.each
        self.seen.append((text, k.get("careful", False)))
        return super().extract(text, *a, **k)


def test_weekly_recheck_one_per_run_and_not_again_for_a_week():
    gm, store, ex = FakeGmail({t: live_thread(t) for t in ("T1", "T2")}), Store(state={}), Costly(0, 0)
    cfg = {**CFG, "recheck_live_deals_days": 7, "recheck_per_run": 1}
    run(cfg, gm, ex, store, check_dns=False)
    assert len(ex.seen) == 2
    run(cfg, gm, ex, store, check_dns=False)
    assert len(ex.seen) == 2  # just read in full
    old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    for r in store.partnerships.values():
        r["full_read_at"] = old
    run(cfg, gm, ex, store, check_dns=False)
    assert len(ex.seen) == 2  # a week later, but no email came in since: nothing to catch
    for t, raws in gm.threads.items():
        raws.append(raw_msg(f"{t}c", t, "jen@nike.com", "Nike: great, $800", ts=int(datetime.now().timestamp() * 1000) + 5))
    cfg["recheck_live_deals_days"] = 0
    run(cfg, gm, ex, store, check_dns=False)
    assert len(ex.seen) == 4 and not any(careful for _, careful in ex.seen[2:])  # just the new emails
    cfg["recheck_live_deals_days"] = 7
    for expect in (5, 6, 6):
        run(cfg, gm, ex, store, check_dns=False)
        assert len(ex.seen) == expect
    assert all(careful for _, careful in ex.seen[4:])


def test_recheck_without_room_reads_only_the_new_email():
    thread = live_thread("T1")
    gm, store, ex = FakeGmail({"T1": thread}), Store(state={}), Costly(0, 0)
    cfg = {**CFG, "recheck_live_deals_days": 7, "daily_budget_usd": 0.05}
    run(cfg, gm, ex, store, check_dns=False)
    store.partnerships["T1"]["full_read_at"] = ""
    store.state["spend"]["usd"] = 0.03
    ex.est = 0.021  # does not fit in what is left of today's $0.05
    run(cfg, gm, ex, store, check_dns=False)
    assert len(ex.seen) == 1 and store.state["pending"] == []  # nothing new: wait, still due
    thread.append(raw_msg("T1c", "T1", "jen@nike.com", "Nike: the brief is attached $800", ts=1_990_000_000_000))
    ex.estimate = lambda sent, out: 0.021 if out == 1500 else 0.001  # the check does not fit, the new email does
    run(cfg, gm, ex, store, check_dns=False)
    assert len(ex.seen) == 2 and not ex.seen[-1][1]


def test_threads_read_together_stay_within_the_budget():
    from tracker.batching import Batcher

    threads = {f"T{i}": live_thread(f"T{i}") for i in range(40)}
    ex, store = Costly(0.0085, 0.009), Store(state={})
    ex.batcher = Batcher(None)
    cfg = {**CFG, "daily_budget_usd": 0.05, "batch_wave_size": 15}
    s = run(cfg, FakeGmail(threads), ex, store, check_dns=False)
    assert 0 < s["spent_today_usd"] <= 0.05 and s["errors"] == 0
    assert len(store.state["pending"]) == 40 - s["new"]  # the rest wait, none are lost


def test_end_of_a_long_new_email_is_read():
    thread = live_thread("T1")
    gm, store, ex = FakeGmail({"T1": thread}), Store(state={}), Costly(0, 0)
    run(CFG, gm, ex, store, check_dns=False)
    thread.append(raw_msg("T1c", "T1", "jen@nike.com", "Nike terms. " + "word " * 2500 + "POST BY FRIDAY", ts=1_990_000_000_000))
    run(CFG, gm, ex, store, check_dns=False)
    assert "POST BY FRIDAY" in ex.seen[-1][0]


@pytest.mark.parametrize("now,last,go", [
    ("2026-12-22T16:07", "2026-12-21T17:05", False),  # 11:07 AM in New York
    ("2026-12-22T17:07", "2026-12-21T23:32", True),   # just after noon
    ("2026-12-22T19:37", "2026-12-22T17:09", False),  # already done today
    ("2026-12-22T17:07", "2026-12-22T14:00", True),   # a manual sync in the morning doesn't count
    ("2026-07-01T16:07", "2026-06-30T16:09", True),   # summer time
    ("2026-07-01T15:37", "2026-06-30T16:09", False),
    ("2026-12-23T06:00", "2026-12-21T17:05", True),   # a whole day was missed
])
def test_one_sync_a_day_after_noon(now, last, go):
    t = lambda s: datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
    assert should_run(t(now), t(last))[0] is go


def test_locked_page_is_compressed():
    from tracker import vault

    page = "<p>deal row</p>" * 20000
    assert len(vault.lock_page(page, "Deals", b"k" * 32)) < len(page) / 10


# ---------------------------------------------------------------- one offer listed twice
PACKAGE = {"deal_id": 3, "title": "Long-term package, 3 videos (one due Dec 20, 2026)", "status": "Agreed", "creator_accepted": "Accepted",
           "compensation_amount": 2400, "compensation_currency": "USD", "deliverables": ["3 videos for the long-term package"],
           "deliverable_items": [{"item": "Long-term package video", "post_due": "2026-12-20"}]}
AGAIN = {"deal_id": 4, "title": "Long-term package, 3 videos", "status": "Waiting on brand", "creator_accepted": "Not yet",
         "compensation_amount": 2400, "compensation_currency": "USD", "payment_terms": "Net 30", "deliverables": [], "deliverable_items": []}


def test_an_offer_listed_twice_is_one_deal():
    r = {"deals": copy.deepcopy([PACKAGE, AGAIN]), "status": "Waiting on brand", "creator_accepted": "Not yet",
         "email_notes": [{"id": "m1", "deals": [4]}, {"id": "m2", "deals": [3, 4]}, {"id": "m3", "deals": [1]}, {"id": "m4"}]}
    changes.join_repeats(r)
    assert [(d["deal_id"], d["status"], d["creator_accepted"], d["payment_terms"]) for d in r["deals"]] == [(3, "Agreed", "Accepted", "Net 30")]
    assert r["deals"][0]["title"] == PACKAGE["title"] and len(r["deals"][0]["deliverable_items"]) == 1
    assert (r["status"], r["creator_accepted"]) == ("Agreed", "Accepted")  # the conversation's own fields copy its newest deal
    assert [n.get("deals") for n in r["email_notes"]] == [[3], [3], [1], None]


@pytest.mark.parametrize("agreed, other", [
    ("Long-term package, 3 videos (due December 20, 2026)", "Long-term package, 3 videos"),
    ("Long-term package: 3 videos, due Dec 20", "3 video long-term package"),
    ("Long-term package, 3 videos (first due December 20)", "The long-term package deal: 3 videos by Dec 20th"),
    ("Glow serum Reel", "Glow serum Reel for Instagram"),
])
def test_the_same_name_with_or_without_a_date_is_the_same_offer(agreed, other):
    r = {"deals": copy.deepcopy([{**PACKAGE, "title": agreed}, {**AGAIN, "title": other}])}
    changes.join_repeats(r)
    assert [d["title"] for d in r["deals"]] == [agreed]


@pytest.mark.parametrize("agreed, other", [
    ({}, {"compensation_amount": 3000}),                       # other pay
    ({}, {"compensation_amount": None}),                       # no pay to compare
    ({}, {"title": "Second long-term package, 3 videos"}),     # a second one
    ({}, {"title": "Long-term package, 6 videos"}),
    ({"title": "Spring package, video 1 of 3"}, {"title": "Spring package, video 2 of 3"}),
    ({"title": "Spring package, video 1 of 3"}, {"title": "Spring package, video 3 of 3"}),
    ({"title": "Spring package, video 3 of 3"}, {"title": "Spring package, video 1 of 3"}),
    ({"title": "Glow serum Reel 1/2"}, {"title": "Glow serum Reel 2/2"}),
    ({"title": "Glow serum Reel #2"}, {"title": "Glow serum Reel"}),
    ({"title": "Second glow serum Reel"}, {"title": "Glow serum Reel"}),
    ({"title": "Glow serum Reel"}, {"title": "Glow serum Reel, due January 15"}),  # the next one, at the same price
    ({"title": "Glow serum Reel (December 20)"}, {"title": "Glow serum Reel (January 15)"}),
    ({}, {"deliverable_items": [{"item": "1 video", "post_due": "2027-01-15"}]}),
    ({}, {"post_due_date": "2027-01-15"}),
    ({"title": "October glow serum Reel"}, {"title": "Glow serum Reel"}),
    ({"title": "Glow serum Reel and Story"}, {"title": "Glow serum Story"}),
    ({"title": "December Reel"}, {"title": "Reel"}),           # nothing in common but "Reel"
    ({"status": "Completed"}, {}),                             # finished: this is the next offer
    ({"creator_accepted": "Counter-offered", "status": "Negotiating"}, {}),
    ({}, {"creator_accepted": "Declined", "status": "Declined"}),
    ({}, {"creator_accepted": "Accepted", "status": "Agreed"}),
])
def test_different_offers_stay_apart(agreed, other):
    r = {"deals": copy.deepcopy([{**PACKAGE, **agreed}, {**AGAIN, **other}]), "status": "Negotiating"}
    before = copy.deepcopy(r)
    changes.join_repeats(r)
    assert r == before


def test_a_repeat_that_is_already_saved_is_joined_when_the_deals_are_read():
    r = saved(PACKAGE, AGAIN)
    assert [d["deal_id"] for d in r["deals"]] == [3] and r["next_deal_id"] == 5 and r["creator_accepted"] == "Accepted"


def test_a_sync_does_not_list_an_agreed_deal_again():
    t = {"T": [raw_msg("m1", "T", "Mina <mina@brand.com>", "Paid partnership: 3 videos for $2,400"), raw_msg("m2", "T", ME, "Deal!")]}
    first = {"is_partnership": True, "brand_name": "Brand", "red_flags": [], "deals": [{k: v for k, v in PACKAGE.items() if k != "deal_id"}]}
    store, claude = Store(state={}), FakeExtractor()
    claude.extract = lambda *a, **kw: copy.deepcopy(first)
    run(CFG, FakeGmail(t), claude, store, check_dns=False)
    t["T"].append(raw_msg("m3", "T", "Mina <mina@brand.com>", "Here is the brief"))
    again = {**first, "deals": [{**PACKAGE, "deal_id": 0}, {k: v for k, v in AGAIN.items() if k != "deal_id"}]}
    claude.extract = lambda *a, **kw: copy.deepcopy(again)
    run(CFG, FakeGmail(t), claude, store, check_dns=False)
    r = store.partnerships["T"]
    assert [(d["deal_id"], d["creator_accepted"]) for d in r["deals"]] == [(0, "Accepted")] and r["creator_accepted"] == "Accepted"
