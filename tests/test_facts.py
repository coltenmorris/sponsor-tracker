"""The free check behind Claude's notes: no amount, date, percentage or length of time may go missing."""
from tracker.facts import facts, missed


def test_facts_are_found_however_they_are_written():
    assert facts("We pay $1,000 plus 10% for 2 Reels, draft Dec 12-13, live 30 days, net 45.") == {
        ("amount", 1000.0), ("percent", 10.0), ("count", (2, "reel")), ("date", (12, 12)), ("date", (12, 13)),
        ("period", (30, "day")), ("period", (45, "day"))}
    same = [("1.5k USD", "$1,500"), ("USD 1,500", "US$1500.00"), ("₩300,000", "300,000 KRW"), ("13 December", "2026-12-13"),
            ("12/13", "December 13th"), ("12월 13일", "Dec 13"), ("one Instagram Reel", "1x Reel"), ("three stories", "3 Stories"),
            ("30-60 second video", "30s to 60s"), ("two weeks", "2-week"), ("ten percent", "10 %")]
    for a, b in same:
        assert facts(a) == facts(b) and facts(a), (a, b)
    assert facts("Call +1 503 555 0102 or see https://nike.com/2026/12/13?x=30%25") == set()
    assert facts("Thanks, talk soon!") == set()


def test_a_sentence_whose_fact_the_note_leaves_out_is_kept_word_for_word():
    email = "Hi!\nWe can offer $800 for 1 Reel. Please post by Jan 9. Your followers get 15% off with the code."
    assert missed(email, "Offers $800 for one Reel, live by 2027-01-09.") == ["Your followers get 15% off with the code."]
    assert missed(email, "Offers $800 for one Reel by 2027-01-09, and 15% off for followers.") == []
    assert missed(email, "", known={("amount", 800.0), ("count", (1, "reel")), ("date", (1, 9)), ("percent", 15.0)}) == []


def test_missed_sentences_are_few_and_short():
    many = "\n".join(f"Tier {i} pays ${i}00 a month." for i in range(1, 9))
    assert missed(many, "") == [f"Tier {i} pays ${i}00 a month." for i in range(1, 4)]
    long = "word " * 80 + "we pay $450 on delivery " + "word " * 80
    (only,) = missed(long, "")
    assert "we pay $450 on delivery" in only and len(only) <= 210 and only.startswith("...") and only.endswith("...")
