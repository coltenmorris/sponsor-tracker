"""Amounts, dates, percentages, lengths of time and content counts in an email.

Claude writes a note for every email. This finds the facts a note leaves out, so the sentence they
are in can be kept word for word. It costs nothing.
"""
from __future__ import annotations

import re

_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_WORDS = {w: str(n) for n, w in enumerate("one two three four five six seven eight nine ten".split(), 1)}
_UNITS = {"hr": "hour", "h": "hour", "sec": "second", "s": "second", "min": "minute", "wk": "week", "mo": "month", "yr": "year"}

_URL = re.compile(r"https?://\S+|\[link: [^\]]*\]")
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_TO = r"\s?(?:-|–|~|to|and|&)\s?"
_N = r"(\d[\d,]*(?:\.\d+)?)"
_AMOUNT = re.compile(rf"(?:[$€£₩¥]|\b(?:usd|eur|gbp|krw|jpy|cad|aud)\s?)\s?{_N}\s?(k\b)?|"
                     rf"(?<![\w.,]){_N}\s?(k\b)?\s?(?:usd|eur|gbp|krw|jpy|cad|aud|dollars?|euros?|won)\b", re.I)
_PERCENT = re.compile(r"(\d{1,3}(?:\.\d+)?)\s?(?:%|percent\b)", re.I)
_MONTH_DAY = re.compile(rf"\b{_MON}\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:{_TO}(\d{{1,2}})(?:st|nd|rd|th)?)?\b(?![:%])", re.I)
_DAY_MONTH = re.compile(rf"\b(?:(\d{{1,2}})(?:st|nd|rd|th)?{_TO})?(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON}(?![a-z])", re.I)
_ISO = re.compile(r"\b20\d\d-(\d\d)-(\d\d)\b")
_SLASH = re.compile(r"(?<![\d/.$-])(\d{1,2})/(\d{1,2})(?:/(?:20)?\d{2})?(?![\d/])")
_KOREAN = re.compile(r"(\d{1,2})\s?월\s?(\d{1,2})\s?일")
_PERIOD = re.compile(rf"(?<![\d$.,])(?:(\d{{1,3}})\s?(?:s|sec|seconds?|days?|weeks?)?{_TO})?(\d{{1,3}})[\s-]?"
                     r"(days?|weeks?|wks?|months?|mos?|years?|yrs?|hours?|hrs?|h|minutes?|mins?|seconds?|secs?|s)\b", re.I)
_NET = re.compile(r"\bnet[\s-]?(\d{1,3})\b", re.I)
_COUNT = re.compile(r"(?<![\d$.,/-])(\d{1,2})\s?x?\s+(?:[a-z]+[\s-]+){0,2}?"
                    r"(reel|stor(?:y|ies)|tiktok|post|video|photo|image|carousel|short)s?\b", re.I)


def facts(text: str) -> set[tuple]:
    """{("amount", 800.0), ("date", (12, 13)), ("period", (30, "day")), ...}, however they are written."""
    text = _URL.sub(" ", text or "")
    text = re.sub(r"\b(" + "|".join(_WORDS) + r")\b", lambda m: _WORDS[m.group(0).lower()], text, flags=re.I)
    out: set[tuple] = set()
    for a, k, b, k2 in _AMOUNT.findall(text):
        out.add(("amount", float((a or b).replace(",", "")) * (1000 if k or k2 else 1)))
    out |= {("percent", float(p)) for p in _PERCENT.findall(text)}
    dates = [(m, d) for m, a, b in _MONTH_DAY.findall(text) for d in (a, b)]
    dates += [(m, d) for a, b, m in _DAY_MONTH.findall(text) for d in (a, b)]
    dates = [(_MONTHS.index(m.lower()) + 1, int(d)) for m, d in dates if d]
    dates += [(int(m), int(d)) for m, d in _ISO.findall(text) + _KOREAN.findall(text)]
    dates += [(int(a), int(b)) if int(a) <= 12 else (int(b), int(a)) for a, b in _SLASH.findall(text)]
    out |= {("date", (m, d)) for m, d in dates if 1 <= m <= 12 and 1 <= d <= 31}
    for a, b, unit in _PERIOD.findall(text):
        unit = unit.lower()
        unit = _UNITS.get(unit) or _UNITS.get(unit.rstrip("s")) or unit.rstrip("s")
        out |= {("period", (int(n), unit)) for n in (a, b) if n}
    out |= {("period", (int(n), "day")) for n in _NET.findall(text)}
    out |= {("count", (int(n), "story" if w.lower().startswith("stor") else w.lower())) for n, w in _COUNT.findall(text)}
    return out


def missed(text: str, note: str, known: set | None = None, limit: int = 3, size: int = 200) -> list[str]:
    """The email's sentences with a fact that is not in Claude's note or in what is `known`."""
    have, out = facts(note) | (known or set()), []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text or ""):
        new = facts(sentence) - have
        if not new:
            continue
        have |= new
        sentence = " ".join(sentence.split())
        if len(sentence) > size:  # the part around the fact
            at = next((m.start() for m in re.finditer(r"\d|\b(?:" + "|".join(_WORDS) + r")\b", sentence)
                       if facts(sentence[max(m.start() - 12, 0):m.start() + 40]) & new), 0)
            start = max(at - size // 3, 0)
            cut = sentence[start:start + size]
            sentence = ("..." if start else "") + cut.strip() + ("..." if start + size < len(sentence) else "")
        out.append(sentence)
        if len(out) == limit:
            break
    return out
