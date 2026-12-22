"""Who really sent an email, and when a pitch gets a warning."""
import pytest

from tracker.emailparse import parse_thread
from tracker.main import load_config, run
from tracker.payments import scam_flag
from tracker.store import Store
from tracker.verify import recheck, recheck_all, signs, verify_sender

from .test_tracker import CFG, ME, FakeExtractor, FakeGmail, raw_msg

PLATFORMS = set(load_config()["platform_domains"])
PASS = "mx.google.com; dkim=pass header.i=@{0} header.s=s1; spf=pass (google.com: ok) smtp.mailfrom=a@{0}; dmarc=pass (p=REJECT) header.from={0}"
FORGED = "mx.google.com; dkim=none; spf=softfail (google.com: no) smtp.mailfrom=x@{0}; dmarc=fail (p=NONE) header.from={0}"


def check(sender, official="nike.com", brand="Nike", source="known", auth=PASS, flags=(), more=(), **k):
    dom = sender.rsplit("@", 1)[-1].strip("<> ")
    reply_to, accepted = k.pop("reply_to", None), k.pop("accepted", False)
    msgs = parse_thread({"messages": [raw_msg("1", "t", sender, "hi", reply_to=reply_to, auth=auth.format(dom)), *more]})
    v = verify_sender(msgs, brand, official, source, k.pop("agency", None), list(flags), PLATFORMS, check_dns=False, **k)
    if accepted:
        rec = {"brand_name": brand, "official_domain": official, "official_domain_source": source, "red_flags": list(flags)}
        v.__dict__.update(recheck({**rec, "deals": [{"creator_accepted": "Accepted"}], "verification": v.as_dict()}, PLATFORMS))
    return v


def flag(v, **rec):
    f = scam_flag({"verification": v.as_dict(), **rec})
    return f and f[0]


# ------------------------------------------------------- an address that was made up
def test_a_faked_brand_address_is_a_possible_scam():
    v = check("Jen <jen@nike.com>", auth=FORGED)
    assert flag(v) == "Possible scam" and "nike.com" in v.reasons[0] and "Gmail" in v.reasons[0]
    assert flag(check("Jen <jen@nike.com>", auth="mx.google.com; spf=fail; dkim=fail")) == "Possible scam"  # no DMARC rule to break
    assert flag(check("Jen <jen@nike.com>")) is None


def test_a_small_brand_that_fails_the_check_is_only_to_be_checked():
    auth = "mx.google.com; dkim=pass header.i=@mailtool.com; spf=none; dmarc=fail header.from=smallglow.com"  # often just badly set up
    assert flag(check("a@smallglow.com", "smallglow.com", "Small Glow", "email_only", auth)) == "Check sender"


def test_only_gmails_own_result_counts():
    m = raw_msg("1", "t", "Jen <jen@nike.com>", "hi", auth=FORGED.format("nike.com"))
    m["payload"]["headers"] += [{"name": "Authentication-Results", "value": PASS.format("nike.com")},  # these came with the email
                                {"name": "ARC-Authentication-Results", "value": "i=1; " + PASS.format("nike.com")}]
    v = verify_sender(parse_thread({"messages": [m]}), "Nike", "nike.com", "known", None, [], PLATFORMS, check_dns=False)
    assert flag(v) == "Possible scam"
    other = raw_msg("1", "t", "Jen <jen@nike.com>", "hi", auth="mail.nike.com; dkim=pass header.i=@nike.com; dmarc=pass")
    assert parse_thread({"messages": [other]})[0].auth_results == ""


@pytest.mark.parametrize("trick", ['"a; dmarc=pass"@evil.com', '"x dmarc=pass y"@evil.com', "dmarc=pass@evil.com"])
def test_words_inside_the_senders_address_do_not_pass_the_check(trick):
    assert flag(check("Jen <jen@nike.com>", auth=f"mx.google.com; spf=pass smtp.mailfrom={trick}; dkim=none; dmarc=fail header.from=nike.com")) == "Possible scam"


def test_a_forwarded_email_with_a_valid_signature_is_fine():
    v = check("Jen <jen@nike.com>", auth="mx.google.com; dkim=pass header.i=news@nike.com; spf=fail smtp.mailfrom=x@forwarder.net; dmarc=pass header.from=nike.com")
    assert v.score == 95 and v.label == "Verified"


# ------------------------------------------------------- addresses that only look like the brand's
def test_a_lookalike_is_never_taken_for_an_agency():
    v = check("Nike Team <hi@nike.us>", agency="nike.us")
    assert flag(v) == "Check sender" and "nike.us" in v.reasons[0] and "nike.com" in v.reasons[0]
    assert flag(check("KV2 <hi@kv2-collaborators.com>", "drinkkv2.com", "KV2", agency="kv2-collaborators.com")) == "Check sender"


def test_a_lookalike_that_cannot_get_mail_is_a_possible_scam(monkeypatch):
    monkeypatch.setattr("tracker.verify.has_mx", lambda d: False)
    m = parse_thread({"messages": [raw_msg("1", "t", "Veltrise <mary@veltrise.us>", "hi", auth=PASS.format("veltrise.us"))]})
    v = verify_sender(m, "Veltrise", "veltrise.com", "known", "veltrise.us", [], PLATFORMS)
    assert flag(v) == "Possible scam" and any("mail server" in r for r in v.reasons)


def test_mail_servers_are_looked_up_for_the_whole_address_first(monkeypatch):
    asked = []
    monkeypatch.setattr("tracker.verify.has_mx", lambda d: asked.append(d) or d == "global.sorelleglobal.com")
    m = parse_thread({"messages": [raw_msg("1", "t", "Sorelle <a@global.sorelleglobal.com>", "hi")]})
    v = verify_sender(m, "Sorelle", "sorelle.com", "known", None, [], PLATFORMS)
    assert asked == ["global.sorelleglobal.com"] and not any("mail server" in r for r in v.reasons)


@pytest.mark.parametrize("dom, official, brand", [("mstulllyswim.com", "mstully.com", "Ms Tully"), ("nlke.com", "nike.com", "Nike"),
                                                  ("duchessmoly.com", "duchessmolly.com", "Duchess Molly")])
def test_a_misspelled_brand_address_is_a_possible_scam(dom, official, brand):
    assert flag(check(f"{brand} <hi@{dom}>", official, brand)) == "Possible scam"


@pytest.mark.parametrize("dom, official, brand, agency", [
    ("vika.co.kr", "viva.com", "Viva", "vika.co.kr"),                         # one letter off, but an agency with its own name
    ("beautypr.com", "beautyofsilla.com", "Beauty of Silla", "beautypr.com"),  # shares only an everyday word
    ("bluehoney.com", "shimmer.app", "Shimmer", None)])
def test_other_companies_are_not_called_lookalikes(dom, official, brand, agency):
    v = check(f"hi@{dom}", official, brand, agency=agency)
    assert flag(v) is None and not any("Lookalike" in r or "Misspelled" in r for r in v.reasons)


@pytest.mark.parametrize("dom, official, brand, source", [
    ("qt-cosmetics.co.kr", "qt-cosmetics.com", "QT Cosmetics", "known"),  # the same name with another ending
    ("doctormelina.co.kr", "doctormelinaglobal.com", "Dr. Melina", "known"),
    ("brightennbloomcollective.com", "brightennbloomco.com", "Brighten & Bloom Collective", "known")])
def test_a_longer_or_shorter_name_is_not_a_misspelled_one(dom, official, brand, source):
    v = check(f"hi@{dom}", official, brand, source)
    assert flag(v) == "Check sender" and "Lookalike" in v.reasons[0]


def test_an_agency_may_write_from_its_other_domain():
    v = check("Softglow PR <pr@softglowamerica.com>", "dewskin.com", "Dewskin", agency="softglow.ai", agency_name="Softglow PR Team")
    assert flag(v) is None and "agency" in v.reasons[0]
    v = check("Softglow <pr@softglowamerica.com>", "softglow.ai", "LUMIR", "email_only", agency="softglow.ai", agency_name="Softglow")
    assert flag(v) is None  # the agency's site was taken for the brand's


def test_a_well_known_brand_on_a_free_email_account_is_a_possible_scam():
    assert flag(check("Nike Partnerships <nikecollabs@gmail.com>")) == "Possible scam"  # gmail.com passing its own check proves nothing
    assert flag(check("Lia <lia@gmail.com>", "filmcam.app", "FilmCam", "email_only")) == "Check sender"


def test_an_unknown_brand_on_a_free_email_account_is_to_be_checked():
    assert flag(check("Vitae <vitae@gmail.com>", None, "vitae.fit", "unknown")) == "Check sender"
    assert flag(check("Vitae <hi@vitae.fit>", None, "vitae.fit", "unknown")) is None
    assert flag(check("Vitae <hi@vitae.fit>", None, "vitae.fit", "unknown", auth=FORGED)) == "Check sender"


def test_the_warning_names_only_what_speaks_against_the_sender():
    v = check("Lunea <hi@lunea.us>", "lunea.com", "Lunea", agency="lunea.us")
    assert scam_flag({"verification": v.as_dict()}) == ("Check sender", "info", "Lookalike address: lunea.us uses the brand's name but is not its site, lunea.com.")
    assert "Gmail confirmed that the email came from lunea.us." in v.reasons


def test_replies_to_the_agency_or_brand_itself_are_normal():
    k = dict(official="rodeoenergy.com", brand="Rodeo Energy", agency="talentco.agency", agency_name="Talent.co")
    same = check("hi@talentco.agency", **k).score
    assert check("hi@talentco.agency", reply_to="hi@talent.co", **k).score == same
    assert check("hi@talentco.agency", reply_to="hi@rodeoenergy.com", **k).score == same
    assert check("hi@talentco.agency", reply_to="hi@elsewhere.io", **k).score == same - 20


# ------------------------------------------------------- what the email asks for
REMARKS = ["Generic greeting suggests mass outreach", "No compensation amount stated", "Vague brand identity and no stated fee or contract",
           "Agency acting for brand; brand relationship unverified", "Sender domain softglow.ai does not match Dewskin's official domain",
           "Gift collaboration with no fee offered", "Representative asks for flat-fee; brand has offered no fee so far",
           "Brand asked creator for rate before offering pay", "Asks creator to set own package price before brand is disclosed",
           "Email claims the brand is paying to boost creator videos but offers no cash fee", "Offers upfront payment as incentive, unverified terms",
           "Requires unpaid pre-mission (2 videos) before any flat-fee eligibility", "Follow-up pressure about limited slots",
           "Requests shipping details via third-party form", "Asks for full home address and phone number upfront",
           "Contact pushed to WhatsApp", "Application via external Google Forms link", "Payment by wire transfer only",
           "Requires 2 videos per day, a heavy volume for pay not disclosed", "Ad code and 90-day usage rights requested with no pay stated",
           "Link domains (softglow.ai, forms.gle) do not match the sender address domain", "Subject tagged as paid collab with fee, but no fee amount stated"]
ASKS = ["Asks creator to pay a $50 shipping fee", "Creator must purchase product first and wait for PayPal reimbursement", "asks for fee",
        "Creator asked to pay $49/month platform fee to join", "Requires an upfront deposit", "Asks for a fee first", "Payment in crypto",
        "Pays with gift cards only", "Asks you to download and run a .exe file", "Asks to install software to view the brief",
        "Requests Instagram password", "Asks for a 2FA code", "Wants access to your Instagram account", "Requests a copy of your passport",
        "Promises upfront payment withdrawable on creator side, a common scam pattern", "Looks like a phishing attempt"]


@pytest.mark.parametrize("remark", REMARKS)
def test_a_remark_is_not_a_scam_sign(remark):
    assert signs([remark]) == []


@pytest.mark.parametrize("ask", ASKS)
def test_a_real_scam_sign_always_gets_a_warning(ask):
    assert flag(check("hi@agency.io", agency="agency.io", flags=[ask])) in ("Possible scam", "Check sender")
    assert flag(check("hi@who.io", None, "Glow", "unknown", flags=[ask])) == "Possible scam"  # the brand's site is not known
    v = check("Jen <jen@nike.com>", flags=[ask])
    assert flag(v) == "Check sender" and ask in v.reasons[0]  # even from the brand's own address


def test_remarks_do_not_change_the_score():
    k = dict(official="dewskin.com", brand="Dewskin", agency="agency.io")
    assert check("hi@agency.io", flags=REMARKS, **k).score == check("hi@agency.io", **k).score
    assert flag(check("hi@who.io", None, "Glow", "unknown", flags=REMARKS)) is None


def test_softer_signs_add_up_with_a_doubtful_address():
    high = ["Unusually high flat rate for the stated deliverable with no prior relationship"]
    assert flag(check("hi@agency.io", agency="agency.io", flags=high)) is None
    assert flag(check("Lunea <hi@lunea.us>", "lunea.com", "Lunea", agency="lunea.us", flags=high)) == "Possible scam"


def test_once_you_accepted_a_deal_only_a_request_for_money_or_passwords_warns():
    k = dict(official="doctormelinaglobal.com", brand="Dr. Melina", accepted=True)
    assert flag(check("Yuri <yuri@doctormelina.co.kr>", **k)) is None
    assert flag(check("a@sakuhada.com", "sakuhada.com", "SakuMi", "email_only", accepted=True,
                      flags=["Requests passport copy, bank certificate and bank details before brief and payment"])) is None
    assert flag(check("Yuri <yuri@doctormelina.co.kr>", flags=["Asks you to pay a customs fee first"], **k)) is not None


# ------------------------------------------------------- deals saved under the older rules
def old(score, label, *reasons, sender="hi@agency.io", official="nike.com", **rec):
    return {"brand_name": "Nike", "official_domain": official, "official_domain_source": "known", "red_flags": [], **rec,
            "verification": {"score": score, "label": label, "reasons": list(reasons), "sender": sender,
                             "sender_domain": sender.split("@")[1], "official_domain": official or ""}}


def test_saved_deals_get_the_new_rules_without_a_new_read():
    r = old(35, "Suspicious", "Content red flags (-30): Generic greeting; No pay stated; Agency, not the brand",
            "Sent by agency domain agency.io, not nike.com (+5). Confirm the agency actually represents the brand.",
            "Passed DMARC/DKIM authentication for the sender domain (+10).", agency_domain="agency.io",
            red_flags=["Generic greeting", "No pay stated", "Agency, not the brand"])
    assert recheck(r, PLATFORMS)["label"] == "Likely legit"
    r = old(60, "Likely legit", "Sender domain nike.com matches the brand's official domain (+35).",
            "Authentication failure (spf=fail, dkim=none, dmarc=fail) (-25).", sender="jen@nike.com")
    assert recheck(r, PLATFORMS)["label"] == "Likely scam"
    r = old(10, "Likely scam", "Sent by agency domain nike.us, not nike.com (+5). Confirm the agency actually represents the brand.",
            "Passed DMARC/DKIM authentication for the sender domain (+10).", "Display name claims the brand but the address is not on the brand domain (-10).",
            "nike.us has no mail (MX) records (-15).", sender="hi@nike.us", agency_domain="nike.us")
    v = recheck(r, PLATFORMS)
    assert v["label"] == "Likely scam" and any("mail server" in x for x in v["reasons"])
    r = old("NA", "NA (brand domain unknown)", "Could not determine the brand's official domain, so the sender cannot be matched.",
            "Content red flags (-10): Asks for a fee first", official=None, red_flags=["Asks for a fee first"])
    assert recheck(r, PLATFORMS)["label"] == "Likely scam"


def test_a_mail_server_looked_up_for_the_wrong_address_does_not_count():
    r = old(5, "Likely scam", "sorelleglobal.com has no mail (MX) records (-15).", sender="a@global.sorelleglobal.com", official="sorelle.com", brand_name="Sorelle")
    assert not any("mail server" in x for x in recheck(r, PLATFORMS)["reasons"])


def test_a_brand_you_worked_with_is_trusted_in_its_other_emails():
    deal = {"thread_id": "A", "brand_name": "Dr. Melina", "official_domain": "doctormelinaglobal.com", "official_domain_source": "known",
            "creator_accepted": "Accepted", "verification": {"score": 20, "label": "Suspicious", "reasons": [], "sender": "yuri@doctormelina.co.kr"}}
    new = {**deal, "thread_id": "B", "creator_accepted": "Not yet", "verification": {**deal["verification"], "sender": "mina@doctormelina.co.kr"}}
    gmail = {**new, "thread_id": "C", "verification": {**deal["verification"], "sender": "mina@gmail.com"}}
    paid_by_gmail = {**deal, "thread_id": "D", "verification": {**deal["verification"], "sender": "x@gmail.com"}}
    now = recheck_all([deal, new, gmail, paid_by_gmail], PLATFORMS)
    assert [scam_flag(r) and scam_flag(r)[0] for r in now[:3]] == [None, None, "Check sender"]  # anyone can have a Gmail address
    assert deal["verification"]["score"] == 20  # the saved deal itself stays as it was read


@pytest.mark.parametrize("case", range(6))
def test_checking_again_changes_nothing(case):
    later = raw_msg("2", "t", "x@elsewhere.kr", "hi", ts=1_700_000_100_000)
    k = [dict(sender="Jen <jen@nike.com>", auth=FORGED), dict(sender="Nike <n@nike.us>", agency="nike.us", reply_to="x@scam.io"),
         dict(sender="Nike <n@gmail.com>", flags=["Asks for a fee first", "Generic greeting"]), dict(sender="a@who.io", official=None, source="unknown", auth=FORGED),
         dict(sender="Nike <n@other.io>", more=[later]), dict(sender="a@grin.co", brand="Adidas", official="adidas.com")][case]
    v = check(**k).as_dict()
    rec = {"brand_name": k.get("brand", "Nike"), "official_domain": k.get("official", "nike.com"), "official_domain_source": k.get("source", "known"),
           "agency_domain": k.get("agency"), "red_flags": list(k.get("flags", ())), "verification": v}
    assert recheck(rec, PLATFORMS) == v and recheck({**rec, "verification": recheck(rec, PLATFORMS)}, PLATFORMS) == v


def test_a_result_without_an_address_is_left_alone():
    v = {"score": 10, "label": "Likely scam", "reasons": ["Bad domain"]}
    assert recheck({"verification": v}, PLATFORMS) == v and recheck({}, PLATFORMS) == {}


# ------------------------------------------------------- your own unsent emails
def test_a_draft_you_have_not_sent_is_not_read(tmp_path):
    draft = {**raw_msg("d1", "T1", ME, "Yes, I accept $800!", ts=1_700_000_100_000), "labelIds": ["DRAFT"]}
    offer = {**raw_msg("m1", "T1", "Jen <jen@nike.com>", "Nike partnership: $500 for 1 Reel?"), "labelIds": ["INBOX"]}
    gmail, claude, store = FakeGmail({"T1": [offer, draft]}), FakeExtractor(), Store(tmp_path)
    run(CFG, gmail, claude, store, check_dns=False)
    r = store.partnerships["T1"]
    assert r["i_replied"] is False and r["last_from_me"] is False and r["message_count"] == 1 and "-in:drafts" in gmail.last_query
    draft["id"] = "d2"  # Gmail gives a draft a new number each time it is edited
    run(CFG, gmail, claude, store, check_dns=False)
    assert claude.calls == 1
    gmail.threads["T1"] = [offer, {**draft, "id": "m2", "labelIds": ["SENT"]}]
    run(CFG, gmail, claude, store, check_dns=False)
    assert claude.calls == 2 and store.partnerships["T1"]["i_replied"] is True


def test_the_saved_table_lists_only_senders_with_a_warning():
    from tracker.store import _risky

    assert _risky({"verification": {"score": "NA", "label": "Suspicious"}}) and _risky({"verification": {"score": 10, "label": "Likely scam"}})
    assert not _risky({"verification": {"score": 85, "label": "Verified"}, "red_flags": ["Generic greeting"]})
