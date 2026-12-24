import gzip
import re
import base64
import json
from pathlib import Path

import pytest


from tracker.emailparse import parse_thread
from tracker.main import keyword_regex, load_config, run
from tracker.store import Store
from tracker.verify import registrable, verify_sender

ME = "me@gmail.com"
CFG = {**load_config(), "notes_for_saved_deals": False}
PLATFORMS = set(CFG["platform_domains"])
PLAIN = {**CFG, "careful_review_min_messages": 10**6}  # careful review off: tests of the normal read


def raw_msg(mid, tid, frm, body, subject="Collab?", ts=1_700_000_000_000, reply_to=None, auth="", html=False):
    headers = [{"name": "From", "value": frm}, {"name": "To", "value": ME},
               {"name": "Subject", "value": subject},
               {"name": "Date", "value": "Mon, 30 Nov 2026 10:00:00 -0500"}]
    if reply_to:
        headers.append({"name": "Reply-To", "value": reply_to})
    if auth:
        headers.append({"name": "Authentication-Results", "value": auth})
    data = base64.urlsafe_b64encode(body.encode()).decode()
    return {"id": mid, "threadId": tid, "internalDate": str(ts),
            "payload": {"mimeType": "text/html" if html else "text/plain", "headers": headers, "body": {"data": data}}}


def msgs(*raws):
    return parse_thread({"messages": list(raws)})


# ---------------------------------------------------------------- verification
def score(sender, official, brand="Nike", source="known", reply_to=None, auth="", agency=None, flags=()):
    m = msgs(raw_msg("1", "t", sender, "hi", reply_to=reply_to, auth=auth))
    return verify_sender(m, brand, official, source, agency, list(flags), PLATFORMS, check_dns=False)


def test_matching_domain_with_dmarc_is_verified():
    v = score("Jen <jen@nike.com>", "nike.com", auth="mx.google.com; dkim=pass header.i=@nike.com; spf=pass; dmarc=pass")
    assert v.score == 95 and v.label == "Verified"


def test_subdomain_counts_as_match():
    assert score("a@partners.nike.com", "nike.com").score == 85


def test_freemail_impersonation_is_low():
    v = score("Nike Partnerships <nikecollabs@gmail.com>", "nike.com")
    assert v.score < 20 and v.label == "Likely scam"


def test_lookalike_and_misspelled_address():
    assert "Lookalike" in " ".join(score("x@nike-creators.com", "nike.com").reasons)
    assert "Misspelled" in " ".join(score("x@nlke.com", "nike.com").reasons)


def test_reply_to_mismatch_and_red_flags_penalised():
    v = score("a@nike.com", "nike.com", reply_to="pay@scam.io", flags=["asks for $50 shipping fee"])
    assert v.score == 25 and v.label == "Suspicious"


def test_platform_and_agency():
    assert score("a@grin.co", "gymshark.com", brand="Gymshark").score == 60
    assert score("a@bigagency.com", "gymshark.com", brand="Gymshark", agency="bigagency.com").score == 55


def test_na_when_brand_domain_unknown():
    v = score("a@gmail.com", None, brand="", source="unknown")
    assert v.score == "NA" and any("free email" in r for r in v.reasons)


def test_registrable_multi_part_suffix():
    assert registrable("mail.brand.co.uk") == "brand.co.uk"


# ---------------------------------------------------------------- parsing
def test_html_body_and_link_domains():
    m = msgs(raw_msg("1", "t", "a@b.com", '<p>Hi</p><a href="https://www.nike.com/x">site</a><script>bad()</script>', html=True))[0]
    assert "Hi" in m.body and "bad" not in m.body and m.link_domains == ["nike.com"]


def test_keyword_filter():
    kw = keyword_regex(CFG["keywords"])
    assert kw.search("Would love to explore a paid   partnership")
    assert not kw.search("Your order has shipped")


# ---------------------------------------------------------------- end to end
class FakeGmail:
    def __init__(self, threads):
        self.threads = threads

    def my_address(self):
        return ME

    def list_thread_ids(self, q, limit=2000):
        self.last_query, self.last_limit = q, limit
        return list(self.threads)

    def get_thread(self, tid):
        return {"messages": self.threads[tid]}


class FakeExtractor:
    """Pretends to be Claude: reads compensation from the latest text."""

    def __init__(self):
        self.calls = 0

    def extract(self, text, previous, today, note=None, **kw):
        self.calls += 1
        if "Nike" not in text:
            return {"is_partnership": False, "reason_if_not": "newsletter", "deliverables": [], "red_flags": []}
        amt = 800 if "$800" in text else (500 if "$500" in text else None)
        out = {"is_partnership": True, "brand_name": "Nike", "official_domain": "nike.com",
                "official_domain_source": "known", "via_agency_or_platform": False,
                "company_type": "Public enterprise", "industry": "Athletic apparel",
                "location": "Beaverton, OR, USA", "location_source": "known",
                "partnership_type": "Paid sponsorship", "deliverables": ["1 Instagram Reel"],
                "start_date": "2027-01-05", "end_date": None, "compensation_amount": amt,
                "compensation_currency": "USD", "compensation_type": "Flat fee",
                "status": "Agreed" if amt == 800 else "Negotiating", "red_flags": [],
                "creator_accepted": "Accepted" if amt == 800 else "Not yet"}
        if (previous or {}).get("deals"):  # the whole record, with the newest deal brought up to date
            new = {k: out[k] for k in ("compensation_amount", "status", "creator_accepted")}
            out["deals"] = previous["deals"][:-1] + [{**previous["deals"][-1], **new}]
        return out


def test_end_to_end_new_then_update(tmp_path: Path):
    t1 = [raw_msg("m1", "T1", "Jen <jen@nike.com>", "Hi! Nike would love a sponsored Reel. Budget $500.")]
    t2 = [raw_msg("n1", "T2", "news@shop.com", "Big sale on our affiliate program")]
    t3 = [raw_msg("x1", "T3", "friend@gmail.com", "dinner tonight?", subject="hey")]
    gm, ex, store = FakeGmail({"T1": t1, "T2": t2, "T3": t3}), FakeExtractor(), Store(tmp_path)

    stats = run(CFG, gm, ex, store, check_dns=False)
    assert stats["new"] == 1 and stats["ignored"] == 1 and ex.calls == 2  # T3 never hits Claude
    assert store.partnerships["T1"]["compensation_amount"] == 500

    # nothing new -> no Claude calls
    run(CFG, gm, ex, store, check_dns=False)
    assert ex.calls == 2

    # follow-up with no keywords still updates the tracked deal
    t1.append(raw_msg("m2", "T1", ME, "Could you do $800?", ts=1_700_000_100_000))
    t1.append(raw_msg("m3", "T1", "Jen <jen@nike.com>", "Yes, $800 works!", ts=1_700_000_200_000))
    stats = run(CFG, gm, ex, store, check_dns=False)
    rec = store.partnerships["T1"]
    assert stats["updated"] == 1 and rec["compensation_amount"] == 800 and rec["status"] == "Agreed"
    assert {c["field"] for c in rec["history"][-1]["changes"]} == {"compensation_amount", "status", "creator_accepted"}

    store.save(tmp_path / "P.md")
    md = (tmp_path / "P.md").read_text()
    assert "Nike" in md and "USD 800" in md and "—" not in md
    assert (tmp_path / "partnerships.csv").read_text().startswith("Brand,Company type")
    assert json.loads((tmp_path / "state.json").read_text())["last_run"]


def test_failed_thread_is_retried(tmp_path: Path):
    class Boom(FakeExtractor):
        def extract(self, *a):
            raise RuntimeError("api down")

    t1 = [raw_msg("m1", "T1", "jen@nike.com", "Nike sponsorship? $500")]
    store = Store(tmp_path)
    run(CFG, FakeGmail({"T1": t1}), Boom(), store, check_dns=False)
    assert store.state["pending"] == ["T1"]

    class Empty(FakeGmail):
        def list_thread_ids(self, q, limit=2000):
            return []

    run(CFG, Empty({"T1": t1}), FakeExtractor(), store, check_dns=False)
    assert "T1" in store.partnerships and store.state["pending"] == []


# ---------------------------------------------------------------- sheet storage
class _Exec:
    def __init__(self, fn):
        self.fn = fn

    def execute(self):
        return self.fn()


class FakeSheetsSvc:
    """Minimal in-memory stand-in for spreadsheets() with one column per tab."""

    def __init__(self):
        self.tabs = {"Sheet1": []}
        self.hidden = set()

    def get(self, **kw):
        return _Exec(lambda: {"sheets": [{"properties": {"title": t, "sheetId": i}} for i, t in enumerate(self.tabs)]})

    def batchUpdate(self, spreadsheetId, body):
        def go():
            replies = []
            for r in body["requests"]:
                if "addSheet" in r:
                    p = r["addSheet"]["properties"]
                    self.tabs[p["title"]] = []
                    if p.get("hidden"):
                        self.hidden.add(p["title"])
                    replies.append({"addSheet": {"properties": {"sheetId": len(self.tabs) - 1}}})
            return {"replies": replies}
        return _Exec(go)

    def values(self):
        return self

    @staticmethod
    def _parse(rng):
        tab, _, cells = rng.partition("!")
        tab = tab.strip("'")
        start = int("".join(ch for ch in cells.split(":")[0] if ch.isdigit()) or 1)
        return tab, start

    def update(self, spreadsheetId, range, valueInputOption, body):
        def go():
            tab, start = self._parse(range)
            rows = self.tabs[tab]
            for i, row in enumerate(body["values"]):
                idx = start - 1 + i
                while len(rows) <= idx:
                    rows.append([])
                rows[idx] = row
        return _Exec(go)

    def clear(self, spreadsheetId, range):
        def go():
            tab, start = self._parse(range)
            del self.tabs[tab][start - 1:]
        return _Exec(go)

    def get_values(self, tab):
        return self.tabs[tab]


def test_sheet_state_roundtrip_with_chunking(tmp_path):
    from tracker.google_clients import Sheet

    svc = FakeSheetsSvc()
    sheet = Sheet.__new__(Sheet)
    sheet.id, sheet._tabs, sheet.CHUNK = "x", None, 50

    class Wrap:
        def get(self, **kw):
            if "range" in kw:
                tab, _ = svc._parse(kw["range"])
                return _Exec(lambda: {"values": svc.tabs[tab]})
            return svc.get(**kw)

        def __getattr__(self, n):
            return getattr(svc, n)

    sheet.svc = Wrap()
    sheet.svc.values = lambda: sheet.svc  # values().get(range=...) goes through Wrap.get

    assert sheet.read_state() is None
    store = Store(state={"last_run": "2026-12-01T00:00:00+00:00",
                         "partnerships": {"T1": {"thread_id": "T1", "brand_name": "Nike " * 40}}})
    sheet.write_state(store.to_json())
    assert len(svc.tabs[Sheet.STATE_TAB]) > 2 and Sheet.STATE_TAB in svc.hidden
    assert Store(state=sheet.read_state()).partnerships["T1"]["brand_name"].startswith("Nike")

    sheet.write_state(Store(state={"partnerships": {}}).to_json())  # shrinks: old chunks trimmed
    assert sheet.read_state()["partnerships"] == {}


def test_change_log_rows(tmp_path):
    t1 = [raw_msg("m1", "T1", "Jen <jen@nike.com>", "Nike sponsored Reel, $500")]
    gm, ex, store = FakeGmail({"T1": t1}), FakeExtractor(), Store(state={})
    run(CFG, gm, ex, store, check_dns=False)
    t1.append(raw_msg("m2", "T1", "Jen <jen@nike.com>", "Ok $800 works", ts=1_700_000_100_000))
    run(CFG, gm, ex, store, check_dns=False)
    rows = store.change_log_rows()
    assert rows[0][0] == "When (UTC)" and any(r[2] == "compensation_amount" and r[4] == "800" for r in rows[1:])


# ---------------------------------------------------------------- main() storage modes
@pytest.mark.parametrize("in_repo", [True, False])
def test_main_storage_modes(tmp_path, monkeypatch, in_repo):
    import tracker.google_clients as gc
    import tracker.main as tm

    saved = {}

    class FakeSheet:
        def __init__(self, creds, sid):
            pass

        def read_state(self):
            return saved.get("state")

        def write_state(self, text):
            saved["state"] = json.loads(text)

        def write_rows(self, tab, rows, hidden=False):
            saved[tab] = rows

        def format_header(self, tab):
            pass

    t1 = [raw_msg("m1", "T1", "Jen <jen@nike.com>", "Nike sponsored Reel, $500")]
    monkeypatch.setattr(gc, "credentials_from_env", lambda: None)
    monkeypatch.setattr(gc, "Gmail", lambda creds: FakeGmail({"T1": t1}))
    monkeypatch.setattr(gc, "Sheet", FakeSheet)
    monkeypatch.setattr(tm, "Extractor", lambda model, **kw: FakeExtractor())
    monkeypatch.setattr(tm, "ROOT", tmp_path)
    monkeypatch.setattr(tm, "load_config", lambda p=None: {**CFG, "save_deals_to_repo": in_repo})
    monkeypatch.setattr("tracker.verify.has_mx", lambda d: True)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GOOGLE_SHEET_ID", "abc")
    monkeypatch.setattr("tracker.vault.ITERATIONS", 1000)
    monkeypatch.delenv("SITE_PASSWORD", raising=False)
    if in_repo:  # the public repo only gets encrypted deals, so the password is required
        assert tm.main([]) == 1
    monkeypatch.setenv("SITE_PASSWORD", "pw")

    assert tm.main([]) == 0
    assert (tmp_path / "PARTNERSHIPS.md").exists() == in_repo
    if in_repo:
        page = (tmp_path / "docs" / "index.html").read_text()
        assert "Nike" not in page and 'id="vault"' in page
    assert ("state" in saved) == (not in_repo)
    assert saved["Partnerships"][1][0] == "Nike"

    monkeypatch.setenv("GOOGLE_SHEET_ID", "")
    assert tm.main([]) == (0 if in_repo else 1)  # sheet-only mode requires the sheet


# ---------------------------------------------------------------- historic sync + website
def test_backfill_uses_date_keywords_and_higher_cap(tmp_path):
    from datetime import datetime, timezone

    threads = {f"T{i}": [raw_msg(f"m{i}", f"T{i}", "jen@nike.com", f"Nike sponsorship #{i} $500")] for i in range(50)}
    gm, ex = FakeGmail(threads), FakeExtractor()
    store = Store(state={"last_run": "2026-12-01T00:00:00+00:00"})
    since = datetime(2026, 6, 15, 4, tzinfo=timezone.utc)
    stats = run(CFG, gm, ex, store, check_dns=False, backfill_since=since, max_calls=400)
    assert f"after:{int(since.timestamp())}" in gm.last_query
    assert "sponsorship" in gm.last_query and '"brand deal"' in gm.last_query and " OR " in gm.last_query
    assert gm.last_limit == 10000
    assert stats["new"] == 50 and store.state["pending"] == []  # default cap of 40 not applied
    assert store.state["last_run"] > "2026-12-01"  # normal daily runs resume from now


def test_replied_flag_and_classification():
    from tracker.site import classify

    t1 = [raw_msg("m1", "T1", "jen@nike.com", "Nike sponsored Reel, $500")]
    t2 = [raw_msg("a1", "T2", "jen@nike.com", "Nike again $500"),
          raw_msg("a2", "T2", ME, "Interested!", ts=1_700_000_100_000)]
    store = Store(state={})
    run(CFG, FakeGmail({"T1": t1, "T2": t2}), FakeExtractor(), store, check_dns=False)
    assert store.partnerships["T1"]["i_replied"] is False and classify(store.partnerships["T1"]) == "unanswered"
    assert store.partnerships["T2"]["i_replied"] is True and classify(store.partnerships["T2"], "2026-12-02") == "discussion"
    assert classify({"status": "Declined", "i_replied": True}) == "declined"
    assert classify({"status": "New inquiry"}) == "unanswered"  # older records without the flag
    assert classify({"status": "Negotiating"}) == "discussion"
    today = "2026-12-02"
    assert classify({"status": "Agreed", "end_date": "2027-01-10"}, today) == "accepted"
    assert classify({"status": "Agreed", "end_date": "2026-08-01"}, today) == "past"
    assert classify({"status": "Completed"}, today) == "past"
    assert classify({"status": "In progress"}, today) == "accepted"
    # strict check wins once a record has it
    assert classify({"status": "In progress", "creator_accepted": "Counter-offered", "i_replied": True}, today) == "discussion"
    assert classify({"status": "Agreed", "creator_accepted": "Accepted"}, today) == "accepted"
    assert classify({"status": "Went quiet", "i_replied": True}, today) == "quiet"
    assert classify({"status": "Went quiet", "i_replied": False}, today) == "unanswered"


def test_build_site_pages_and_escaping(tmp_path):
    from tracker.site import build_site

    recs = [
        {"thread_id": "A", "brand_name": "<script>alert(1)</script>", "status": "Negotiating", "i_replied": True,
         "deliverables": ["1 Reel <b>"], "verification": {"score": 92, "label": "Verified", "reasons": ['x" onmouseover="y']},
         "last_message_date": "2026-11-01"},
        {"thread_id": "B", "brand_name": "Gymshark", "status": "New inquiry", "i_replied": False,
         "verification": {"score": "NA", "label": "NA"}, "red_flags": ["asks for fee"], "last_message_date": "2026-10-01"},
        {"thread_id": "C", "brand_name": "Oura", "status": "Declined", "i_replied": True,
         "verification": {"score": 15, "label": "Likely scam"}, "last_message_date": "2026-09-01"},
    ]
    counts = build_site(recs, "2026-12-02T12:17:00+00:00", tmp_path)
    assert counts["deals"] == 1 and counts["inbox"] == 1 and counts["unanswered"] == 1 and counts["declined"] == 1
    p1, p2 = (tmp_path / "index.html").read_text(), (tmp_path / "unanswered.html").read_text()
    assert "<script>alert" not in p1 and "&lt;script&gt;" in p1 and 'x" onmouseover' not in p1
    assert "Gymshark" in p2 and "Oura" in p2 and "Gymshark" not in p1
    assert p2.index("Gymshark") < p2.index("Oura")  # awaiting reply rows come before declined
    assert 'data-section="unanswered"' in p2 and 'data-section="declined"' in p2
    assert 'href="/sponsor-tracker/unanswered.html"' in p1 and 'href="/sponsor-tracker/"' in p2 and "privacy.html" in p1
    assert 'href="/winter-ig/analytics.html"' in p1 and 'href="/winter-ig/"' in p2
    assert "Dec 2, 2026" in p1 and "\u2014" not in p1 + p2


def test_page_one_has_active_and_past_accepted(tmp_path):
    from tracker.site import build_site

    recs = [
        {"thread_id": "A", "brand_name": "Hoka", "status": "Negotiating", "i_replied": True, "last_message_date": "2026-11-20"},
        {"thread_id": "B", "brand_name": "Maurten", "status": "Completed", "i_replied": True, "last_message_date": "2026-07-01"},
        {"thread_id": "C", "brand_name": "Whoop", "status": "Went quiet", "i_replied": True, "last_message_date": "2026-08-01"},
    ]
    c = build_site(recs, None, tmp_path, today="2026-12-02")
    p1, p2 = (tmp_path / "index.html").read_text(), (tmp_path / "unanswered.html").read_text()
    assert "Hoka" in p1 and "Maurten" in p1 and "Whoop" not in p1
    assert 'data-section="quiet"' in p2 and "Whoop" in p2
    assert c["deals"] == 2 and c["discussion"] == 1 and c["past"] == 1 and c["inbox"] == 0
    assert 'class="thermal"' in p1 and 'class="thermal"' in p2 and "snow" not in p1


def test_no_paid_out_section_and_label_cleanup(tmp_path):
    from tracker.site import build_site

    recs = [
        {"thread_id": "P1", "brand_name": "Hoka", "status": "Completed", "creator_accepted": "Accepted",
         "i_replied": True, "payment_status": "Paid", "last_message_date": "2026-10-03"},
        {"thread_id": "P4", "brand_name": "Odd", "status": "Expired", "i_replied": True,
         "partnership_type": "Gifted / product seeding", "last_message_date": "2026-08-20"},
    ]
    c = build_site(recs, None, tmp_path, today="2026-12-02")
    p1 = (tmp_path / "index.html").read_text()
    assert "Paid out" not in p1 and 'id="paid"' not in p1
    assert 'class="pill good"><span class="full">Paid<' in p1  # the Payment column shows it instead
    assert c["quiet"] == 1  # "Expired" is treated as went quiet
    p2 = (tmp_path / "unanswered.html").read_text()
    assert "Gifting" in p2 and "Gifted" not in p2.split('<tbody class="grp')[1].split("title=")[0]

    # an accepted deal without the strict acceptance check is re-read even with no new email
    t1 = [raw_msg("m1", "T1", "jen@nike.com", "Nike sponsored Reel, $800")]
    store = Store(state={"partnerships": {"T1": {"thread_id": "T1", "status": "Agreed", "last_message_id": "m1"}}})
    ex = FakeExtractor()
    run(CFG, FakeGmail({"T1": t1}), ex, store, check_dns=False)
    assert ex.calls == 1

def test_extractor_clean_normalises_labels():
    from tracker.extractor import clean

    out = clean({"status": "Expired", "partnership_type": "Gifted / product seeding"})
    assert out["status"] == "Went quiet" and out["partnership_type"] == "Gifting / product seeding"


def test_assets_are_cache_busted(tmp_path):
    from tracker.site import build_site

    (tmp_path / "style.css").write_text("a{}")
    build_site([], None, tmp_path)
    first = (tmp_path / "index.html").read_text()
    assert "style.css?v=" in first and 'style.css?v=0"' not in first
    (tmp_path / "style.css").write_text("a{color:red}")
    build_site([], None, tmp_path)
    assert (tmp_path / "index.html").read_text() != first  # new CSS gives a new link


def test_enforce_acceptance_rules():
    from tracker.main import enforce_acceptance

    d = {"status": "In progress", "creator_accepted": "Not yet"}
    enforce_acceptance(d); assert d["status"] == "Negotiating"
    d = {"status": "Agreed", "creator_accepted": "Counter-offered"}
    enforce_acceptance(d); assert d["status"] == "Negotiating"
    d = {"status": "Negotiating", "creator_accepted": "Accepted"}
    enforce_acceptance(d); assert d["status"] == "Agreed"
    d = {"status": "Completed", "creator_accepted": "Accepted"}
    enforce_acceptance(d); assert d["status"] == "Completed"
    d = {"status": "Awaiting my reply", "creator_accepted": "Declined"}
    enforce_acceptance(d); assert d["status"] == "Declined"


def test_page_one_splits_accepted_from_discussion(tmp_path):
    from tracker.site import build_site

    recs = [
        {"thread_id": "A", "brand_name": "AXIS-Y", "status": "Agreed", "creator_accepted": "Accepted", "i_replied": True,
         "acceptance_evidence": "Sounds good, $1,000 for the Reel works", "accepted_date": "2026-12-02",
         "last_message_date": "2026-12-02"},
        {"thread_id": "B", "brand_name": "Dimple Color", "status": "Negotiating", "creator_accepted": "Counter-offered",
         "i_replied": True, "last_message_date": "2026-11-01"},
        {"thread_id": "C", "brand_name": "Starface", "status": "Awaiting my reply", "creator_accepted": "Not yet",
         "i_replied": True, "last_message_date": "2026-11-02"},
    ]
    c = build_site(recs, None, tmp_path, today="2026-12-02")
    p1 = (tmp_path / "index.html").read_text()
    acc = p1[p1.index('id="deals"'):p1.index('id="discussion"')]
    disc = p1[p1.index('id="discussion"'):]
    assert "AXIS-Y" in acc and "Dimple Color" not in acc and "Starface" not in acc
    assert "Dimple Color" in disc and "Starface" in disc
    assert "You agreed on Dec 2, 2026" in p1 and "counter-offered" in p1
    assert c["accepted"] == 1 and c["discussion"] == 2 and c["deals"] == 3


def test_replied_threads_are_rechecked_once_for_acceptance():
    t1 = [raw_msg("m1", "T1", "jen@nike.com", "Nike sponsored Reel, $500"), raw_msg("m2", "T1", ME, "Interested", ts=1_700_000_100_000)]
    store = Store(state={"partnerships": {"T1": {"thread_id": "T1", "status": "In progress", "i_replied": True,
                                                  "last_message_id": "m2"}}})
    ex = FakeExtractor()
    run(CFG, FakeGmail({"T1": t1}), ex, store, check_dns=False)
    assert ex.calls == 1 and store.partnerships["T1"]["status"] == "Negotiating"  # $500, not accepted


# ---------------------------------------------------------------- repeat deals
def _hoka_thread():
    return {
        "thread_id": "H1", "brand_name": "Hoka", "official_domain": "hoka.com", "industry": "Running footwear",
        "i_replied": True, "last_message_date": "2026-11-28",
        "deals": [
            {"title": "Summer Reel", "status": "Completed", "creator_accepted": "Accepted",
             "compensation_amount": 1000, "compensation_currency": "USD", "deliverables": ["1 Reel"],
             "start_date": "2026-07-01", "payment_status": "Paid", "paid_date": "2026-08-01"},
            {"title": "Fall Stories", "status": "Agreed", "creator_accepted": "Accepted",
             "compensation_amount": 600, "compensation_currency": "USD", "deliverables": ["3 Stories"],
             "start_date": "2026-12-10", "end_date": "2027-01-10", "payment_status": "Not paid"},
            {"title": "Holiday bundle", "status": "Negotiating", "creator_accepted": "Counter-offered",
             "compensation_amount": 2000, "compensation_currency": "USD", "deliverables": ["2 Reels"]},
        ],
    }


def test_repeat_deals_in_one_thread_become_separate_rows():
    from tracker.site import classify, deal_rows

    rows = deal_rows(_hoka_thread())
    assert [r["title"] for r in rows] == ["Summer Reel", "Fall Stories", "Holiday bundle"]
    assert [classify(r, "2026-12-02") for r in rows] == ["past", "accepted", "discussion"]
    assert all(r["brand_name"] == "Hoka" and r["industry"] == "Running footwear" for r in rows)
    assert deal_rows({"thread_id": "X", "status": "Agreed"})[0]["status"] == "Agreed"  # old records still work


def test_repeat_deals_grouped_by_brand_on_page(tmp_path):
    from tracker.site import build_site

    other_thread = {"thread_id": "H2", "brand_name": "HOKA Inc.", "official_domain": "hoka.com", "status": "Agreed",
                    "creator_accepted": "Accepted", "i_replied": True, "compensation_amount": 800,
                    "last_message_date": "2026-10-01", "end_date": "2027-02-01"}
    solo = {"thread_id": "S1", "brand_name": "Maurten", "status": "Agreed", "creator_accepted": "Accepted",
            "i_replied": True, "compensation_amount": 400, "last_message_date": "2026-11-30", "end_date": "2027-03-01"}
    c = build_site([_hoka_thread(), other_thread, solo], None, tmp_path, today="2026-12-02")
    p1 = (tmp_path / "index.html").read_text()
    acc = p1[p1.index('id="deals"'):p1.index('id="finished"')]
    done = p1[p1.index('id="finished"'):p1.index('id="discussion"')]
    # Hoka's two active deals (from 2 threads) sit together under one header; the finished one is apart
    assert acc.count('class="grp multi collapsed"') == 1 and ">2 deals<" in acc
    hoka = acc[acc.index('class="grp multi collapsed"'):]
    hoka = hoka[:hoka.index("</tbody>")]
    assert ("Summer Reel" in hoka) != ("Fall Stories" in hoka) and "Holiday bundle" not in acc + done
    assert ("Summer Reel" in done) != ("Fall Stories" in done) and "HOKA" in done.upper()
    assert "Maurten" not in hoka and "Maurten" in acc
    # the counter-offered Hoka deal is in discussion, not accepted
    assert "Holiday bundle" in p1[p1.index('id="discussion"'):]
    assert c["accepted"] == 3 and c["past"] == 1 and c["discussion"] == 1


def test_store_keeps_deals_and_logs_new_deal():
    store = Store(state={})
    base = {"is_partnership": True, "brand_name": "Hoka", "status": "Agreed", "creator_accepted": "Accepted",
            "deliverables": [], "red_flags": []}
    store.upsert("H1", {**base, "deals": [{"title": "A"}]}, {"score": 90}, {})
    changes = store.upsert("H1", {**base, "deals": [{"title": "A"}, {"title": "B"}]}, {"score": 90}, {})
    assert {"field": "deal_count", "from": 1, "to": 2} in changes
    store.upsert("H1", {**base, "deals": []}, {"score": 90}, {})  # empty list never wipes known deals
    assert len(store.partnerships["H1"]["deals"]) == 2


def test_config_moves_brands_to_unanswered_tab(tmp_path):
    from tracker.site import build_site

    def rec(tid, name, **kw):
        return {"thread_id": tid, "brand_name": name, "i_replied": True, "status": "Awaiting my reply",
                "creator_accepted": "Not yet", "last_message_date": "2026-11-01", **kw}

    recs = [rec("1", "Oh Polly"), rec("2", "Olivia Rodrigo (TikTok music campaign)"), rec("3", "Dittofy Labs"),
            rec("4", "Ditto"), rec("5", "Starface"),
            rec("6", "Princess Polly", status="Agreed", creator_accepted="Accepted", end_date="2027-01-01")]
    move = ["Oh Polly", "olivia rodrigo", "Ditto", "Princess Polly"]
    c = build_site(recs, None, tmp_path, today="2026-12-02", move_to_unanswered=move)
    p1, p2 = (tmp_path / "index.html").read_text(), (tmp_path / "unanswered.html").read_text()
    for name in ("Oh Polly", "Olivia Rodrigo", ">Ditto<"):
        assert name in p2 and name not in p1
    assert "Starface" in p1
    assert "Princess Polly" in p1 and "Princess Polly" not in p2  # accepted deals stay on the Deals page
    assert "Dittofy Labs" in p1  # whole-word match only
    assert c["discussion"] == 2 and c["unanswered"] == 3  # Starface + Dittofy stay; 3 moved
    assert CFG["move_to_unanswered"][0] == "Edikted"


def test_last_message_from_me_is_never_needs_reply(tmp_path):
    from tracker.main import fix_waiting_status
    from tracker.site import build_site, classify

    d = {"status": "Awaiting my reply", "deals": [{"status": "Completed"}, {"status": "Awaiting my reply"}]}
    fix_waiting_status(d, last_from_me=True)
    assert d["status"] == "Waiting on brand" and d["deals"][1]["status"] == "Waiting on brand"
    assert d["deals"][0]["status"] == "Completed"
    d = {"status": "Awaiting my reply"}
    fix_waiting_status(d, last_from_me=False)
    assert d["status"] == "Awaiting my reply"

    # records already saved with the wrong status are shown correctly too
    starface = {"thread_id": "SF", "brand_name": "Starface", "status": "Awaiting my reply", "i_replied": True,
                "last_from_me": True, "last_message_date": "2026-12-02"}
    assert classify(starface, "2026-12-03") == "discussion"
    build_site([starface], None, tmp_path, today="2026-12-03")
    p1 = (tmp_path / "index.html").read_text()
    assert "Waiting on brand" in p1 and "Needs reply" not in p1


# ---------------------------------------------------------------- deadlines
def _knock(**kw):
    return {
        "thread_id": "K1", "brand_name": "KNOCK", "status": "In progress", "creator_accepted": "Accepted",
        "i_replied": True, "last_message_date": "2026-11-27",
        "deliverables": ["1 dedicated Instagram Reel", "3 Stories"],
        "deliverable_items": [
            {"item": "1 dedicated Instagram Reel", "draft_due": "2026-12-05", "post_due": "2026-12-12",
             "keep_live": "30 days"},
            {"item": "3 Stories", "post_due": "2026-12-12", "notes": "link sticker"},
        ],
        **kw,
    }


def test_deadlines_and_next_due():
    from tracker.site import deadlines, next_deadline

    r = _knock()
    assert deadlines(r)[0] == ("2026-12-05", "Draft", "1 dedicated Instagram Reel")
    assert len(deadlines(r)) == 3
    assert next_deadline(r, "2026-12-02") == ("2026-12-05", "Draft", "1 dedicated Instagram Reel")
    assert next_deadline(r, "2026-12-10")[:2] == ("2026-12-12", "Post")  # the passed draft counts as done
    assert next_deadline(r, "2026-12-12")[1] == "Post"  # still due on the day itself
    assert next_deadline(r, "2026-12-13") is None  # everything passed
    assert next_deadline(_knock(status="Completed"), "2026-12-02") is None
    # deal-level dates used when the deliverables have none
    r2 = {"status": "Agreed", "deliverables": ["1 Reel"], "draft_due_date": "2026-12-08", "post_due_date": None}
    assert deadlines(r2) == [("2026-12-08", "Draft", "1 Reel")]
    assert deadlines({"status": "Agreed", "deliverable_items": [{"item": "x", "post_due": "soon"}]}) == []


def test_due_column_tooltip_and_coming_up(tmp_path):
    from tracker.site import build_site

    later = _knock(thread_id="K2", brand_name="Laka",
                   deliverable_items=[{"item": "1 Reel", "post_due": "2027-03-01"}])
    talks = {"thread_id": "D1", "brand_name": "Yope", "status": "Negotiating", "creator_accepted": "Not yet",
             "i_replied": True, "post_due_date": "2026-12-20", "deliverables": ["1 TikTok"],
             "last_message_date": "2026-11-29"}
    build_site([_knock(), later, talks], None, tmp_path, today="2026-12-02")
    p1 = (tmp_path / "index.html").read_text()
    deals = p1[p1.index('id="deals"'):p1.index('id="discussion"')]
    assert 'data-date="2026-12-05" data-kind="Draft"' in deals and ">Due</button>" in deals
    assert "draft Dec 5, 2026, post by Dec 12, 2026, keep live 30 days" in deals  # deliverable tooltip
    needs = p1[p1.index('id="needs"'):p1.index('class="sec')]
    assert needs.count('class="na-item"') == 4  # KNOCK draft + 2 posts, Laka post (browser trims to the window)
    assert "Yope" not in needs  # only accepted deals are commitments
    assert 'data-date="2026-12-20" data-kind="Post"' in p1[p1.index('id="discussion"'):]


def test_long_thread_is_read_in_full_parts_in_order():
    from tracker.emailparse import thread_chunks

    raws = []
    for i in range(40):
        who = ME if i % 2 else "Mina <mina@drlathea.com>"
        body = filler = " ".join(f"Update {i}.{j} on the shoot." for j in range(150))  # ~4k chars per email
        if i == 3:
            body = "Dr. Althea Sept campaign: 1 Reel for $1,000, posted Sept 30. " + filler
        if i == 20:
            body = "Dr. Althea Nov campaign: 1 Reel for $1,200, live Nov 10. " + filler
        if i == 38:
            body = "Dr. Althea long-term proposal: 3 pieces for $3,000. " + filler
        raws.append(raw_msg(f"m{i}", "DA", who, body, ts=1_700_000_000_000 + i * 1000))
    msgs = msgs_ = parse_thread({"messages": raws})
    chunks = thread_chunks(msgs, ME, max_tokens=15000)
    assert len(chunks) >= 3 and all(len(c) <= 41000 for c in chunks)
    joined = "".join(chunks)
    assert all(t in joined for t in ("Sept campaign", "Nov campaign", "long-term proposal"))  # nothing dropped
    assert chunks[0].startswith("[Part 1 of") and joined.index("Sept campaign") < joined.index("Nov campaign")
    assert len(thread_chunks(msgs_, ME)) == 1 and not thread_chunks(msgs_, ME)[0].startswith("[Part")  # one read is enough

    class Recorder(FakeExtractor):
        def __init__(self):
            super().__init__(); self.seen = []

        def extract(self, text, previous, today, note=None, **kw):
            self.seen.append((text[:12], previous is not None))
            out = super().extract("Nike " + text, previous, today)
            out["deals"] = (previous or {}).get("deals", []) + [{"title": f"part {len(self.seen)}", "deliverables": ["1 Reel"]}]
            return out

    ex = Recorder()
    store = Store(state={})
    run({**PLAIN, "max_llm_calls_per_run": 100, "max_tokens_per_read": 15000}, FakeGmail({"DA": raws}), ex, store, check_dns=False)
    assert len(ex.seen) == len(chunks)
    assert ex.seen[0][1] is False and all(p for _, p in ex.seen[1:])  # each part builds on the last
    assert [d["title"] for d in store.partnerships["DA"]["deals"]] == [f"part {i}" for i in range(1, len(chunks) + 1)]

    # a plain new reply on a tracked thread is one call, not a full re-read
    ex2 = Recorder()
    raws.append(raw_msg("m40", "DA", "Mina <mina@drlathea.com>", "Thanks!", ts=1_700_000_100_000))
    run({**PLAIN, "max_llm_calls_per_run": 100}, FakeGmail({"DA": raws}), ex2, store, check_dns=False)
    assert len(ex2.seen) == 1


def test_older_extraction_versions_are_rechecked_once():
    from tracker.main import EXTRACT_VERSION

    t1 = [raw_msg("m1", "T1", "jen@nike.com", "Nike sponsored Reel, $500"), raw_msg("m2", "T1", ME, "Sure", ts=1_700_000_100_000)]
    # already has every field, but was read by an older version: re-read once
    store = Store(state={"partnerships": {"T1": {"thread_id": "T1", "i_replied": True, "last_message_id": "m2",
                                                  "creator_accepted": "Not yet", "deals": [], "draft_due_date": None,
                                                  "extract_version": EXTRACT_VERSION - 1}}})
    ex = FakeExtractor()
    run(CFG, FakeGmail({"T1": t1}), ex, store, check_dns=False)
    assert ex.calls == 1 and store.partnerships["T1"]["extract_version"] == EXTRACT_VERSION
    run(CFG, FakeGmail({"T1": t1}), ex, store, check_dns=False)
    assert ex.calls == 1  # not again


def test_a_partnership_always_has_a_deal():
    from tracker.main import ensure_deals

    d = {"is_partnership": True, "deals": None, "status": "Negotiating", "compensation_amount": 3000,
         "creator_accepted": "Counter-offered", "partnership_type": "Paid sponsorship"}
    ensure_deals(d)
    assert d["deals"] == [{"status": "Negotiating", "compensation_amount": 3000, "creator_accepted": "Counter-offered",
                           "partnership_type": "Paid sponsorship", "title": "Paid sponsorship"}]


def test_needs_action_at_top_grouped_by_brand(tmp_path):
    from tracker.site import build_site

    build_site([_knock()], None, tmp_path, today="2026-12-02")
    p1 = (tmp_path / "index.html").read_text()
    body = p1[p1.index("<main"):]
    assert body.index('class="stats"') < body.index('id="needs"') < body.index('class="cal"') < body.index('id="deals"')
    needs = p1[p1.index('id="needs"'):p1.index('class="sec')]
    assert needs.count('class="na-brand"') == 1 and ">KNOCK<" in needs  # one brand header
    # each line says Draft or Post and names the actual deliverable
    assert '<span class="kind draft">Draft</span></td><td class="c-what" title="1 dedicated Instagram Reel">' in needs
    assert '<span class="kind post">Post</span></td><td class="c-what" title="3 Stories">' in needs
    # filter button, and deal rows carry their last upcoming date, so the row still counts once the draft date passes
    assert 'data-due="only"' in p1 and 'data-next="2026-12-12"' in p1


# ---------------------------------------------------------------- due bubbles + pop-up
def test_next_due_shows_draft_and_post(tmp_path):
    from tracker.site import build_site, next_by_kind

    mizumi = {"thread_id": "MZ", "brand_name": "MizuMi", "status": "Waiting on brand", "i_replied": True,
              "last_from_me": True, "last_message_date": "2026-12-02",
              "deliverable_items": [{"item": "1 video cross-posted to TikTok and Instagram",
                                     "draft_due": "2026-12-15", "post_due": "2026-12-20"}]}
    assert [k for _, k, _ in next_by_kind(mizumi, "2026-12-02")] == ["Draft", "Post"]
    build_site([mizumi], None, tmp_path, today="2026-12-02")
    p1 = (tmp_path / "index.html").read_text()
    cell = p1[p1.index('<td class="c-due"'):]
    cell = cell[:cell.index("</td>")]
    assert 'data-date="2026-12-15" data-kind="Draft"' in cell and 'data-date="2026-12-20" data-kind="Post"' in cell
    assert cell.count('<button type="button" class="due" data-deal="MZ-0"') == 2


def test_needs_action_includes_dates_beyond_two_weeks(tmp_path):
    from tracker.site import build_site

    knock = {"thread_id": "KN", "brand_name": "KNOCK", "status": "Agreed", "creator_accepted": "Accepted",
             "i_replied": True, "last_message_date": "2026-11-27",
             "deliverable_items": [{"item": "1 Dedicated Instagram Reel", "post_due": "2026-12-17"}]}
    build_site([knock], None, tmp_path, today="2026-12-02")
    p1 = (tmp_path / "index.html").read_text()
    needs = p1[p1.index('id="needs"'):p1.index('class="sec')]
    assert 'data-date="2026-12-17"' in needs and "1 Dedicated Instagram Reel" in needs
    assert 'data-next="2026-12-17"' in p1
    assert "return days(day) >= 0" in p1 and "<= WINDOW" not in p1  # browser: no upper limit, so the filter keeps it


def test_popup_details_are_complete_and_safe(tmp_path):
    import json as _json
    import re as _re
    from tracker.site import build_site

    r = {"thread_id": "X1", "brand_name": "</script><img src=x onerror=alert(1)>", "status": "Agreed",
         "creator_accepted": "Accepted", "i_replied": True, "last_message_date": "2026-11-01",
         "title": "Holiday Reel", "compensation_text": "$800 flat & 30 days usage",
         "acceptance_evidence": "Sounds good, $800 works", "accepted_date": "2026-11-01",
         "deadlines_text": "Draft by Dec 10", "next_step": "Send draft",
         "deliverable_items": [{"item": "1 Reel <60s>", "platform": "Instagram", "draft_due": "2026-12-10",
                                "post_due": "2026-12-14", "keep_live": "30 days", "notes": "tag @brand"}]}
    build_site([r], None, tmp_path, today="2026-12-02")
    p1 = (tmp_path / "index.html").read_text()
    raw = _re.search(r'<script type="application/json" id="deal-json">(.*?)</script>', p1, _re.S).group(1)
    assert "<" not in raw and ">" not in raw  # nothing in the data can break out of the script block
    d = _json.loads(raw)["X1-0"]
    assert d["brand"] == r["brand_name"] and d["deal"] == "Holiday Reel" and d["pay"] == "$800 flat & 30 days usage"
    it = d["items"][0]
    assert it == {"item": "1 Reel <60s>", "platform": "Instagram", "draft_due": "Dec 10, 2026",
                  "post_due": "Dec 14, 2026", "keep_live": "30 days", "notes": "tag @brand",
                  "draft_done": False, "post_done": False}
    assert d["accepted"] == "Nov 1, 2026: Sounds good, $800 works" and d["next"] == "Send draft"
    assert '<dialog id="pop"' in p1 and "textContent" in p1 and "innerHTML = d." not in p1
    # deals with no dates get a Details button
    build_site([{**r, "deliverable_items": [], "deadlines_text": None, "thread_id": "X2", "last_message_date": "2026-11-20"}],
               None, tmp_path, today="2026-12-02")
    assert 'class="due details" data-deal="X2-0"' in (tmp_path / "index.html").read_text()


def test_counteroffer_goes_quiet_after_three_weeks(tmp_path):
    from tracker.site import build_site, classify

    def counter(last, **kw):
        return {"thread_id": kw.pop("tid", "C"), "brand_name": kw.pop("name", "Yope"), "status": "Waiting on brand",
                "creator_accepted": "Counter-offered", "i_replied": True, "last_from_me": True,
                "last_message_date": last, **kw}

    today = "2026-12-02"
    assert classify(counter("2026-11-11"), today) == "quiet"       # exactly 21 days
    assert classify(counter("2026-11-12"), today) == "discussion"  # 20 days: still waiting
    # brand replied since: not a quiet counteroffer; waiting on you for 3+ weeks, so Awaiting reply
    assert classify(counter("2026-09-14", last_from_me=False), today) == "unanswered"
    assert classify(counter("2026-11-25", last_from_me=False), today) == "discussion"
    assert classify({**counter("2026-09-14"), "creator_accepted": "Not yet"}, today) == "quiet"  # plain reply, no answer
    assert classify({**counter("2026-11-11"), "creator_accepted": "Accepted", "status": "Agreed"}, today) == "accepted"
    assert classify(counter("2026-11-25"), today, quiet_after_days=7) == "quiet"  # setting is respected
    # in a thread with several deals, only the latest deal can go quiet
    assert classify({**counter("2026-09-01"), "_deal_i": 0, "_deal_n": 2}, today) == "discussion"

    c = build_site([counter("2026-09-14", tid="Y", name="Yope"), counter("2026-12-02", tid="M", name="MizuMi")],
                   None, tmp_path, today=today)
    p1, p2 = (tmp_path / "index.html").read_text(), (tmp_path / "unanswered.html").read_text()
    assert "Yope" not in p1 and 'data-section="quiet"' in p2 and ">Yope<" in p2
    assert "MizuMi" in p1
    assert "has not replied to your counteroffer since Sep 14, 2026" in p2
    assert c["quiet"] == 1 and c["discussion"] == 1
    assert CFG["counteroffer_quiet_after_days"] == 21


def test_brand_email_last_is_never_waiting_on_brand(tmp_path):
    from tracker.main import fix_waiting_status
    from tracker.site import build_site, norm_status

    d = {"status": "Waiting on brand", "deals": [{"status": "Completed"}, {"status": "Waiting on brand"}]}
    fix_waiting_status(d, last_from_me=False)
    assert d["status"] == "Awaiting my reply" and d["deals"][1]["status"] == "Awaiting my reply"
    assert d["deals"][0]["status"] == "Completed"
    d = {"status": "Agreed"}
    fix_waiting_status(d, last_from_me=False)
    assert d["status"] == "Agreed"  # accepted deals are left alone

    # records already saved with the wrong label are shown correctly
    en_route = {"thread_id": "ER", "brand_name": "en route Jewelry", "status": "Waiting on brand",
                "creator_accepted": "Counter-offered", "i_replied": True, "last_from_me": False,
                "last_message_date": "2026-11-25"}
    assert norm_status(en_route) == "Awaiting my reply"
    assert norm_status({**en_route, "last_from_me": None}) == "Waiting on brand"  # unknown sender: leave it
    build_site([en_route], None, tmp_path, today="2026-12-02")
    p1 = (tmp_path / "index.html").read_text()
    row = p1[p1.index(">en route Jewelry<"):]
    row = row[:row.index("</tr>")]
    assert "Needs reply" in row and "Waiting on brand" not in row


def test_needs_reply_moves_to_unanswered_after_14_days(tmp_path):
    from tracker.site import build_site, classify

    base = {"brand_name": "en route Jewelry", "status": "Awaiting my reply", "creator_accepted": "Counter-offered",
            "i_replied": True, "last_from_me": False}
    today = "2026-12-02"
    assert classify({**base, "last_message_date": "2026-10-15"}, today) == "unanswered"   # 48 days
    assert classify({**base, "last_message_date": "2026-11-20"}, today) == "discussion"   # 12 days: still recent
    assert classify({**base, "last_message_date": "2026-11-20"}, today, reply_after_days=7) == "unanswered"
    assert classify({**base, "last_message_date": "2026-11-05", "status": "Agreed",
                     "creator_accepted": "Accepted"}, today) == "accepted"  # accepted deals have a rule of their own
    assert classify({**base, "last_message_date": "2026-10-15", "last_from_me": None}, today) == "discussion"
    c = build_site([{**base, "thread_id": "ER", "last_message_date": "2026-10-15"}], None, tmp_path, today=today)
    p2 = (tmp_path / "unanswered.html").read_text()
    assert c["unanswered"] == 1 and 'data-section="unanswered"' in p2 and "en route Jewelry" in p2
    assert CFG["needs_reply_unanswered_after_days"] == 14
    assert classify({**base, "last_message_date": "2026-11-19"}, today) == "discussion"   # 13 days
    assert classify({**base, "last_message_date": "2026-11-18"}, today) == "unanswered"   # exactly 14
    # every deal being discussed in the thread goes, not only the latest one
    first = {**base, "status": "Negotiating", "last_message_date": "2026-11-18", "_deal_i": 0, "_deal_n": 2}
    assert classify(first, today) == "unanswered"
    assert classify({**first, "last_from_me": True}, today) == "discussion"  # you wrote last


def test_week_calendar_under_needs_action(tmp_path):
    import json as _json
    import re as _re
    from tracker.site import build_site

    knock = _knock(brand_name="KNOCK <b>")
    done = _knock(thread_id="K9", brand_name="Old", status="Completed")
    build_site([knock, done], None, tmp_path, today="2026-12-02")
    p1 = (tmp_path / "index.html").read_text()
    body = p1[p1.index("<main"):]
    assert body.index('class="hero"') < body.index('id="needs"') < body.index('class="cal"') < body.index('id="deals"')
    assert 'cal-nav cal-prev' in p1 and 'cal-nav cal-next' in p1 and 'class="cal-today"' in p1
    raw = _re.search(r'<script type="application/json" id="cal-json">(.*?)</script>', p1, _re.S).group(1)
    assert "<" not in raw
    ev = _json.loads(raw)
    assert [(e["date"], e["kind"]) for e in ev] == [("2026-12-05", "Draft"), ("2026-12-12", "Post"), ("2026-12-12", "Post")]
    assert {e["brand"] for e in ev} == {"KNOCK <b>"} and ev[0]["deal"] == "K1-0"  # completed deals left out
    assert "1 dedicated Instagram Reel" in ev[0]["what"]


# ---------------------------------------------------------------- brand notes, no industry
def test_brand_note_matching():
    from tracker.main import brand_note

    notes = {"Dr. Althea": "three deals", "Oh Polly": "x"}
    assert brand_note(notes, "Dr. Althea")[0] == "three deals"
    assert brand_note(notes, None, "Mina from DR.ALTHEA US", "")[0] == "three deals"
    assert brand_note(notes, "Dr Althea Official") is not None
    assert brand_note(notes, "Althea Labs") is None and brand_note(notes, "Dr. Altheas") is None
    assert brand_note({}, "Dr. Althea") is None
    assert brand_note(notes, "Dr. Althea")[1] != brand_note({"Dr. Althea": "changed"}, "Dr. Althea")[1]


def test_brand_note_reaches_extractor_and_rereads_once():
    t = [raw_msg("m1", "DA", "Mina <mina@dralthea.com>", "Nike Dr. Althea sponsorship Reel $1,000", subject="Dr. Althea x you"),
         raw_msg("m2", "DA", ME, "Done", ts=1_700_000_100_000)]

    class NoteSpy(FakeExtractor):
        def __init__(self):
            super().__init__(); self.notes = []

        def extract(self, text, previous, today, note=None, **kw):
            self.notes.append(note)
            out = super().extract(text, previous, today)
            out["brand_name"] = "Dr. Althea"
            return out

    cfg = {**CFG, "brand_notes": {"Dr. Althea": "two completed deals and one in progress"}}
    ex, store = NoteSpy(), Store(state={})
    run(cfg, FakeGmail({"DA": t}), ex, store, check_dns=False)
    assert ex.notes == ["two completed deals and one in progress"]
    run(cfg, FakeGmail({"DA": t}), ex, store, check_dns=False)
    assert len(ex.notes) == 1  # unchanged note, no new email: nothing re-read
    cfg["brand_notes"]["Dr. Althea"] = "three deals: Sept, Nov, and one in progress"
    run(cfg, FakeGmail({"DA": t}), ex, store, check_dns=False)
    assert ex.notes[-1].startswith("three deals") and len(ex.notes) == 2  # changed note: re-read once
    cfg["brand_notes"] = {}
    run(cfg, FakeGmail({"DA": t}), ex, store, check_dns=False)
    assert ex.notes[-1] is None and len(ex.notes) == 3  # note removed: re-read once, fresh, with no note
    run(cfg, FakeGmail({"DA": t}), ex, store, check_dns=False)
    assert len(ex.notes) == 3


def test_industry_is_not_tracked_or_shown(tmp_path):
    from tracker.extractor import TOOL
    from tracker.site import build_site

    assert "industry" not in TOOL["input_schema"]["properties"]
    store = Store(state={"partnerships": {"A": {"thread_id": "A", "brand_name": "AXIS-Y", "industry": "Beauty",
                                                "status": "Agreed", "creator_accepted": "Accepted",
                                                "i_replied": True, "last_message_date": "2026-11-01"}}})
    assert "industry" not in store.partnerships["A"]
    assert "Industry" not in store.table_rows()[0]
    build_site(list(store.partnerships.values()), None, tmp_path, today="2026-12-02")
    assert "Industry" not in (tmp_path / "index.html").read_text() and "c-ind" not in (tmp_path / "index.html").read_text()


def test_long_thread_duplicates_are_consolidated_and_placeholders_dropped():
    from tracker.main import drop_empty_deals

    raws = [raw_msg(f"m{i}", "DA", ME if i % 2 else "mina@dralthea.com",
                    f"Nike sponsorship part {i} " + " ".join(f"Update {i}.{j} on the shoot." for j in range(300)),
                    ts=1_700_000_000_000 + i) for i in range(30)]

    class Renamer(FakeExtractor):
        """Each part names the same deals differently, like the real model did."""
        def __init__(self):
            super().__init__(); self.n = 0; self.consolidated = None

        def extract(self, text, previous, today, note=None, **kw):
            self.n += 1
            out = super().extract("Nike " + text, previous, today)
            out["deals"] = ((previous or {}).get("deals") or []) + [  # what was known, plus this part's
                {"title": f"Sept Reel (v{self.n})", "status": "Completed", "creator_accepted": "Accepted", "compensation_amount": 1000},
                {"title": f"Nov Reel (v{self.n})", "status": "Completed", "creator_accepted": "Accepted", "compensation_amount": 1000},
                {"title": f"New deal (v{self.n})", "status": "In progress", "creator_accepted": "Accepted", "deliverables": ["1 video"]},
            ]
            return out

        def consolidate(self, record, today, note=None):
            self.consolidated = len(record["deals"])
            return [{"title": "Sept Reel", "status": "Completed", "creator_accepted": "Accepted", "compensation_amount": 1000},
                    {"title": "Nov Reel", "status": "Completed", "creator_accepted": "Accepted", "compensation_amount": 1000},
                    {"title": "New deal", "status": "In progress", "creator_accepted": "Accepted", "deliverables": ["1 video"]}]

    ex, store = Renamer(), Store(state={})
    run({**PLAIN, "max_llm_calls_per_run": 100}, FakeGmail({"DA": raws}), ex, store, check_dns=False)
    assert ex.consolidated and ex.consolidated > 3  # duplicates piled up across parts before the merge
    assert [d["title"] for d in store.partnerships["DA"]["deals"]] == ["Sept Reel", "Nov Reel", "New deal"]

    d = {"is_partnership": True, "deals": [{"title": "Deal 2 (completed)"}, {"title": "Real", "compensation_amount": 500}]}
    drop_empty_deals(d)
    assert [x["title"] for x in d["deals"]] == ["Real"]
    d = {"deals": [{"title": "Gift box", "product": "Barrier Cream, 50 ml"}, {"title": "Real", "compensation_amount": 500}]}
    drop_empty_deals(d)
    assert len(d["deals"]) == 2  # a product or a condition is something too


def test_brand_groups_start_collapsed_with_summary(tmp_path):
    from tracker.site import build_site

    r = {"thread_id": "DA", "brand_name": "Dr. Althea", "i_replied": True, "last_message_date": "2026-12-02",
         "deals": [
             {"title": "Sept Reel", "status": "Agreed", "creator_accepted": "Accepted", "compensation_amount": 1000},
             {"title": "Nov Reel", "status": "Agreed", "creator_accepted": "Accepted", "compensation_amount": 1000},
             {"title": "Third deal", "status": "In progress", "creator_accepted": "Accepted", "end_date": "2027-01-31"},
         ]}
    build_site([r], None, tmp_path, today="2026-12-03")
    p1 = (tmp_path / "index.html").read_text()
    grp = p1[p1.index('<tbody class="grp multi collapsed">'):]
    grp = grp[:grp.index("</tbody>")]
    head = grp[:grp.index("</tr>")]
    assert 'aria-expanded="false"' in head and ">3 deals<" in head and ">$2,000<" in head
    assert "2 agreed" in head and "1 in progress" in head and ">Mixed<" in head  # same columns as a normal row
    assert grp.count('class=child') == 3
    assert "tbody.multi.collapsed:not(.filter-open) tr.child { display: none; }" in open("docs/style.css").read()


def test_deals_do_not_borrow_terms_from_the_thread():
    from tracker.site import deal_rows

    rec = {"thread_id": "DA", "brand_name": "Dr. Althea", "compensation_amount": 1000, "accepted_date": "2026-09-17",
           "status": "In progress", "location": "Seoul",
           "deals": [{"title": "Sept Reel", "compensation_amount": 1000, "status": "Completed"},
                     {"title": "Third deal", "status": "In progress"}]}
    rows = deal_rows(rec)
    assert rows[1].get("compensation_amount") is None and rows[1].get("accepted_date") is None
    assert rows[1]["location"] == "Seoul" and rows[1]["brand_name"] == "Dr. Althea"  # brand details still shared


def test_fixed_deals_for_dr_althea(tmp_path):
    import yaml as _yaml
    from tracker.site import build_site

    deal = {"deliverables": ["UGC video", "Instagram Reel"], "pay": 1000}
    fixed = {"Dr. Althea": [{**deal, "title": "Deal 1", "status": "Completed"},
                            {**deal, "title": "Deal 2", "status": "Completed"},
                            {**deal, "title": "Deal 3 (pending)", "status": "Pending"}]}
    messy = {"thread_id": "LONG", "brand_name": "Dr. Althea", "message_count": 67, "i_replied": True,
             "last_from_me": True, "last_message_date": "2026-12-02",
             "deals": [{"title": f"dup {i}", "status": "Completed", "creator_accepted": "Accepted",
                        "compensation_amount": 1000} for i in range(6)]}
    outreach = {"thread_id": "OUT", "brand_name": "Dr. Althea", "message_count": 1, "i_replied": False,
                "last_message_date": "2026-06-19", "status": "New inquiry"}
    c = build_site([messy, outreach], None, tmp_path, today="2026-12-03", fixed_deals=fixed)
    p1, p2 = (tmp_path / "index.html").read_text(), (tmp_path / "unanswered.html").read_text()
    acc = p1[p1.index('id="deals"'):p1.index('id="discussion"')]
    disc = p1[p1.index('id="discussion"'):]
    # Accepted: one collapsed Dr. Althea row, Deal 1 and Deal 2 at $1,000 each, $2,000 total
    assert acc.count('class="grp multi collapsed"') == 1 and ">2 deals<" in acc and ">$2,000<" in acc
    assert ">Deal 1<" in acc and ">Deal 2<" in acc and "dup" not in p1
    assert acc.count(">$1,000<") == 2 and ">UGC video + Instagram Reel<" in acc
    # In discussion: Deal 3 as a plain Dr. Althea row, no extra tag, $1,000
    at = disc.index(">Dr. Althea</a>")
    row = disc[disc.rindex("<tr", 0, at):]
    row = row[:row.index("</tr>")]
    assert "deal-tag" not in row and ">$1,000<" in row and ">Pending<" in row
    assert acc.index(">Deal 1<") < acc.index(">Deal 2<")  # in order
    assert "Dr. Althea" not in p2  # outreach thread dropped
    assert c["accepted"] + c["past"] == 2 and c["discussion"] == 1


def test_needs_action_bubbles_open_their_own_deal(tmp_path):
    import re as _re
    from tracker.site import build_site

    knock = _knock(thread_id="KN", brand_name="KNOCK",
                   deliverable_items=[{"item": "1 Dedicated Instagram Reel", "post_due": "2026-12-17"}])
    mizumi = _knock(thread_id="MZ", brand_name="MizuMi",
                    deliverable_items=[{"item": "1 video", "draft_due": "2026-12-15", "post_due": "2026-12-20"}])
    build_site([knock, mizumi], None, tmp_path, today="2026-12-09")
    p1 = (tmp_path / "index.html").read_text()
    needs = p1[p1.index('id="needs"'):p1.index('class="cal"')]
    items = _re.findall(r'class="na-item" data-date="([^"]+)".*?data-deal="([^"]+)"', needs, _re.S)
    assert dict(items) == {"2026-12-15": "MZ-0", "2026-12-20": "MZ-0", "2026-12-17": "KN-0"}


def test_timephoria_plain_reply_goes_quiet(tmp_path):
    from tracker.site import build_site

    tp = {"thread_id": "TP", "brand_name": "TIMEPHORIA", "status": "Waiting on brand", "creator_accepted": "Not yet",
          "i_replied": True, "last_from_me": True, "last_message_date": "2026-09-10T09:49:24-05:00"}
    gca = {**tp, "thread_id": "GC", "brand_name": "GCA", "last_message_date": "2026-12-05"}
    c = build_site([tp, gca], None, tmp_path, today="2026-12-09")
    p2 = (tmp_path / "unanswered.html").read_text()
    assert c["quiet"] == 1 and c["discussion"] == 1 and ">TIMEPHORIA<" in p2
    assert "has not replied to your last email since Sep 10, 2026" in p2


def test_unfinished_accepted_deals_reread_once_for_deadline_rules():
    from tracker.main import DEADLINE_VERSION, EXTRACT_VERSION, PAYMENT_VERSION

    t1 = [raw_msg("m1", "KN", "jen@nike.com", "Nike sponsorship Reel $800"), raw_msg("m2", "KN", ME, "Draft this weekend", ts=1_700_000_100_000)]
    t2 = [raw_msg("x1", "DN", "a@nike.com", "Nike sponsorship old"), raw_msg("x2", "DN", ME, "Thanks", ts=1_700_000_100_000)]
    base = {"i_replied": True, "creator_accepted": "Accepted", "deals": [], "extract_version": EXTRACT_VERSION,
            "payment_version": PAYMENT_VERSION}
    store = Store(state={"partnerships": {
        "KN": {**base, "thread_id": "KN", "status": "In progress", "last_message_id": "m2"},
        "DN": {**base, "thread_id": "DN", "status": "Completed", "last_message_id": "x2"},
    }})
    ex = FakeExtractor()
    run(CFG, FakeGmail({"KN": t1, "DN": t2}), ex, store, check_dns=False)
    assert ex.calls == 1  # only the unfinished accepted deal
    assert store.partnerships["KN"]["deadline_version"] == DEADLINE_VERSION
    run(CFG, FakeGmail({"KN": t1, "DN": t2}), ex, store, check_dns=False)
    assert ex.calls == 1  # and only once


def test_extractor_rules_cover_promised_draft_windows():
    from tracker.extractor import SYSTEM

    assert "Dec 12-13" in SYSTEM and "LAST day" in SYSTEM and "committed to it" in SYSTEM


def test_promised_draft_date_from_notes():
    from datetime import date
    from tracker.dates import promised_draft, fill_promised_drafts
    ref = date(2026, 12, 10)
    assert promised_draft("Draft due date not stated; creator promised first draft by weekend of Dec 12-13.", ref) == "2026-12-13"
    assert promised_draft("Post Dec 20, draft Dec 15", ref) == "2026-12-15"
    assert promised_draft("First draft due 18 December", ref) == "2026-12-18"
    assert promised_draft("Draft due Jan 3", ref) == "2027-01-03"
    assert promised_draft("Draft sent Dec 5", ref) is None  # already happened
    assert promised_draft("Go live Dec 17. Draft not stated", ref) is None
    # KNOCK: post date set, draft only in the notes
    rec = {"brand_name": "KNOCK", "status": "In progress", "last_message_date": "2026-12-10T11:37:29+09:00",
           "deals": [{"status": "In progress", "post_due_date": "2026-12-17", "draft_due_date": None,
                      "deadlines_text": "Target go-live around December 17. Creator promised first draft by this weekend (Dec 12-13).",
                      "deliverable_items": [{"item": "1 Reel", "post_due": "2026-12-17", "draft_due": None,
                                             "notes": "Creator promised first draft by weekend of Dec 12-13."}]},
                     {"status": "Completed", "deadlines_text": "Draft by Dec 1", "draft_due_date": None}]}
    fill_promised_drafts(rec)
    assert rec["deals"][0]["draft_due_date"] == "2026-12-13"
    assert rec["deals"][0]["deliverable_items"][0]["draft_due"] == "2026-12-13"
    assert rec["deals"][1]["draft_due_date"] is None  # finished deals are left alone


def test_long_threads_get_a_careful_full_read_and_audit():
    raws = [raw_msg(f"c{i}", "LT", ME if i % 2 else "Mina <mina@knock.kr>",
                    "KNOCK collab: 1 Reel for $1,500. sponsorship" if i == 0 else f"update {i}", ts=1_700_000_000_000 + i * 1000)
            for i in range(8)]

    class Careful(FakeExtractor):
        def __init__(self):
            super().__init__(); self.log = []

        def extract(self, text, previous, today, note=None, **kw):
            self.log.append(("extract", kw.get("careful"), "Email #1 of 8" in text, "Email #8 of 8" in text))
            out = super().extract("Nike " + text, previous, today)
            out["deals"] = [{"title": "Both campaigns blended", "status": "In progress", "creator_accepted": "Accepted",
                             "deliverables": ["1 Reel", "2 TikToks"]}]
            return out

        def audit(self, text, record, today, note=None):
            self.log.append(("audit", "Both campaigns blended" in str(record), "Email #8 of 8" in text))
            out = dict(record)
            out["deals"] = [{"title": "Fall Reel", "status": "Completed", "creator_accepted": "Accepted",
                             "deliverables": ["1 Reel"], "source_emails": "#1 offer; #2 ME agreed"},
                            {"title": "Winter TikToks", "status": "In progress", "creator_accepted": "Accepted",
                             "deliverables": ["2 TikToks"], "source_emails": "#6 new offer; #7 ME agreed"}]
            return out

    ex, store = Careful(), Store(state={})
    run(CFG, FakeGmail({"LT": raws}), ex, store, check_dns=False)
    assert ex.log == [("extract", True, True, True), ("audit", True, True)]  # full read, then audit
    rec = store.partnerships["LT"]
    assert [d["title"] for d in rec["deals"]] == ["Fall Reel", "Winter TikToks"]  # blended deal split
    assert rec["deals"][1]["source_emails"].startswith("#6") and rec["careful_version"] >= 1
    run(CFG, FakeGmail({"LT": raws}), ex, store, check_dns=False)
    assert len(ex.log) == 2  # nothing new: no re-read
    rec["careful_version"] = 0  # a long thread read before careful review existed
    run(CFG, FakeGmail({"LT": raws}), ex, store, check_dns=False)
    assert len(ex.log) == 4  # re-read once with the careful review

    from tracker.site import deal_details, deal_rows
    rows = deal_rows(store.partnerships["LT"])
    assert deal_details(rows[0])["sources"] == "#1 offer; #2 you agreed" and rows[0].get("source_emails") != rows[1].get("source_emails")


def test_single_deal_without_status_falls_back_to_the_thread():
    from tracker.site import deal_rows
    rec = {"brand_name": "VeyesBeauty", "status": "Awaiting my reply", "creator_accepted": "Not yet",
           "compensation_text": "10% commission", "deals": [{"title": "Deal", "status": None, "creator_accepted": None}]}
    row = deal_rows(rec)[0]
    assert row["status"] == "Awaiting my reply" and row["creator_accepted"] == "Not yet"
    assert row["compensation_text"] == "10% commission"
    two = {**rec, "deals": [{"title": "A", "status": "Completed"}, {"title": "B", "status": None}]}
    assert deal_rows(two)[1]["status"] is None  # with several deals, no borrowing from another deal


def test_careful_rules_cover_proposals_and_packages():
    from tracker.extractor import SYSTEM, Extractor
    assert "even if it is not agreed yet" in SYSTEM and "EACH piece as its own deal" in SYSTEM

    class Client:
        def __init__(self): self.models = []
        class messages: pass
    c = Client()
    def create(**kw):
        c.models.append(kw["model"])
        class B: type = "tool_use"; input = {"is_partnership": True, "deals": [{"title": "x"}]}
        class R: content = [B()]
        return R()
    c.messages = type("M", (), {"create": staticmethod(create)})
    ex = Extractor("everyday", client=c, careful_model="strong")
    ex.extract("t", None, "2026-12-10"); ex.extract("t", None, "2026-12-10", careful=True); ex.audit("t", {}, "2026-12-10")
    assert c.models == ["everyday", "strong", "strong"]


def test_careful_model_refused_falls_back_to_everyday_model():
    from tracker.extractor import Extractor

    class Refused(Exception):
        status_code = 400
        message = "model does not support this option"

    models = []
    def create(**kw):
        models.append(kw["model"])
        if kw["model"] == "strong":
            assert kw["tool_choice"] == {"type": "auto"}  # careful model is never forced
            raise Refused()
        class B: type = "tool_use"; input = {"is_partnership": True, "deals": [{"title": "x"}]}
        class R: content = [B()]
        return R()
    client = type("C", (), {"messages": type("M", (), {"create": staticmethod(create)})})()
    ex = Extractor("everyday", client=client, careful_model="strong")
    assert ex.extract("t", None, "2026-12-10", careful=True)["deals"]
    ex.audit("t", {}, "2026-12-10")
    assert models == ["strong", "everyday", "everyday"]  # refused once, then not tried again this run


def test_careful_model_uses_auto_tool_choice_and_falls_back_without_tool_call():
    from tracker.extractor import Extractor
    seen = []
    def create(**kw):
        seen.append((kw["model"], kw["tool_choice"]["type"]))
        class B: type = "tool_use"; input = {"is_partnership": True, "deals": [{"title": "x"}]}
        class T: type = "text"; text = "hmm"
        class R: content = [T()] if (kw["model"] == "strong" and len(seen) == 3) else [B()]
        return R()
    client = type("C", (), {"messages": type("M", (), {"create": staticmethod(create)})})()
    ex = Extractor("everyday", client=client, careful_model="strong")
    ex.extract("t", None, "2026-12-10", careful=True)          # strong, auto: tool called
    ex.extract("t", None, "2026-12-10")                        # everyday, forced
    ex.audit("t", {}, "2026-12-10")                            # strong gives text only -> everyday
    assert seen == [("strong", "auto"), ("everyday", "tool"), ("strong", "auto"), ("everyday", "tool")]


def test_daily_budget_stops_calls_and_carries_over():
    class Costly(FakeExtractor):
        spent = 0.0
        def extract(self, text, previous, today, note=None, **kw):
            self.spent += 0.006
            return super().extract(text, previous, today)

    threads = {f"B{i}": [raw_msg(f"b{i}", f"B{i}", "Ana <ana@nike.com>", "Nike sponsorship offer", ts=1_700_000_000_000 + i)]
               for i in range(4)}
    ex, store = Costly(), Store(state={})
    stats = run({**CFG, "daily_budget_usd": 0.01}, FakeGmail(threads), ex, store, check_dns=False)
    assert stats["new"] == 2 and len(store.state["pending"]) == 2  # stopped once $0.01 was reached
    assert abs(store.state["spend"]["usd"] - 0.012) < 1e-9
    stats = run({**CFG, "daily_budget_usd": 0.01}, FakeGmail(threads), ex, store, check_dns=False)
    assert stats["llm_calls"] == 0  # same day, budget already used: nothing more today
    store.state["spend"]["day"] = "2000-01-01"  # a new day
    run({**CFG, "daily_budget_usd": 0.01}, FakeGmail(threads), ex, store, check_dns=False)
    assert len(store.partnerships) == 4 and not store.state["pending"]


def test_call_cost_uses_prices_and_haiku_long_prompt_tier():
    from tracker.extractor import call_cost
    U = lambda i, o: type("U", (), {"input_tokens": i, "output_tokens": o})()
    assert abs(call_cost("claude-haiku-5-5", U(50_000, 2_000)) - 0.006) < 1e-9
    assert abs(call_cost("claude-haiku-5-5", U(150_000, 2_000)) - 0.08) < 1e-9  # 5x over 100K tokens
    assert abs(call_cost("claude-sonnet-5-5", U(1_000_000, 0)) - 2.0) < 1e-9
    assert call_cost("mystery-model", U(1_000_000, 0)) == 4.0  # unknown: counted at the high rate


def test_in_depth_read_is_one_read_with_notes_and_one_check():
    raws = [raw_msg("t0", "TL", "Mina <mina@knock.kr>", "KNOCK sponsorship: 1 Reel for $1,500", ts=1_700_000_000_000),
            raw_msg("t1", "TL", ME, "Sounds good, agreed", ts=1_700_000_001_000)]

    class Deep(FakeExtractor):
        def __init__(self):
            super().__init__(); self.log = []

        def timeline(self, text, today):
            raise AssertionError("the notes are part of the first read; no separate timeline is paid for")

        def extract(self, text, previous, today, note=None, **kw):
            self.log.append(("extract", kw.get("careful"), "Email #2 of 2" in text))
            return super().extract("Nike " + text, previous, today)

        def audit(self, text, record, today, note=None):
            self.log.append(("audit", "Email #1 of 2" in text and "Email #2 of 2" in text))
            return record

    ex = Deep()
    run(CFG, FakeGmail({"TL": raws}), ex, Store(state={}), check_dns=False)
    assert ex.log == [("extract", True, True), ("audit", True)]  # 2-email thread read in depth


def test_done_drafts_and_posts_are_not_shown_as_due():
    from tracker.site import deadlines, step_done
    item = {"item": "1 Reel", "draft_due": "2026-12-13", "post_due": "2026-12-17"}
    assert [k for _, k, _ in deadlines({"deliverable_items": [item]})] == ["Draft", "Post"]
    assert [k for _, k, _ in deadlines({"deliverable_items": [{**item, "draft_done": True}]})] == ["Post"]
    assert deadlines({"deliverable_items": [{**item, "draft_done": True, "post_done": True}],
                      "draft_due_date": "2026-12-13"}) == []  # all done: no fallback to deal-level dates
    # notes alone can say it, when the flags were not filled
    assert step_done({"notes": "Draft sent Dec 13; brand reviewing"}, "Draft")
    assert step_done({"notes": "Creator delivered the first draft on Dec 13."}, "Draft")
    assert not step_done({"notes": "Creator offered the first draft by this weekend (Dec 12-13)"}, "Draft")
    assert step_done({"notes": "Posted Dec 17, link shared"}, "Post")
    assert not step_done({"notes": "Must be posted by Dec 17"}, "Post")
    assert not step_done({"notes": "To be posted around December 17"}, "Post")
    assert not step_done({"notes": "posted within 14 days of approval"}, "Post")
    assert step_done({"notes": "Draft sent", "draft_done": False}, "Draft") is False  # the flag wins


def test_live_deals_are_read_before_the_backlog():
    order = []

    class Spy(FakeExtractor):
        def extract(self, text, previous, today, note=None, **kw):
            order.append(text.split("Subject: ")[1].split("\n")[0] if "Subject: " in text else text[:20])
            return super().extract("Nike " + text, previous, today)

    store = Store(state={})
    store.partnerships["LIVE"] = {"thread_id": "LIVE", "brand_name": "KNOCK", "status": "In progress",
                                  "message_count": 1, "last_message_id": "old", "careful_version": 99,
                                  "extract_version": 99, "deadline_version": 99}
    store.state["pending"] = ["OLD1", "OLD2"]
    threads = {"OLD1": [raw_msg("o1", "OLD1", "Ana <ana@nike.com>", "Nike sponsorship backlog one", ts=1_700_000_000_000)],
               "OLD2": [raw_msg("o2", "OLD2", "Ana <ana@nike.com>", "Nike sponsorship backlog two", ts=1_700_000_000_001)],
               "LIVE": [raw_msg("l1", "LIVE", "Mina <mina@knock.kr>", "KNOCK sponsorship: draft received, thanks", ts=1_700_000_000_002)]}
    run({**CFG, "max_llm_calls_per_run": 1}, FakeGmail(threads), Spy(), store, check_dns=False)
    assert store.partnerships["LIVE"]["last_message_id"] != "old"  # the live deal used the one call
    assert set(store.state["pending"]) == {"OLD1", "OLD2"}


def test_vault_data_roundtrip_and_wrong_password(tmp_path, monkeypatch):
    from cryptography.exceptions import InvalidTag
    from tracker import vault
    monkeypatch.setattr(vault, "ITERATIONS", 1000)  # keep the test fast
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "state.json").write_text('{"partnerships": {"x": {"brand_name": "Gymshark"}}}')
    (tmp_path / "PARTNERSHIPS.md").write_text("| Gymshark | $500 |")
    assert sorted(vault.lock_data("correct horse", tmp_path)) == ["vault/PARTNERSHIPS.md.enc", "vault/state.json.enc"]
    for f in (tmp_path / "vault").iterdir():
        assert b"Gymshark" not in f.read_bytes()
    (tmp_path / "data" / "state.json").unlink(); (tmp_path / "PARTNERSHIPS.md").unlink()
    vault.unlock_data("correct horse", tmp_path)
    assert "Gymshark" in (tmp_path / "data" / "state.json").read_text()
    with pytest.raises(InvalidTag):
        vault.unlock_data("wrong", tmp_path)


def test_vault_lock_pages_hides_deals(tmp_path, monkeypatch):
    import base64, re
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from tracker import vault
    monkeypatch.setattr(vault, "ITERATIONS", 1000)
    page = '<html><script type="application/json" id="deal-json">{"Gymshark": 1}</script></html>'
    (tmp_path / "index.html").write_text(page)
    (tmp_path / "unanswered.html").write_text(page)
    assert vault.lock_pages(tmp_path, "pw") == ["index.html", "unanswered.html"]
    locked = (tmp_path / "index.html").read_text()
    assert "Gymshark" not in locked and 'id="deal-json"' not in locked and "ITER = 1000" in locked
    blob = base64.b64decode(re.search(r'id="vault"[^>]*>([^<]+)<', locked).group(1))
    assert gzip.decompress(AESGCM(vault.page_key("pw")).decrypt(blob[:12], blob[12:], None)).decode() == page
    vault.placeholder_pages(tmp_path)
    assert "Gymshark" not in (tmp_path / "unanswered.html").read_text()


def test_accepted_deals_reread_once_for_payment_tracking():
    from tracker.main import DEADLINE_VERSION, EXTRACT_VERSION, PAYMENT_VERSION

    t1 = [raw_msg("x1", "DN", "a@nike.com", "Nike sponsorship old"), raw_msg("x2", "DN", ME, "Invoice attached", ts=1_700_000_100_000)]
    t2 = [raw_msg("y1", "NG", "b@nike.com", "Nike sponsorship pitch"), raw_msg("y2", "NG", ME, "Rates?", ts=1_700_000_100_000)]
    base = {"i_replied": True, "deals": [], "extract_version": EXTRACT_VERSION, "deadline_version": DEADLINE_VERSION}
    store = Store(state={"partnerships": {
        "DN": {**base, "thread_id": "DN", "status": "Completed", "creator_accepted": "Accepted", "last_message_id": "x2"},
        "NG": {**base, "thread_id": "NG", "status": "Negotiating", "creator_accepted": "Not yet", "last_message_id": "y2"},
    }})
    ex = FakeExtractor()
    run(CFG, FakeGmail({"DN": t1, "NG": t2}), ex, store, check_dns=False)
    assert ex.calls == 1  # finished deals too, but not pitches still being discussed
    assert store.partnerships["DN"]["payment_version"] == PAYMENT_VERSION
    run(CFG, FakeGmail({"DN": t1, "NG": t2}), ex, store, check_dns=False)
    assert ex.calls == 1


def test_shared_edit_store_only_in_locked_pages(tmp_path, monkeypatch):
    """With EDITS_TOKEN, the token is built into the pages so anyone with the password can save,
    but only ever inside the encrypted pages; and changes saved there are applied."""
    import base64, re
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from tracker import main as m, vault
    monkeypatch.setattr(vault, "ITERATIONS", 1000)
    monkeypatch.setattr(m, "ROOT", tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "style.css").write_text("")
    monkeypatch.setenv("EDITS_TOKEN", "github_pat_TEST123")
    shared = m.edit_store({})
    assert shared == {"repo": m.EDITS_REPO, "token": "github_pat_TEST123"}
    monkeypatch.setattr("tracker.reels.fetch_reels", lambda: [])
    store = Store(state={"partnerships": {}})
    edits_text = vault.seal_json({"deals": {}}, vault.page_key("pw"))
    m.rebuild_site({}, store, "pw", edits_text, shared)
    for name in ("index.html", "unanswered.html"):
        locked = (tmp_path / "docs" / name).read_text()
        assert "github_pat_" not in locked
        blob = base64.b64decode(re.search(r'id="vault"[^>]*>([^<]+)<', locked).group(1))
        page = gzip.decompress(AESGCM(vault.page_key("pw")).decrypt(blob[:12], blob[12:], None)).decode()
        assert 'id="edit-store"' in page and "github_pat_TEST123" in page
    assert (tmp_path / "vault" / "edits_seen.txt").read_text().strip()
    # no password: placeholder pages, no token anywhere
    m.rebuild_site({}, store, "", edits_text, shared)
    assert not any("github_pat_" in p.read_text() for p in (tmp_path / "docs").glob("*.html"))
    # unchanged edits: the hourly rebuild skips
    monkeypatch.setattr(m, "load_edits_text", lambda s: edits_text)
    m.rebuild_site({}, store, "pw", edits_text, shared)
    called = []
    monkeypatch.setattr(m, "rebuild_site", lambda *a, **k: called.append(1))
    m.rebuild_from_edits({}, store, "pw", only_if_changed=True)
    assert not called
    monkeypatch.setattr(m, "load_edits_text", lambda s: edits_text + " ")
    m.rebuild_from_edits({}, store, "pw", only_if_changed=True)
    assert called


def test_manual_payments_count_and_set_status():
    from tracker.payments import apply_edits, clean_payments, money_summary, payment_status
    deal = {"thread_id": "T", "status": "In progress", "creator_accepted": "Accepted", "compensation_amount": 1000,
            "compensation_currency": "USD", "compensation_type": "Flat fee", "payment_status": "Invoiced"}
    rows = [dict(deal)]
    edits = {"payments": [{"id": "a", "deal": "T", "amount": 400, "date": "2026-12-03", "note": "half"},
                          {"id": "b", "from": "Creator fund", "amount": 50, "date": "2026-11-20"},
                          {"id": "bad", "deal": "T", "amount": "x", "date": "2026-12-01"}]}
    assert len(clean_payments(edits)) == 2
    apply_edits(rows, edits, lambda r: r["thread_id"])
    assert payment_status(rows[0], True) == ("Partly paid", "you")
    unlinked = [x for x in clean_payments(edits) if not x["deal"]]
    m = money_summary(rows, "2026-12-16", lambda r: True, unlinked)
    assert (m["month"], m["year"], m["waiting"]) == (400, 450, 600)
    assert m["owed"][0]["amount"] == 600
    # paid in full
    edits["payments"].append({"id": "c", "deal": "T", "amount": 600, "date": "2026-12-10"})
    rows = [dict(deal)]
    apply_edits(rows, edits, lambda r: r["thread_id"])
    assert payment_status(rows[0], True)[0] == "Paid"
    m = money_summary(rows, "2026-12-16", lambda r: True, unlinked)
    assert (m["month"], m["year"], m["owed"]) == (1000, 1050, [])
    # marked paid by hand with only part logged: the rest counts on the paid date, nothing double counted
    rows = [dict(deal, paid_date="2026-10-01")]
    apply_edits(rows, {"deals": {"T": {"payment_status": "Paid"}}, "payments": edits["payments"][:1]}, lambda r: r["thread_id"])
    m = money_summary(rows, "2026-12-16", lambda r: True)
    assert (m["month"], m["year"]) == (400, 1000)


def _pdf_bytes(text):
    """A tiny one-page PDF with `text` on it."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out)); out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offs)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, x)


def _docx_bytes(text):
    import io, zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                   f'<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>')
    return buf.getvalue()


def _with_files(raw, files):
    """Turn raw_msg's single-part payload into multipart with attachments [(name, mime, bytes)]."""
    body = raw["payload"]
    parts = [{"mimeType": body["mimeType"], "body": body["body"]}]
    for i, (name, mime, data) in enumerate(files):
        parts.append({"mimeType": mime, "filename": name, "body": {"attachmentId": f"att{i}", "size": len(data)}})
    raw["payload"] = {"mimeType": "multipart/mixed", "headers": body["headers"], "parts": parts}
    raw["_files"] = {f"att{i}": base64.urlsafe_b64encode(d).decode() for i, (_, _, d) in enumerate(files)}
    return raw


class FakeGmailFiles(FakeGmail):
    def __init__(self, threads):
        super().__init__(threads)
        self.fetched = []

    def get_attachment(self, mid, aid):
        self.fetched.append((mid, aid))
        for msgs_ in self.threads.values():
            for m in msgs_:
                if m["id"] == mid:
                    return m["_files"][aid]
        raise KeyError(aid)


def test_relevant_attachments_are_read_and_sent_with_the_email():
    from tracker.attachments import read_attachments
    raw = _with_files(raw_msg("m1", "T", "a@nike.com", "Hi, see attached."), [
        ("Invoice-0042.pdf", "application/pdf", _pdf_bytes("Invoice total 1500 USD due 2026-12-30")),
        ("Nike contract.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         _docx_bytes("Two Reels, post by January 9")),
        ("notes.txt", "text/plain", b"lunch menu"),        # no hint it matters: the email says nothing either
        ("photo.jpg", "image/jpeg", b"\xff\xd8"),
    ])
    gm = FakeGmailFiles({"T": [raw]})
    m = msgs(raw)
    assert [a["filename"] for a in m[0].attachments] == ["Invoice-0042.pdf", "Nike contract.docx", "notes.txt", "photo.jpg"]
    assert read_attachments(m, gm.get_attachment) == 2
    assert {a for _, a in gm.fetched} == {"att0", "att1"}  # the menu and the photo are never downloaded
    t = m[0].attachment_text
    assert "[Attached file: Invoice-0042.pdf]" in t and "Invoice total 1500 USD" in t and "Two Reels, post by January 9" in t
    assert "lunch menu" not in t
    from tracker.emailparse import render_thread_for_llm, thread_chunks
    assert "Invoice total 1500 USD" in render_thread_for_llm(m, ME)
    assert "Invoice total 1500 USD" in thread_chunks(m, ME)[0]


def test_text_attachment_counts_when_the_email_mentions_an_invoice():
    from tracker.attachments import read_attachments
    raw = _with_files(raw_msg("m1", "T", ME, "Here is my invoice for the campaign."),
                      [("doc.txt", "text/plain", b"Amount: $800")])
    m = msgs(raw)
    assert read_attachments(m, FakeGmailFiles({"T": [raw]}).get_attachment) == 1


def test_existing_deals_reread_only_if_they_have_relevant_attachments():
    from tracker.main import (ATTACH_VERSION, CAREFUL_VERSION, DEADLINE_VERSION, EXTRACT_VERSION,
                              PAYMENT_VERSION)
    plain = [raw_msg("p1", "P", "a@nike.com", "Nike sponsorship $500")]
    filed = [_with_files(raw_msg("f1", "F", "b@nike.com", "Nike sponsorship, contract attached"),
                         [("contract.pdf", "application/pdf", _pdf_bytes("Nike pays 800 for one Reel"))])]
    base = {"i_replied": True, "status": "Negotiating", "deals": [], "extract_version": EXTRACT_VERSION,
            "deadline_version": DEADLINE_VERSION, "payment_version": PAYMENT_VERSION, "careful_version": CAREFUL_VERSION,
            "message_count": 1}
    store = Store(state={"partnerships": {"P": {**base, "thread_id": "P", "last_message_id": "p1"},
                                          "F": {**base, "thread_id": "F", "last_message_id": "f1"}}})
    seen = []

    class Ex(FakeExtractor):
        def extract(self, text, previous, today, note=None, **kw):
            seen.append(text)
            return super().extract(text, previous, today, note, **kw)
    ex = Ex()
    run(CFG, FakeGmailFiles({"P": plain, "F": filed}), ex, store, check_dns=False)
    assert ex.calls == 1 and "Nike pays 800 for one Reel" in seen[0]
    assert store.partnerships["P"]["attach_version"] == ATTACH_VERSION  # checked, not re-read
    assert store.partnerships["F"]["attach_version"] == ATTACH_VERSION
    ex2 = Ex()
    run(CFG, FakeGmailFiles({"P": plain, "F": filed}), ex2, store, check_dns=False)
    assert ex2.calls == 0  # nothing again next time


def test_attachment_checks_continue_after_budget_is_spent():
    from tracker.main import (ATTACH_VERSION, CAREFUL_VERSION, DEADLINE_VERSION, EXTRACT_VERSION,
                              PAYMENT_VERSION)
    plain = [raw_msg("p1", "P", "a@nike.com", "Nike sponsorship $500")]
    filed = [_with_files(raw_msg("f1", "F", "b@nike.com", "Nike sponsorship, invoice attached"),
                         [("invoice.pdf", "application/pdf", _pdf_bytes("Total 800"))])]
    base = {"i_replied": True, "status": "Negotiating", "deals": [], "extract_version": EXTRACT_VERSION,
            "deadline_version": DEADLINE_VERSION, "payment_version": PAYMENT_VERSION, "careful_version": CAREFUL_VERSION,
            "message_count": 1}
    store = Store(state={"partnerships": {"P": {**base, "thread_id": "P", "last_message_id": "p1"},
                                          "F": {**base, "thread_id": "F", "last_message_id": "f1"}}})
    ex = FakeExtractor()
    run({**CFG, "daily_budget_usd": 0}, FakeGmailFiles({"P": plain, "F": filed}), ex, store, check_dns=False)
    assert ex.calls == 0
    assert store.partnerships["P"]["attach_version"] == ATTACH_VERSION  # free check still done
    assert store.partnerships["F"].get("attach_version", 0) == 0 and "F" in store.state["pending"]


def test_new_reply_on_long_thread_reads_only_the_new_emails():
    from tracker.main import (ATTACH_VERSION, CAREFUL_VERSION, DEADLINE_VERSION, EXTRACT_VERSION,
                              PAYMENT_VERSION)
    t = [raw_msg("a1", "L", "a@nike.com", "Nike sponsorship FIRST PITCH $500", ts=1_700_000_000_000),
         raw_msg("a2", "L", ME, "Sounds good, OLD REPLY", ts=1_700_000_100_000),
         raw_msg("a3", "L", "a@nike.com", "Great, contract attached SECOND", ts=1_700_000_200_000)]
    t[2] = _with_files(t[2], [("contract.pdf", "application/pdf", _pdf_bytes("OLD CONTRACT TEXT"))])
    base = {"i_replied": True, "status": "Negotiating", "deals": [], "extract_version": EXTRACT_VERSION,
            "deadline_version": DEADLINE_VERSION, "payment_version": PAYMENT_VERSION, "careful_version": CAREFUL_VERSION,
            "attach_version": ATTACH_VERSION, "message_count": 3, "brand_name": "Nike"}
    store = Store(state={"partnerships": {"L": {**base, "thread_id": "L", "last_message_id": "a3"}}})
    seen = []

    class Ex(FakeExtractor):
        def extract(self, text, previous, today, note=None, **kw):
            seen.append((text, previous, kw))
            return super().extract(text, previous, today, note, **kw)
    new = t + [_with_files(raw_msg("a4", "L", "a@nike.com", "Nike: invoice paid, $500 sent", ts=1_700_000_300_000),
                           [("receipt.pdf", "application/pdf", _pdf_bytes("RECEIPT 500"))])]
    gm = FakeGmailFiles({"L": new})
    ex = Ex()
    run(CFG, gm, ex, store, check_dns=False)
    assert ex.calls == 1
    text, previous, kw = seen[0]
    assert "invoice paid" in text and "RECEIPT 500" in text and "SECOND" in text  # new email + the one before
    assert "FIRST PITCH" not in text and "OLD REPLY" not in text and "OLD CONTRACT TEXT" not in text
    assert previous and previous["brand_name"] == "Nike" and not kw.get("careful")
    assert {a for _, a in gm.fetched} == {"att0"} and gm.fetched[0][0] == "a4"  # only the new email's file


# ---------------------------------------------------------------- token savings
class _Usage:
    def __init__(self, i=0, w=0, r=0, o=0):
        self.input_tokens, self.cache_creation_input_tokens, self.cache_read_input_tokens, self.output_tokens = i, w, r, o


def test_call_cost_counts_cache_and_batch_prices():
    from tracker.extractor import call_cost
    m = "claude-haiku-5-5"  # $0.10 in / $0.50 out per million
    assert call_cost(m, _Usage(i=50_000)) == pytest.approx(0.005)
    assert call_cost(m, _Usage(r=50_000)) == pytest.approx(0.0005)
    assert call_cost(m, _Usage(w=50_000)) == pytest.approx(0.00625)
    assert call_cost(m, _Usage(i=50_000, o=10_000), batch=True) == pytest.approx(0.005)
    assert call_cost(m, _Usage(i=150_000)) == pytest.approx(0.075)  # over 100K: 5x price


class _Block:
    def __init__(self, name, data):
        self.type, self.name, self.input = "tool_use", name, data


class _Msg:
    def __init__(self, name, data):
        self.content, self.usage = [_Block(name, data)], _Usage(i=1000, o=100)


def _answer(params):
    """What the fake Claude answers, by which tool was asked for."""
    name = params["tools"][0]["name"]
    text = params["messages"][-1]["content"]
    if name == "record_pitch":
        return _Msg(name, {"is_partnership": "Nike" in text, "brand_name": "Nike", "official_domain": "nike.com",
                           "official_domain_source": "known", "via_agency_or_platform": False, "deliverables": ["1 Reel"],
                           "red_flags": [], "location_source": "unknown", "compensation_amount": 500,
                           "compensation_currency": "USD", "compensation_type": "Flat fee"})
    return _Msg(name, {"is_partnership": True, "brand_name": "Nike", "official_domain": "nike.com",
                       "official_domain_source": "known", "via_agency_or_platform": False, "deliverables": ["1 Reel"],
                       "red_flags": [], "location_source": "unknown", "status": "Negotiating",
                       "creator_accepted": "Not yet", "deals": []})


class FakeAnthropic:
    """messages.create plus a tiny Message Batches API."""

    def __init__(self):
        self.created, self.batches_made = [], []
        outer = self

        class Batches:
            def create(self, requests):
                outer.batches_made.append(requests)
                return type("B", (), {"id": f"b{len(outer.batches_made)}", "processing_status": "ended"})()

            def retrieve(self, bid):
                return type("B", (), {"id": bid, "processing_status": "ended"})()

            def results(self, bid):
                reqs = outer.batches_made[int(bid[1:]) - 1]
                for r in reqs:
                    res = type("R", (), {"type": "succeeded", "message": _answer(r["params"])})()
                    yield type("X", (), {"custom_id": r["custom_id"], "result": res})()

            def cancel(self, bid):
                pass

        class Messages:
            batches = Batches()

            def create(self, **kw):
                outer.created.append(kw)
                return _answer(kw)

        self.messages = Messages()


def test_calls_cache_the_fixed_instructions():
    from tracker.extractor import Extractor
    fake = FakeAnthropic()
    ex = Extractor("claude-haiku-5-5", client=fake)
    ex.extract("--- Message 1 | From: a@nike.com\n\nNike sponsorship", None, "2026-12-16")
    sysblock = fake.created[0]["system"]
    assert sysblock[0]["cache_control"] == {"type": "ephemeral"} and "You review email threads" in sysblock[0]["text"]


def test_new_pitch_gets_light_read_then_full_read_after_reply():
    from tracker.extractor import Extractor
    fake = FakeAnthropic()
    ex = Extractor("claude-haiku-5-5", client=fake)
    pitch = [raw_msg("n1", "N", "a@nike.com", "Nike sponsorship: $500 for 1 Reel?", ts=1_700_000_000_000),
             raw_msg("n2", "N", "a@nike.com", "Following up on Nike!", ts=1_700_000_100_000)]
    store = Store(state={"partnerships": {}})
    run(CFG, FakeGmail({"N": pitch}), ex, store, check_dns=False)
    assert [c["tools"][0]["name"] for c in fake.created] == ["record_pitch"]  # one short call, not a full read
    rec = store.partnerships["N"]
    assert rec["light"] and rec["status"] == "Awaiting my reply" and rec["brand_name"] == "Nike"
    # a brand follow-up with no reply from you: still light
    pitch.append(raw_msg("n3", "N", "a@nike.com", "Nike again", ts=1_700_000_200_000))
    run(CFG, FakeGmail({"N": pitch}), ex, store, check_dns=False)
    assert [c["tools"][0]["name"] for c in fake.created][-1] == "record_pitch"
    # you reply: one full read of the whole thread
    fake.created.clear()
    pitch.append(raw_msg("n4", "N", ME, "Sounds good, send the brief", ts=1_700_000_300_000))
    run(CFG, FakeGmail({"N": pitch}), ex, store, check_dns=False)
    names = [c["tools"][0]["name"] for c in fake.created]
    assert "record_pitch" not in names and "record_partnership" in names
    assert "FIRST" not in fake.created[-1]["messages"][0]["content"]  # sanity: real thread text sent
    assert "Nike sponsorship: $500" in fake.created[-1]["messages"][0]["content"]
    assert store.partnerships["N"]["light"] is False


def test_batch_mode_groups_each_round_into_one_batch():
    from tracker.extractor import Extractor
    fake = FakeAnthropic()
    ex = Extractor("claude-haiku-5-5", client=fake, batch=True)
    ex.batcher.poll = 0
    threads = {f"T{i}": [raw_msg(f"m{i}", f"T{i}", "a@nike.com", f"Nike sponsorship pitch {i}")] for i in range(5)}
    threads["L"] = [raw_msg("l1", "L", "a@nike.com", "Nike sponsorship $500", ts=1_700_000_000_000),
                    raw_msg("l2", "L", ME, "Yes please", ts=1_700_000_100_000)]
    store = Store(state={"partnerships": {}})
    stats = run(CFG, FakeGmail(threads), ex, store, check_dns=False)
    assert fake.created == []  # nothing sent one by one
    assert len(store.partnerships) == 6 and stats["errors"] == 0
    # round 1: five pitches + the read of the conversation; round 2: its second look
    assert [len(b) for b in fake.batches_made] == [6, 1]
    assert ex.spent == pytest.approx(7 * (1000 * 0.10 + 100 * 0.50) / 1e6 * 0.5)


def test_unanswered_rows_open_details_and_short_flags(tmp_path):
    from tracker.site import build_site

    r = {"thread_id": "U1", "brand_name": "Glamly", "status": "New inquiry", "creator_accepted": "Not yet",
         "i_replied": False, "last_message_date": "2026-12-01", "verification": {"score": 10, "label": "Likely scam", "reasons": ["Bad domain"]}}
    build_site([r], None, tmp_path, today="2026-12-02")
    p2 = (tmp_path / "unanswered.html").read_text()
    row = p2[p2.index('id="inbox"'):]
    row = row[:row.index("</table>")]
    assert 'data-open="' in row and "tr.dataset.open" in p2
    assert '<span class="full">Possible scam</span><span class="short">Scam?</span>' in row
    assert "No matches." in p2


def test_passed_due_dates_count_as_done(tmp_path):
    from tracker.site import assume_done, build_site

    def after(today, **kw):
        r = _knock(**kw)
        assume_done(r, today)
        return r["status"], [(it.get("draft_done"), it.get("post_done")) for it in r["deliverable_items"]]

    assert after("2026-12-05") == ("In progress", [(None, None), (None, None)])  # due today: not yet
    assert after("2026-12-06") == ("In progress", [(True, None), (None, None)])
    assert after("2026-12-12")[0] == "In progress"
    assert after("2026-12-13") == ("Completed", [(True, True), (True, True)])
    # a video still to come, or one without a date, keeps the deal going
    for last in ({"item": "Reel 2", "post_due": "2027-01-05"}, {"item": "Reel 2"}):
        st, _ = after("2026-12-21", deliverable_items=[{"item": "Reel 1", "post_due": "2026-12-20"}, last])
        assert st == "In progress"
    # a status set by hand is kept, and nothing is assumed for a deal that was never agreed
    assert after("2026-12-21", fixed=True)[0] == "In progress"
    assert after("2026-12-21", status="Negotiating", creator_accepted="Not yet") == ("Negotiating", [(None, None)] * 2)
    # one date for the whole deal
    one = {"status": "In progress", "creator_accepted": "Accepted", "post_due_date": "2026-12-20"}
    r = {**one, "deliverables": ["1 Reel"]}
    assume_done(r, "2026-12-21")
    assert r["status"] == "Completed"
    r = {**one, "deliverables": ["Reel 1", "Reel 2"]}
    assume_done(r, "2026-12-21")
    assert r["status"] == "In progress"

    paid = {"compensation_amount": 1560, "compensation_currency": "USD", "partnership_type": "Paid sponsorship"}
    out = build_site([_knock(**paid)], None, tmp_path, today="2026-12-21")
    p1 = (tmp_path / "index.html").read_text()
    assert out["past"] == 1 and out["accepted"] == 0 and out["_summary"]["due"] == []
    assert out["_summary"]["owed"] == 1560  # done, but still owed
    assert "d late" not in p1 and "anything late" not in p1


def test_popup_lists_the_brands_other_deals(tmp_path):
    """Dr. Althea can be active, finished, in discussion and unanswered at once; each pop-up links the rest."""
    import json
    from tracker.site import build_site

    main = {"thread_id": "DA", "brand_name": "Dr. Althea", "i_replied": True, "last_message_date": "2026-12-02", "deals": [
        {"title": "Sept Reel", "status": "Completed", "creator_accepted": "Accepted", "compensation_amount": 1000},
        {"title": "Package", "status": "In progress", "creator_accepted": "Accepted", "compensation_amount": 3000}]}
    pitch = {"thread_id": "DB", "brand_name": "Dr. Althea", "i_replied": False, "status": "Awaiting my reply",
             "creator_accepted": "Not yet", "subject": "New serum", "last_message_date": "2026-12-02"}
    solo = {"thread_id": "S", "brand_name": "Knock", "i_replied": True, "status": "In progress",
            "creator_accepted": "Accepted", "last_message_date": "2026-12-01"}
    c = build_site([main, pitch, solo], None, tmp_path, today="2026-12-03")
    data = lambda f: json.loads(re.search(r'id="deal-json">(.*?)</script>', (tmp_path / f).read_text(), re.S).group(1))
    d1, d2 = data("index.html"), data("unanswered.html")
    assert [(o["id"], o["page"]) for o in d1["DA-1"]["others"]] == [("DA-0", 0), ("DB-0", 1)]
    assert [(o["id"], o["page"]) for o in d2["DB-0"]["others"]] == [("DA-1", 0), ("DA-0", 0)]
    assert "others" not in d1["S-0"]
    p1 = (tmp_path / "index.html").read_text()
    assert f'Active <span class="count">{c["accepted"]}</span>' in p1 and f'Completed <span class="count">{c["past"]}</span>' in p1
    # the header counts them apart too
    stats = re.sub(r"<[^>]+>", " ", p1[p1.index('class="stats"'):p1.index('class="search"')])
    assert f'{c["accepted"]}   Active' in stats and f'{c["past"]}   Completed' in stats and "Accepted" not in stats


def test_deal_with_something_still_due_is_not_finished():
    from tracker.site import classify

    r = {"creator_accepted": "Accepted", "status": "In progress", "i_replied": True, "end_date": "2026-12-20",
         "deliverable_items": [{"item": "Video", "draft_due": "2026-12-21"}]}
    assert classify(r, "2026-12-21") == "accepted"  # due today
    assert classify(r, "2026-12-22") == "past"
    assert classify({**r, "status": "Completed"}, "2026-12-21") == "past"


def test_finished_table_has_the_same_phone_columns():
    css = open("docs/style.css").read()
    for c in ("status", "pay", "due", "last"):
        assert f"#deals .c-{c}, #discussion .c-{c}, #finished .c-{c} {{" in css


def test_due_column_shows_the_final_deliverables_date(tmp_path):
    from tracker.site import build_site, final_due

    base = {"i_replied": True, "creator_accepted": "Accepted", "last_message_date": "2026-12-02"}
    done = {**base, "thread_id": "F", "brand_name": "Skin", "status": "Completed", "deliverable_items": [
        {"item": "Reel 1", "post_due": "2026-09-12"}, {"item": "Reel 2", "post_due": "2026-10-03"}, {"item": "Story"}]}
    going = {**base, "thread_id": "G", "brand_name": "Glow", "status": "In progress", "deliverable_items": [
        {"item": "Reel 1", "draft_due": "2026-12-10", "post_due": "2026-12-14"}, {"item": "Reel 2", "post_due": "2026-12-28"}]}
    assert final_due(done) == "2026-10-03" and final_due(going) == "2026-12-28" and final_due(base) is None
    assert final_due({"draft_due_date": "2026-12-01"}) == "2026-12-01"
    build_site([done, going], None, tmp_path, today="2026-12-03")
    p1 = (tmp_path / "index.html").read_text()
    fin = p1[p1.index('id="finished"'):p1.index('id="discussion"')]
    act = p1[p1.index('id="deals"'):p1.index('id="finished"')]
    assert ">Oct 3" in fin and ">Details<" not in fin
    assert 'class="due-final">Final Dec 28' in act and 'data-date="2026-12-10"' in act


def test_unanswered_starts_with_the_newest_email(tmp_path):
    from tracker.site import build_site

    def pitch(tid, brand, day, pay):
        return {"thread_id": tid, "brand_name": brand, "status": "New", "i_replied": False,
                "compensation_amount": pay, "last_message_date": day}
    build_site([pitch("A", "Oldrich", "2026-11-20", 5000), pitch("B", "Newcomer", "2026-12-02", None),
                pitch("C", "Middle", "2026-11-28", 300)], None, tmp_path, today="2026-12-03")
    p2 = (tmp_path / "unanswered.html").read_text()
    table = p2[p2.index('id="inbox"'):]
    assert table.index("Newcomer") < table.index("Middle") < table.index("Oldrich")
    assert re.search(r'class="c-last num"[^>]*aria-sort=descending', table) and "Newest email first" in p2


# ---------------------------------------------------------------- Instagram reels and deals
def _reel(i, day, caption, **k):
    return {"id": str(10000 + i), "date": day, "title": caption[:20], "caption": caption, "views": 100,
            "link": "https://www.instagram.com/reel/x/", "ad": False, "brand": "", **k}


def _deal(tid, brand, items=(), **k):
    return {"thread_id": tid, "brand_name": brand, "status": "In progress", "creator_accepted": "Accepted",
            "deliverable_items": [dict(it) for it in items], **k}


def test_reel_suggestions():
    from tracker import reels as ig
    from tracker.site import deal_id
    deals = [_deal("AX", "AXIS-Y", [{"item": "Content outline for the Reel"}, {"item": "1 integrated Instagram Reel"}], accepted_date="2026-12-09"),
             _deal("K", "KNOCK (Some Agency)", [{"item": "1 Reel"}], accepted_date="2026-12-01"),
             _deal("A1", "Dr. Althea", [{"item": "1 Reel", "post_due": "2026-09-30"}], accepted_date="2026-09-09"),
             _deal("A2", "Dr. Althea", [{"item": "1 Reel", "post_due": "2026-11-09"}], accepted_date="2026-10-29")]
    reels = [_reel(1, "2026-12-20", "sugar cookie makeup #axisy Glow Serum @axisy_official"),
             _reel(2, "2026-12-16", "Ad get the glow @knock.global @knock_comma"),
             _reel(3, "2026-12-01", "loving @axisy_official"),            # before that deal was agreed
             _reel(4, "2026-12-02", "my plug @lorealparis @sephora"),     # no deal with them
             _reel(5, "2026-11-10", "Ad | the @dr.altheaglobal lash serum"),
             _reel(6, "2026-09-30", "Ad pov @dr.altheaglobal"),
             _reel(7, "2026-12-18", "Ad for someone new"),
             _reel(8, "2026-12-19", "adorable makeup, add to cart"),
             _reel(9, "2026-01-02", "Ad ancient")]
    got = {x["id"]: x["deal"] for x in ig.suggest(reels, {}, deals, deal_id, "2026-12-22")}
    assert got == {"10001": "AX-0", "10002": "K-0", "10005": "A2-0", "10006": "A1-0", "10007": ""}
    # decided reels are not asked about again, and a deal with its reel linked asks for no more
    links = ig.clean_links({"reels": {"10007": {"ad": False}, "10003": {"ad": True, "deal": "AX-0"}}})
    left = {x["id"] for x in ig.suggest(reels, links, deals, deal_id, "2026-12-22")}
    assert "10007" not in left and "10001" not in left and "10002" in left
    assert ig.suggest(None, {}, deals, deal_id, "2026-12-22") == []


def test_linked_reel_marks_deal_posted(tmp_path):
    from tracker.site import build_site
    recs = [_deal("AX", "AXIS-Y", [{"item": "Content outline"}, {"item": "1 Instagram Reel", "post_due": "2026-12-30"}, {"item": "60 days usage rights"}]),
            _deal("TWO", "Twobrand", [{"item": "2 Reels", "post_due": "2026-12-30"}, {"item": "1 story", "post_due": "2027-01-02"}]),
            _deal("SET", "Setbrand", [{"item": "1 Reel", "post_due": "2026-12-30"}])]
    link = lambda d: {"ad": True, "deal": d, "date": "2026-12-20", "title": "t"}
    edits = {"deals": {"SET-0": {"status": "In progress"}},
             "reels": {"10001": link("AX-0"), "10002": link("TWO-0"), "10003": link("SET-0")}}
    build_site(recs, None, tmp_path, today="2026-12-22", edits=edits, reels=[])
    page = (tmp_path / "index.html").read_text()
    d = json.loads(re.search(r'id="deal-json">(.*?)</script>', page, re.S).group(1))
    ax = {i["item"]: i for i in d["AX-0"]["items"]}
    assert d["AX-0"]["status"] == "Completed" and ax["1 Instagram Reel"]["posted"] == "Dec 20"
    assert not d["TWO-0"]["items"][0]["post_done"]  # one of two reels is up
    assert d["TWO-0"]["status"] != "Completed"
    assert d["SET-0"]["status"] == "In progress" and d["SET-0"]["items"][0]["post_done"]  # your status stays
    edits["reels"]["10004"] = link("TWO-0")
    build_site(recs, None, tmp_path, today="2026-12-22", edits=edits, reels=None)  # reels unreadable: links still count
    d = json.loads(re.search(r'id="deal-json">(.*?)</script>', (tmp_path / "index.html").read_text(), re.S).group(1))
    assert d["TWO-0"]["items"][0]["post_done"] and d["TWO-0"]["status"] != "Completed"  # the story is still due


@pytest.mark.parametrize("line, pieces", [
    ("3 videos for the package", 3), ("2 Instagram Reels", 2), ("2x Reels", 2), ("3 x 30-second Reels", 3), ("2 paid bedding product videos (ads)", 2),
    ("3-5 Instagram Reels (count not fixed)", 3), ("2 more videos", 2), ("1 Reel", 1), ("Instagram Reel", 1), ("Video 2 of 3", 1), ("1 of 3 videos", 1),
    # a length, a period, or a number of something else is not a number of videos
    ("30-60 second video", 1), ("60-second Reel", 1), ("15 sec Reel", 1), ("9:16 video", 1), ("4K video", 1), ("48 hour post", 1),
    ("3 Stories and 1 Reel", 1), ("10 photos + 1 video", 1), ("2 rounds of changes to the video", 1),
    ("3 Stories", 0), ("2 TikTok videos", 0), ("12 months of usage rights for the Reel", 0),
])
def test_how_many_reels_a_deliverable_asks_for(line, pieces):
    from tracker.reels import _wanted

    assert _wanted({"item": line}) == pieces


def test_a_package_goes_on_until_all_its_videos_are_done(tmp_path):
    """Three videos agreed, one of them listed with a date: the other two are still to come."""
    from tracker.site import build_site

    pack = _deal("P", "Packbrand", [{"item": "Long-term package video", "post_due": "2026-12-20"}], status="Agreed", i_replied=True,
                 last_message_date="2026-12-02", deliverables=["3 videos for the long-term package (one is due December 20)"])
    link = lambda day: {"ad": True, "deal": "P-0", "date": day, "title": "t"}

    def built(rec, *days):
        edits = {"reels": {str(10001 + i): link(d) for i, d in enumerate(days)}}
        out = build_site([rec], None, tmp_path, today="2026-12-24", edits=edits, reels=[_reel(9, "2026-12-23", "Ad @packbrand")])
        page = (tmp_path / "index.html").read_text()
        return out, page, json.loads(re.search(r'id="deal-json">(.*?)</script>', page, re.S).group(1))["P-0"]

    for days in ((), ("2026-12-09",)):  # its date has passed, or a reel is linked to it: one of three is done
        out, page, d = built(pack, *days)
        assert (out["accepted"], out["past"]) == (1, 0) and d["status"] == "Agreed"
        assert [(i["item"], i["post_done"]) for i in d["items"]] == [("Long-term package video", True), ("2 more videos", False)]
        row = page[page.index(">Packbrand<"):]
        assert ">Details<" in row[:row.index("</tr>")]  # the last video has no date yet, so none is shown as the final one
    assert '"suggest": [{"id": "10009", "deal": "P-0"' in page  # the next reel is offered for the same deal
    # the reel closest to the due date is the one that was due; the count goes down with each reel
    out, _, d = built(pack, "2026-12-09", "2026-12-23")
    assert out["accepted"] == 1 and [(i["item"], i["post_done"], i.get("posted")) for i in d["items"]] == [
        ("Long-term package video", True, "Dec 23"), ("Another video", True, "Dec 9"), ("1 more video", False, None)]
    out, page, d = built(pack, "2026-12-09", "2026-12-23", "2026-12-24")
    assert out["past"] == 1 and [(i["item"], i["post_done"]) for i in d["items"]] == [("Long-term package video", True)] + [("Another video", True)] * 2
    assert '"suggest": [{"id": "10009", "deal": ""' in page  # an ad by its caption, but no video of this deal is left to come
    # one more
    two = {**pack, "deliverables": ["2 Reels"]}
    assert [i["item"] for i in built(two)[2]["items"]] == ["Long-term package video", "1 more reel"]
    # nothing is added when every video is listed, when the emails say it is all done, or before you agree
    for same in ({"deliverables": ["1 Reel", "60 days of usage rights"]}, {"deliverables": ["3 Stories"]}, {"status": "Completed"},
                 {"deliverables": ["1 Reel", "Co-post with the brand", "Reel stays up for 12 months"]},
                 {"deliverables": ["3-5 videos (number not fixed)"]}, {"deliverables": ["2 rounds of changes to the video"]},
                 {"deliverable_items": [{"item": "Package videos", "post_due": "2026-12-20"}]},
                 {"deliverable_items": [{"item": f"{x} video", "post_due": "2026-12-20"} for x in ("First", "Second", "TikTok")]}):
        out, _, d = built({**pack, **same})
        assert out["past"] == 1 and not [i for i in d["items"] if "more" in i["item"]], same
    open_ = {**pack, "status": "Negotiating", "creator_accepted": "Not yet", "last_from_me": True, "last_message_date": "2026-12-20"}
    assert len(built(open_)[2]["items"]) == 1


def test_an_agreed_deal_nothing_came_of_goes_quiet(tmp_path):
    from tracker.site import build_site, classify

    old = {"thread_id": "F", "brand_name": "Fadedbrand", "status": "Agreed", "creator_accepted": "Accepted", "accepted_date": "2026-10-01",
           "acceptance_evidence": "That works for me", "compensation_amount": 900, "i_replied": True, "last_from_me": False,
           "last_message_date": "2026-10-03", "deliverable_items": [{"item": "1 Reel"}], "next_step": "Ask about the contract"}
    today = "2026-12-24"
    assert classify(old, today) == "quiet"
    assert classify({**old, "last_message_date": "2026-11-24"}, today) == "quiet"     # exactly 30 days
    assert classify({**old, "last_message_date": "2026-11-25"}, today) == "accepted"  # 29
    assert classify({**old, "last_message_date": "2026-11-25"}, today, agreed_quiet_after_days=14) == "quiet"  # the setting is respected
    assert CFG["agreed_quiet_after_days"] == 30
    # any sign that it is going on keeps it with your active deals
    for going in ({"post_due_date": "2027-01-10"}, {"deliverable_items": [{"item": "1 Reel", "draft_due": "2027-01-04"}]},
                  {"deliverable_items": [{"item": "1 Reel", "draft_done": True}]}, {"start_date": "2027-02-01"}, {"end_date": "2027-02-28"},
                  {"payment_status": "Invoiced"}, {"payment_status": "Paid"}, {"_payments": [{"amount": 100}]},
                  {"_reels": [{"id": "1"}]}, {"fixed": True}, {"last_message_date": None}, {"status": "In progress"}):
        assert classify({**old, **going}, today) == "accepted", going
    assert classify({**old, "status": "Completed"}, today) == "past"
    assert classify({**old, "status": "Contract sent"}, today) == "quiet"

    out = build_site([old], None, tmp_path, today=today)
    p1, p2 = (tmp_path / "index.html").read_text(), (tmp_path / "unanswered.html").read_text()
    assert out["quiet"] == 1 and out["accepted"] == 0 and ">Fadedbrand<" not in p1 and out["_summary"]["owed"] == 0
    assert 'data-section="quiet"' in p2[p2.rindex("<tr", 0, p2.index(">Fadedbrand<")):p2.index(">Fadedbrand<")]
    d = json.loads(re.search(r'id="deal-json">(.*?)</script>', p2, re.S).group(1))["F-0"]
    assert d["next"] == "Went quiet: you agreed on Oct 1, 2026, but there has been no email since Oct 3, 2026 and there is no due date. Ask about the contract"
    assert d["editable"]  # setting it to In progress brings it back
    build_site([old], None, tmp_path, today=today, edits={"deals": {"F-0": {"status": "In progress"}}})
    assert ">Fadedbrand<" in (tmp_path / "index.html").read_text()


def test_a_reel_or_payment_can_still_be_linked_to_a_quiet_agreed_deal(tmp_path):
    from tracker.site import build_site

    old = {"thread_id": "F", "brand_name": "Fadedbrand", "status": "Agreed", "creator_accepted": "Accepted", "accepted_date": "2026-10-01",
           "compensation_amount": 900, "i_replied": True, "last_message_date": "2026-10-03", "deliverable_items": [{"item": "1 Reel"}]}
    waiting = {"thread_id": "W", "brand_name": "Waitingbrand", "status": "Negotiating", "creator_accepted": "Counter-offered", "i_replied": True,
               "last_from_me": True, "last_message_date": "2026-10-03"}
    data = lambda name: json.loads(re.search(rf'id="{name}-data">(.*?)</script>', (tmp_path / "index.html").read_text(), re.S).group(1))
    counts = lambda **edits: build_site([old, waiting], None, tmp_path, today="2026-12-24", edits=edits, reels=[_reel(9, "2026-12-23", "Ad @fadedbrand")])

    assert counts()["quiet"] == 2
    assert [(g, [o["id"] for o in deals]) for g, deals in data("pay")["groups"]] == [("Active", []), ("Completed", []), ("Went quiet", ["F-0"])]
    assert [(x["id"], x["deal"]) for x in data("reel")["suggest"]] == [("10009", "F-0")] and list(data("reel")["brands"]) == ["F-0"]
    n = counts(reels={"10009": {"ad": True, "deal": "F-0", "date": "2026-12-23", "title": "t"}})
    assert (n["past"], n["quiet"]) == (1, 1) and "10009" in data("reel")["links"]
    n = counts(payments=[{"id": "p1", "deal": "F-0", "amount": 450, "date": "2026-12-20"}])
    assert (n["accepted"], n["quiet"]) == (1, 1)


def test_ads_file_holds_only_ids_and_brands(tmp_path, monkeypatch):
    from tracker import main as m, reels as ig, vault
    assert ig.ads_file({"_unreadable": True}) is None and ig.ads_file({"deals": {}}) is None
    monkeypatch.setattr(vault, "ITERATIONS", 1000)
    monkeypatch.setattr(m, "ROOT", tmp_path)
    monkeypatch.setattr(ig, "fetch_reels", lambda: [_reel(1, "2026-12-20", "x")])
    (tmp_path / "docs").mkdir(); (tmp_path / "docs" / "style.css").write_text("")
    text = vault.seal_json({"deals": {}, "reels": {"10001": {"ad": True, "deal": "SECRET-0", "brand": "AXIS-Y", "title": "t"},
                                                   "10002": {"ad": False}, "bad id": {"ad": True}}}, vault.page_key("pw"))
    m.rebuild_site({}, Store(state={"partnerships": {}}), "pw", text)
    ads = json.loads((tmp_path / "docs" / "ads.json").read_text())
    assert ads == {"ads": {"10001": "AXIS-Y"}, "not_ads": ["10002"]}
    # edits that can't be read never wipe it
    m.rebuild_site({}, Store(state={"partnerships": {}}), "other", text)
    assert json.loads((tmp_path / "docs" / "ads.json").read_text()) == ads
    # hourly: a new reel triggers a rebuild, unreadable reels don't
    m.rebuild_site({}, Store(state={"partnerships": {}}), "pw", text)
    called = []
    monkeypatch.setattr(m, "load_edits_text", lambda s: text)
    monkeypatch.setattr(m, "rebuild_site", lambda *a, **k: called.append(1))
    m.rebuild_from_edits({}, None, "pw", only_if_changed=True)
    monkeypatch.setattr(ig, "fetch_reels", lambda: None)
    m.rebuild_from_edits({}, None, "pw", only_if_changed=True)
    assert not called
    monkeypatch.setattr(ig, "fetch_reels", lambda: [_reel(1, "2026-12-20", "x"), _reel(2, "2026-12-21", "y")])
    m.rebuild_from_edits({}, None, "pw", only_if_changed=True)
    assert called


def test_failed_sync_waits_before_trying_again():
    from datetime import datetime, timedelta, timezone
    from tracker.gate import should_run
    now = datetime(2026, 12, 22, 18, 0, tzinfo=timezone.utc)  # 1 PM in New York
    last = now - timedelta(hours=24)
    assert should_run(now, last)[0]
    assert not should_run(now, last, now - timedelta(hours=1))[0]      # just failed
    assert should_run(now, last, now - timedelta(hours=4))[0]          # try again
    assert should_run(now, last, last - timedelta(hours=1))[0]         # an old failure, fixed since


def test_edits_changed_prints_for_the_workflow(monkeypatch, capsys):
    from tracker import main as m
    monkeypatch.setattr(m, "load_edits_text", lambda s: "x")
    for new in (True, False):
        monkeypatch.setattr(m, "anything_new", lambda t: new)
        assert m.main(["--edits-changed"]) == 0
        assert capsys.readouterr().out.strip() == ("run=yes" if new else "run=no")
