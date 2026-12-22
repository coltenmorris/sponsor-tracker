"""What Claude gets to read: everything an email says, once, without the junk."""
import base64

import pytest

from tests.test_tracker import ME, msgs, raw_msg

JEN = "Jen <jen@nike.com>"


# ---------------------------------------------------------------- junk
def test_invisible_padding_is_removed():
    m = msgs(raw_msg("1", "t", JEN, "Hi\u200b there" + "\u034f \u00ad\u200c " * 200 + "\nBudget: $500"))[0]
    assert m.body == "Hi there\nBudget: $500"


def test_long_links_are_shortened_to_what_they_say():
    m = msgs(raw_msg("1", "t", JEN, "Product: https://www.nike.com/shoes/air-max?utm_source=x&id=" + "9" * 300
                     + "\nUnsubscribe https://click.mail.com/f/" + "aB3" * 100))[0]
    assert m.body == "Product: [link: nike.com/shoes/air-max]\nUnsubscribe [link: click.mail.com/f]"
    assert m.link_domains == ["click.mail.com", "nike.com"]  # the sender check still sees every site


def test_signature_is_read_once_per_sender():
    sig = "\n\nJen Park\nBrand Partnerships, Nike\n+1 503 555 0100\nThis email is confidential and meant only for its recipient."
    a, b, c = msgs(raw_msg("1", "t", JEN, "We would love a Reel." + sig),
                   raw_msg("2", "t", ME, "Sounds good, what is the budget?", ts=1_700_000_001_000),
                   raw_msg("3", "t", JEN, "The budget is $800." + sig, ts=1_700_000_002_000))
    assert "503 555 0100" in a.body
    assert c.body == "The budget is $800."


def test_a_sentence_repeated_inside_an_email_is_kept():
    a, b = msgs(raw_msg("1", "t", JEN, "The post must go live by December 20.\nThanks"),
                raw_msg("2", "t", JEN, "One reminder.\nThe post must go live by December 20.\nCan you confirm that date?",
                        ts=1_700_000_001_000))
    assert b.body.splitlines() == ["One reminder.", "The post must go live by December 20.", "Can you confirm that date?"]


def test_an_email_that_only_repeats_itself_is_not_emptied():
    text = "Following up on our Nike partnership offer.\nWe would pay $500 for one Reel."
    a, b = msgs(raw_msg("1", "t", JEN, text), raw_msg("2", "t", JEN, text, ts=1_700_000_001_000))
    assert b.body == text


# ---------------------------------------------------------------- details that used to be lost
def test_table_cells_are_kept_apart():
    m = msgs(raw_msg("1", "t", JEN, "<table><tr><td>Rate</td><td>$500</td><td>12/20</td></tr></table>", html=True))[0]
    assert m.body == "Rate | $500 | 12/20"


def test_answers_typed_inside_the_quoted_email_are_kept():
    ask = "Hi! A few questions:\nCan you do 30 days of usage?\nCan you post by December 20?\nBest, Jen"
    reply = ("Answers below.\n\nOn Mon, Nov 30, 2026 at 9:00 AM Jen <jen@nike.com> wrote:\n"
             "> Hi! A few questions:\n> Can you do 30 days of usage?\nYes\n> Can you post by December 20?\n"
             "No, January 5 works for me.\n> Best, Jen\n")
    m = msgs(raw_msg("1", "t", JEN, ask), raw_msg("2", "t", ME, reply, ts=1_700_000_001_000))[1]
    assert m.body.startswith("Answers below.")
    assert '"Can you do 30 days of usage?" Yes' in m.body
    assert '"Can you post by December 20?" No, January 5 works for me.' in m.body
    assert "A few questions" not in m.body  # the rest of the quoted email is not sent twice


def test_a_wrapped_quoted_line_is_not_taken_for_an_answer():
    ask = "We would love to have you join the launch of our new barrier serum in January, and the budget is $500"
    reply = ("Sounds good!\n\nOn Mon, Nov 30, 2026 at 9:00 AM Jen <jen@nike.com> wrote:\n"
             "> We would love to have you join the launch of our new barrier serum in January, and the budget is\n$500\n")
    m = msgs(raw_msg("1", "t", JEN, ask), raw_msg("2", "t", ME, reply, ts=1_700_000_001_000))[1]
    assert m.body == "Sounds good!"


def test_a_quoted_email_that_is_not_in_the_thread_is_kept():
    body = ("Passing this along.\n\nFrom: Kai <kai@nike.com>\nSent: Monday, November 30, 2026 9:00 AM\nTo: Jen\n"
            "Subject: Winter campaign\n\nWe can pay $900 for one Reel.\nThe draft is due January 8.\n")
    m = msgs(raw_msg("1", "t", JEN, body))[0]
    assert "We can pay $900 for one Reel." in m.body and "The draft is due January 8." in m.body
    assert "Quoted" in m.body  # marked as an older email, not as new words from the sender


def test_a_normal_reply_does_not_repeat_the_email_it_answers():
    ask = "Hi! We can pay $900 for one Reel.\nThe draft is due January 8.\nThanks, Jen"
    quoted_html = "<p>Works for me!</p><p>On Mon, Nov 30, 2026 at 9:00 AM Jen wrote:</p><p>Hi! We can pay $900 for one Reel.</p>" \
                  "<p>The draft is due January 8.</p><p>Thanks, Jen</p>"
    m = msgs(raw_msg("1", "t", JEN, ask), raw_msg("2", "t", ME, quoted_html, ts=1_700_000_001_000, html=True))[1]
    assert m.body == "Works for me!"


def test_links_to_briefs_and_contracts_are_kept_with_their_names():
    html = ('<p>Here is the <a href="https://docs.google.com/document/d/1AbC/edit?usp=sharing">Creative brief</a> and the '
            '<a href="https://nam02.safelinks.protection.outlook.com/?url=https%3A%2F%2Fapp.docusign.com%2Fsign%2F77&data=x">contract</a>, '
            'or see <a href="https://nike.com/sale">our sale</a>.</p>')
    m = msgs(raw_msg("1", "t", JEN, html, html=True))[0]
    assert m.docs == [{"label": "Creative brief", "url": "https://docs.google.com/document/d/1AbC/edit?usp=sharing"},
                      {"label": "contract", "url": "https://app.docusign.com/sign/77"}]


# ---------------------------------------------------------------- quoted emails, whatever the mail program
ASK = ("Hello Winter,\nWe are excited to share the launch of our new Barrier Cream with your followers this winter.\n"
       "We can offer $1,000 for one Reel, and the usage rights we need are 30 days on our own channels.\n"
       "The draft is due December 13 and the post goes live December 17, with the link in your bio for a week.\n"
       "Warm regards,\nMina")
HEADERS = {
    "korean gmail": "2026년 12월 10일 (목) 오후 11:37, Mina <mina@knock.kr>님이 작성:",
    "outlook for mac": "From: Mina <mina@knock.kr>\nDate: Thursday, December 10, 2026 at 11:37 PM\nTo: Winter\nSubject: Collab?",
    "wrapped gmail": "On Thu, Dec 10, 2026 at 11:37 PM Mina from the KNOCK global team <mina@knock.kr>\nwrote:",
    "naver": "-----Original Message-----\nFrom: \"Mina\"<mina@knock.kr>\nTo: <winter@gmail.com>;\nCc:\n"
             "Sent: 2026-12-10 (목) 23:37:29 (GMT+09:00)\nSubject: Collab?",
    "spanish": "El jue, 10 dic 2026 a las 23:37, Mina (<mina@knock.kr>) escribió:",
    "nothing": "",
}


@pytest.mark.parametrize("kind", HEADERS)
@pytest.mark.parametrize("mark", ["", "> "])
def test_quoted_emails_are_not_sent_again(kind, mark):
    quoted = "\n".join(mark + ln for ln in ASK.splitlines())
    reply = f"Hi Mina! That works for me.\n\n{HEADERS[kind]}\n\n{quoted}\n"
    m = msgs(raw_msg("1", "t", "Mina <mina@knock.kr>", ASK), raw_msg("2", "t", ME, reply, ts=1_700_000_001_000))[1]
    if kind == "nothing" and not mark:  # nothing says it is a quote, so Claude is told what was left out
        assert m.body.startswith("Hi Mina! That works for me.\n\n[Repeats 6 lines of an earlier email")
        assert "Reel" not in m.body
    else:
        assert m.body == "Hi Mina! That works for me."


def test_a_link_named_here_is_called_what_it_is():
    from tracker.links import documents

    url = "https://docs.google.com/spreadsheets/d/9/edit"
    for name in ("here", "Click here", "this link", "LINK", "", url):
        assert documents([(url, name)]) == [{"label": "Google Sheet", "url": url}], name
    assert documents([(url, "Shade list")])[0]["label"] == "Shade list"


def test_terms_copied_into_a_yes_are_kept():
    ask = "Here is the plan:\n1 Instagram Reel\nFee: $1,000\nDraft: December 13\nLive: December 17\nLet me know!"
    yes = "Hi Mina, I agree to this:\n1 Instagram Reel\nFee: $1,000\nDraft: December 13\nLive: December 17"
    m = msgs(raw_msg("1", "t", "Mina <mina@knock.kr>", ask), raw_msg("2", "t", ME, yes, ts=1_700_000_001_000))[1]
    assert m.body == yes


def test_a_changed_number_in_a_quoted_email_is_not_missed():
    ask = "Terms for the January campaign are below.\nThe fee is $1,000 for one Reel with 30 days of usage.\nThanks, Mina"
    edited = ("My changes are below.\n\nOn Thu, Dec 10, 2026 at 11:37 PM Mina <mina@knock.kr> wrote:\n"
              "Terms for the January campaign are below.\nThe fee is $1,400 for one Reel with 30 days of usage.\nThanks, Mina")
    m = msgs(raw_msg("1", "t", "Mina <mina@knock.kr>", ask), raw_msg("2", "t", ME, edited, ts=1_700_000_001_000))[1]
    assert "The fee is $1,400 for one Reel with 30 days of usage." in m.body


def test_a_brief_written_as_a_list_is_not_taken_for_a_quote():
    brief = "Campaign details:\nContact: sarah@nike.com\nBudget: $900\nPost time: December 20 at 18:00\nHashtag: #airmax"
    m = msgs(raw_msg("1", "t", JEN, "Hello, would you like to work with us?"),
             raw_msg("2", "t", JEN, brief, ts=1_700_000_001_000))[1]
    assert m.body == brief


def test_a_long_thread_is_not_sent_over_and_over():
    raws, history = [], ""
    for i in range(12):
        new = f"Update number {i}: the shoot for product {i} is on day {i + 3} and the fee is ${500 + i}."
        raws.append(raw_msg(f"m{i}", "t", ME if i % 2 else "Mina <mina@knock.kr>",
                            new + (f"\n\nFrom: Mina <mina@knock.kr>\nDate: day {i}\nSubject: Re: Collab\n\n{history}" if i else ""),
                            ts=1_700_000_000_000 + i * 1000))
        history = new + "\n\n" + history
    got = msgs(*raws)
    assert [m.body.splitlines()[0][:16] for m in got] == [f"Update number {i}:"[:16] for i in range(12)]
    assert sum(len(m.body) for m in got) < 1.05 * sum(len(f"Update number {i}: the shoot for product {i} is on day "
                                                           f"{i + 3} and the fee is ${500 + i}.") for i in range(12))


# ---------------------------------------------------------------- what real threads taught us
def _reply(first: str, second: str, me: bool = True):
    return msgs(raw_msg("1", "t", JEN, first), raw_msg("2", "t", ME if me else JEN, second, ts=1_700_000_001_000))[1].body


OUTLOOK = "\n________________________________\nFrom: Jen <jen@nike.com>\nSent: Monday, November 30, 2026 9:00 AM\nTo: me@gmail.com\nSubject: Collab\n\n"


def test_bullets_dashes_and_links_do_not_break_up_a_quoted_email():
    ask = ("Hi! Here is the offer.\n*\nOne Reel for $500, posted by December 20.\n--\nSome videos we like:\n"
           "https://www.tiktok.com/@nike/video/7312345678901234567\nhttps://www.instagram.com/reel/Cabc123/\n•\nLet me know, Jen")
    assert _reply(ask, "Sounds good, $500 works." + OUTLOOK + ask) == "Sounds good, $500 works."


def test_a_new_link_typed_inside_a_quoted_email_is_kept():
    ask = "Could you send us the finished video?\nWe also need your address for the product.\nThanks, Jen"
    quote = ask.replace("video?\n", "video?\nhttps://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUvWxYz\n")
    assert '"Could you send us the finished video?" [link: drive.google.com/file/d]' in _reply(ask, "Hi Jen!" + OUTLOOK + quote)


def test_short_answers_typed_with_the_quote_marks_are_kept():
    ask = "A few questions:\nCan you do 30 days of usage?\nIs the 20th fine for the post?\nBest, Jen"
    quote = "\n".join("> " + s for s in ask.replace("usage?", "usage?\nYes, fine").replace("post?", "post?\nApproved!").split("\n"))
    body = _reply(ask, "See below\n\nOn Mon, Nov 30, 2026 at 9:00 AM Jen <jen@nike.com> wrote:\n" + quote)
    assert '"Can you do 30 days of usage?" Yes, fine' in body and '"Is the 20th fine for the post?" Approved!' in body


def test_the_rest_of_a_quoted_email_is_not_repeated_after_an_answer():
    ask = "We can pay $500 for the Reel.\nIs that fine for you?\nWe would post it on December 20.\nBest regards, Jen Park"
    quote = ask.replace("fine for you?", "fine for you?\nYes, that is perfect!")
    assert _reply(ask, "Hi Jen!" + OUTLOOK + quote) == 'Hi Jen!\n\n"Is that fine for you?" Yes, that is perfect!'


def test_a_repeated_yes_below_a_quoted_email_is_kept():
    a, b, c = msgs(raw_msg("1", "t", ME, "That works for me!"),
                   raw_msg("2", "t", JEN, "Could we move the post to December 20 instead?", ts=1_700_000_001_000),
                   raw_msg("3", "t", ME, OUTLOOK.strip("\n") + "\n\nCould we move the post to December 20 instead?\n\nThat works for me!",
                           ts=1_700_000_002_000))
    assert "That works for me!" in c.body


def test_a_details_list_above_a_usual_signature_is_kept():
    sig = "\n\nJen Park\nBrand Partnerships, Nike\n+1 503 555 0100\nThis email is confidential and meant only for its recipient."
    details = "Budget: $750\nCall: December 14 at 10:30\nPost: December 20"
    assert _reply("We would love a Reel." + sig, details + sig, me=False) == details


def test_quote_header_with_blank_lines_between_its_fields():
    ask = "We can pay $500 for the Reel.\nWe would post it on December 20.\nBest regards, Jen Park"
    head = "\n\n------------------\n\nSender: Jen <jen@nike.com>\n\nSent Time: 2026-11-30 09:00:12\n\nSubject: Collab\n\n"
    assert _reply(ask, "Sounds good!" + head + ask) == "Sounds good!"


def test_an_email_with_nothing_but_a_quote_says_so():
    ask = "We can pay $500 for the Reel.\nWe would post it on December 20.\nBest regards, Jen Park"
    assert _reply(ask, OUTLOOK.strip("\n") + "\n\n" + ask) == "[Only quotes earlier emails]"


def test_a_yes_typed_where_an_older_quoted_email_also_began_with_yes():
    sig = "\nJen Park\nBrand Partnerships, Nike\nThis email is confidential and meant only for its recipient."
    q = lambda t: "\n\nOn Mon, Nov 30, 2026 at 9:00 AM Someone <x@y.com> wrote:\n" + "\n".join("> " + s for s in t.split("\n"))
    one = "Sounds good to me\nI can film on Friday, the light is best then."
    two = "Great, we will send the product today." + sig + q(one)
    three = "Could you add two Stories for $200?" + sig + q(two)
    last = msgs(raw_msg("1", "t", ME, one), raw_msg("2", "t", JEN, two, ts=1_700_000_001_000),
                raw_msg("3", "t", JEN, three, ts=1_700_000_002_000),
                raw_msg("4", "t", ME, OUTLOOK.strip("\n") + "\n\nCould you add two Stories for $200?" + sig + "\n\nSounds good to me",
                        ts=1_700_000_003_000))[-1]
    assert "Sounds good to me" in last.body


# ---------------------------------------------------------------- how emails are laid out for Claude
def _thread(*raws):
    from tracker.emailparse import parse_thread
    return parse_thread({"messages": list(raws)})


def test_emails_are_laid_out_with_only_what_matters():
    from tracker.emailparse import render_thread_for_llm

    one = raw_msg("AbC123", "t", JEN, "Hi! $500 for a Reel?", subject="Collab?")
    two = raw_msg("m2", "t", ME, "Yes please", subject="Re: Collab?", ts=1_700_000_001_000)
    three = raw_msg("m3", "t", JEN, '<p>Sign <a href="https://docusign.com/x">here</a></p>', subject="Contract", html=True,
                    reply_to="legal@nike.com", ts=1_700_000_002_000)
    text = render_thread_for_llm(_thread(one, two, three), ME)
    assert text.startswith("--- Email #1 of 3 | Mon 2026-11-30 | From: Jen <jen@nike.com>\nSubject: Collab?\n\nHi! $500 for a Reel?")
    assert "--- Email #2 of 3 | Mon 2026-11-30 | From: ME\n\nYes please" in text  # same subject: not said again
    assert "--- Email #3 of 3" in text and "Subject: Contract\nReply-To: legal@nike.com\nLinks to: docusign.com\n\nSign here" in text
    assert text.count("Reply-To") == 1 and text.count("Links to") == 1 and "AbC123" not in text and "(none)" not in text


def test_only_the_newest_emails_keep_their_numbers():
    from tracker.emailparse import render_thread_for_llm

    m = _thread(*[raw_msg(f"m{i}", "t", ME if i % 2 else JEN, f"Text {i}", ts=1_700_000_000_000 + i) for i in range(5)])
    text = render_thread_for_llm(m, ME, start=3)
    assert "Email #4 of 5" in text and "Email #5 of 5" in text and "Text 2" not in text


def test_files_that_were_not_read_are_named_but_signature_pictures_are_not():
    from tracker.emailparse import render_thread_for_llm

    raw = raw_msg("1", "t", ME, "Here is the draft")
    raw["payload"] = {"mimeType": "multipart/mixed", "headers": raw["payload"]["headers"], "parts": [
        {"mimeType": "text/plain", "body": {"data": raw["payload"]["body"]["data"]}},
        *[{"mimeType": "x/y", "filename": f, "body": {"attachmentId": "a", "size": 9}} for f in ("draft_v1.mp4", "image001.png", "brief.pdf")]]}
    m = _thread(raw)
    m[0].attachment_text = "[Attached file: brief.pdf]\nPost by Jan 9\n[End of attached file]"
    text = render_thread_for_llm(m, ME)
    assert "Files not shown: draft_v1.mp4\n" in text and "Post by Jan 9" in text


def test_parts_of_a_long_thread_stay_under_the_cheap_price_limit():
    from tracker.emailparse import thread_chunks, tokens

    m = _thread(*[raw_msg(f"m{i}", "t", ME if i % 2 else JEN, " ".join(f"촬영 일정 {i}.{j} 확인 부탁드립니다." for j in range(400)),
                          ts=1_700_000_000_000 + i) for i in range(12)])
    parts = thread_chunks(m, ME, max_tokens=30_000)
    assert len(parts) > 1 and all(tokens(p) <= 31_000 for p in parts) and "Email #12 of 12" in parts[-1]
    assert tokens("가" * 100) > 2 * tokens("a" * 100)  # Korean takes more tokens per letter


# ---------------------------------------------------------------- attached files
def _file(name, data, mid="1"):
    return {"filename": name, "mime": "", "size": len(data), "attachment_id": None, "data": base64.urlsafe_b64encode(data).decode()}


def test_a_long_contract_is_read_to_the_end():
    from tracker.attachments import read_attachments

    text = "Contract. " + "Terms and conditions apply here. " * 850 + "Payment of $1,200 within 45 days."
    m = _thread(raw_msg("1", "t", JEN, "Contract attached"))
    m[0].attachments = [_file("contract.txt", text.encode())]
    assert len(text) > 26_000 and read_attachments(m, None) == 1
    assert "$1,200 within 45 days" in m[0].attachment_text


def test_the_public_log_never_names_a_file(caplog):
    from tracker.attachments import read_attachments

    m = _thread(raw_msg("1", "t", JEN, "Contract attached"))
    m[0].attachments = [_file("Nike x Me contract.pdf", b"not a pdf"), {**_file("Nike brief.pdf", b""), "data": None, "attachment_id": "a1"}]

    def fetch(mid, aid):
        raise OSError("no")
    assert read_attachments(m, fetch) == 0
    assert len(caplog.records) == 2 and "Nike" not in caplog.text and "brief" not in caplog.text
