"""The words each email adds to its thread.

Every reply carries the emails before it, in whatever format the sender's mail program uses, plus
the same signature each time. In long threads that is nearly all of the text. Instead of knowing
every format, each line is compared with the emails already in the thread: what was read before is
left out and anything new is kept, including answers typed inside a quoted email. When in doubt, a
line is kept: reading a few words twice is better than missing a yes.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import groupby

from .links import LINK

QUOTED = "[Quoted email that is not in this thread:]"
QUOTE_END = "[End of quoted email]"
ONLY_QUOTES = "[Only quotes earlier emails]"
OUTSIDE_MAX = 6000   # characters kept of quoted emails from outside the thread, per email
SHORT = 300          # repeated text up to this long is kept unless it is clearly a quote or signature

_WORD = re.compile(r"[^\W_]+")
_TIME = re.compile(r"\d{1,2}[:：]\d{2}")
_DATED = re.compile(r"\b(?:19|20)\d\d(?!\d)|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}")
_ADDRESS = re.compile(r"\S@\S")
_OPENER = re.compile(r"^(on|am|le|el|il|op|den|em|w dniu|dnia|vào|в|på|pada)\b.*\d", re.I)
_RULE = re.compile(r"^[-_=* ]{2,}.*(messag|mail|nachricht|mensaje|메일|메시지|メッセージ|邮件|郵件).*[-_=* ]{2,}$", re.I)
# The lines on top of a quoted email, in the languages brands write in
_FROM = r"from|sender|von|de|da|van|från|fra|od|kimden|từ|от|보낸 ?사람|发件人|發件人|寄件者|差出人|送信者"
_SUBJECT = r"subject|betreff|asunto|objet|oggetto|onderwerp|ämne|emne|temat|konu|тема|제목|主题|主題|主旨|件名|assunto"
_REST = (r"to|an|para|à|a|aan|till|til|do|kime|кому|받는 ?사람|收件人|宛先|b?cc|cci|kopie?|copia|숨은 ?참조|참조|抄送|副本|"
         r"date|sent|sent (?:time|date|at|on)|time|gesendet|datum|fecha|enviad[oa](?: el)?|envoyé|data|inviato|verzonden|"
         r"skickat|sendt|wysłano|tarih|дата|отправлено|보낸 ?날짜|보낸 ?시간|날짜|일시|发送时间|发件时间|时间|日期|寄件日期|日時|送信日時|"
         r"reply-to|importance|priority|attachments?")
_FIELD = re.compile(rf"^[*_ ]*(?:(?P<sender>{_FROM})|(?P<subject>{_SUBJECT})|{_REST})[*_ ]*[:：]", re.I)
_SIGN_OFF = re.compile(r"^\W*(best|(kind|warm|with|many)?\s*(regards|wishes|thanks)|thank(s| you)|cheers|sincerely|warmly|yours|"
                       r"respectfully|xo+|love|talk soon|sent from|get outlook)\b", re.I)
_EMOJI = re.compile("[\u2600-\u27bf\U0001f000-\U0001faff]")
_CONTACT = re.compile(r"\+?\d[\d ().-]{7,}\d|\S@\S|\bwww\.|\[link:|\|")


def words(text: str) -> str:
    """Just the words, lower case, single spaces: how lines are compared."""
    return " ".join(_WORD.findall(LINK.sub(" ", text).lower()))


@dataclass
class _Row:
    text: str
    words: str
    marked: bool         # starts with ">"
    kind: str = "new"    # new, old (read before), head (on top of a quoted email) or blank (or only symbols)


def _rows(text: str) -> list[_Row]:
    out = []
    for ln in text.splitlines():
        ln = ln.strip()
        body = ln.lstrip("> ").strip()
        w = words(body) or "".join(_EMOJI.findall(body))
        out.append(_Row(body, w, ln.startswith(">"), "new" if w or LINK.search(body) else "blank"))
    for i in _heads(out):
        out[i].kind = "head"
    return out


class Seen:
    """The words of the emails read so far in a thread."""

    def __init__(self) -> None:
        self.all, self.by, self.lines, self.pairs, self.links = " ", {}, set(), set(), set()

    def add(self, sender: str, text: str) -> None:
        rows = [r for r in _rows(text) if r.words]
        body: list[str] = []  # with "\x01" where another email starts
        for r in rows:
            if r.kind != "head":
                body.append(r.words)
            elif body[-1:] != ["\x01"]:
                body.append("\x01")
        w, bare = " ".join(r.words for r in rows), " ".join(body)
        self.all += f"{w} \x00 " + (f"{bare} \x00 " if bare != w else "")
        self.by[sender] = self.by.get(sender, " ") + f"{bare} \x00 "
        self.lines |= {r.words for r in rows}
        self.pairs |= set(zip(body, body[1:]))
        self.links |= set(LINK.findall(text))

    def has(self, w: str, sender: str | None = None) -> bool:
        if sender is None and w in self.lines:
            return True
        return f" {w} " in (self.all if sender is None else self.by.get(sender, " "))

    def next_to(self, a: str, b: str, apart: bool = False) -> bool:
        """Whether an earlier email says `b` right after `a` (apart: with an "On ... wrote:" between)."""
        if not a or not b:
            return False
        return f" {a} \x01 {b} " in self.all if apart else (a, b) in self.pairs or f" {a} {b} " in self.all

    def goes_on(self, a: str, b: str, gap: int = 400) -> bool:
        """Whether an earlier email says `b` right after `a`, or soon after if `b` is long enough
        not to be the same few words typed again."""
        if not a or not b or self.next_to(a, b):
            return True
        if len(b) < 40:
            return False
        at = -1
        for _ in range(8):
            at = self.all.find(f" {a} ", at + 1)
            if at < 0:
                return False
            start = at + len(a) + 1
            stop = self.all.find("\x00", start, start + gap + len(b) + 2)
            if self.all.find(f" {b} ", start, stop if stop >= 0 else start + gap + len(b) + 2) >= 0:
                return True
        return False

    def has_link(self, link: str) -> bool:
        return link in self.links or self.has(" ".join(_WORD.findall(link[6:].lower())))


# ---------------------------------------------------------------- what each line is
def _wrote(text: str, before_quote: bool) -> bool:
    """"On Mon, Nov 30, 2026 at 9:00 AM Jen <jen@nike.com> wrote:", in any language."""
    if not text.endswith((":", "：")) or len(text) > 300 or not re.search(r"\d", text):
        return False
    who_or_when = bool(_ADDRESS.search(text) or _DATED.search(text))
    return who_or_when and (before_quote or bool(_TIME.search(text)))


def _heads(rows: list[_Row]) -> set[int]:
    """Lines on top of a quoted email: "On ... wrote:", or From / Sent / To / Subject."""
    found: set[int] = set()
    full = [i for i, r in enumerate(rows) if r.kind != "blank"]
    for k, j in enumerate(full):
        text = rows[j].text
        if _RULE.match(text):
            found.add(j)
        elif text.endswith((":", "：")):
            quote_next = k + 1 < len(full) and rows[full[k + 1]].marked
            for n in range(4):  # long ones are wrapped over a few lines
                if j < n or rows[j - n].kind == "blank" or (j - n) in found:
                    break
                if _wrote(" ".join(r.text for r in rows[j - n:j + 1]), quote_next):
                    first = j - n
                    if first and rows[first - 1].kind != "blank" and _OPENER.match(rows[first - 1].text) and not _OPENER.match(rows[first].text):
                        first -= 1
                    found |= set(range(first, j + 1))
                    break
    k = 0
    while k < len(full):
        part, has = [], set()
        while k + len(part) < len(full) and (not part or full[k + len(part)] - part[-1] <= 2):  # a blank line between is fine
            text = rows[full[k + len(part)]].text
            m = _FIELD.match(text)
            if m:
                has |= {name for name in ("sender", "subject") if m[name]}
            elif not (part and "@" in text and full[k + len(part)] - part[-1] == 1):  # more addresses, on the next line
                break
            part.append(full[k + len(part)])
        block = " ".join(rows[i].text for i in part)
        if len(part) > 1 and "sender" in has and ("subject" in has or "@" in block) and (_ADDRESS.search(block) or _TIME.search(block)):
            found |= set(part)
        k += max(len(part), 1)
    return found


def _mark_old(rows: list[_Row], seen: Seen) -> None:
    quoting = any(r.marked for r in rows)
    for r in rows:
        if r.kind == "new" and not r.words:
            r.kind = "old" if all(map(seen.has_link, LINK.findall(r.text))) else "new"
    wordy = [i for i, r in enumerate(rows) if r.words and r.kind == "new"]
    top = [0]  # how many header lines there are above each line
    for r in rows:
        top.append(top[-1] + (r.kind == "head"))
    for at, i in enumerate(wordy):
        r = rows[i]
        # A short line, or one typed between ">" lines, only counts as read before together with
        # the line next to it: "Yes" is an answer, "is $500" may be the end of a wrapped line.
        if len(r.words) < 12 or (quoting and not r.marked):
            b, a = wordy[at - 1] if at else i, wordy[at + 1] if at + 1 < len(wordy) else i
            before, after = rows[b].words if b != i else "", rows[a].words if a != i else ""
            old = (seen.next_to(before, r.words, apart=top[b] != top[i])
                   or seen.next_to(r.words, after, apart=top[a] != top[i]))
            if not before and not after:
                old = seen.has(r.words)
        else:
            old = seen.has(r.words)
        if old:
            r.kind = "old"


def _runs(rows: list[_Row], seen: Seen) -> list[tuple[str, list[int]]]:
    """Neighbouring lines of the same sort, as (new, old or head; line numbers). Repeated lines that
    did not follow each other before are apart: "That works for me!" typed again under a quote."""
    runs: list[tuple[str, list[int]]] = []
    for i, r in enumerate(rows):
        if r.kind == "blank":
            continue
        if runs and runs[-1][0] == r.kind and (r.kind != "old" or seen.goes_on(rows[runs[-1][1][-1]].words, r.words)):
            runs[-1][1].append(i)
        else:
            runs.append((r.kind, [i]))
    return runs


# ---------------------------------------------------------------- what is kept
def _signature(rows: list[_Row], run: list[int], sender: str, name: str, seen: Seen) -> int:
    """Where the sender's usual signature starts in a run of repeated lines (its length if none does)."""
    names = {w for w in words(f"{name} {sender.split('@')[0]}").split() if len(w) > 2}
    for at, i in enumerate(run):
        r = rows[i]
        if len(r.words) <= 60 and (_SIGN_OFF.match(r.text) or names & set(r.words.split()) or _CONTACT.search(r.text)) \
                and all(seen.has(rows[j].words, sender) for j in run[at:] if rows[j].words):
            return at
    return len(run)


def new_text(text: str, sender: str, seen: Seen, name: str = "") -> str:
    """`text` without what the thread's earlier emails already said."""
    rows = _rows(text)
    _mark_old(rows, seen)
    runs = _runs(rows, seen)
    out: list[tuple[bool, int, str]] = []   # (from an email outside the thread, line number, text)
    asked = ""      # the last line of the quoted email we are in; empty outside one
    outside = ""    # "marked" or "plain" while in a quoted email that is not in the thread

    def keep(run: list[int], quoted: bool = False, lead: str = "") -> None:
        first = len(out)
        out.extend((quoted, i, lead + rows[i].text) for i in run)
        if asked and not quoted and (run[-1] < runs[-1][1][-1] or len(asked.split()) > 3):
            out[first] = (False, run[0], f'"{asked[-160:]}" {out[first][2]}')  # an answer: show what it answers

    for at, (kind, run) in enumerate(runs):
        size = sum(len(rows[i].words) for i in run)
        marked = any(rows[i].marked for i in run)
        before, after = runs[at - 1][0] if at else "", runs[at + 1][0] if at + 1 < len(runs) else ""
        if kind == "new":
            quoted = outside == "plain" or bool(outside and marked) or bool(asked and marked and size >= SHORT)
            if not quoted:
                outside = ""
            keep(run, quoted)
        elif kind == "head":
            if after == "new":  # on top of an email that is not in the thread
                keep(run, quoted=True)
                outside = "marked" if marked or rows[runs[at + 1][1][0]].marked else "plain"
        elif before == "head" or marked or outside or (asked and seen.goes_on(words(asked), rows[run[0]].words)) \
                or (asked and size >= SHORT):
            if marked and not (before or after) or marked and not after and not asked and before == "new" and size < SHORT:
                keep(run, lead="> ")  # "I agree to this: > ..."
            asked, outside = rows[run[-1]].text, ""
        else:  # said again by the sender, outside any quote
            if after in ("", "head") and not asked:
                run = run[:_signature(rows, run, sender, name, seen)]
                size = sum(len(rows[i].words) for i in run)
            if size < SHORT:
                keep(run) if run else None
            else:
                first, last = rows[run[0]].text, rows[run[-1]].text
                out.append((False, run[0], f'[Repeats {len(run)} lines of an earlier email, from "{first[:60]}" to "{last[:60]}"]'))
                asked = last

    if not out:
        return ONLY_QUOTES if any(r.words for r in rows) else ""
    parts, room = [], OUTSIDE_MAX
    groups = [(quoted, list(g)) for quoted, g in groupby(out, key=lambda o: o[0])]
    for n, (quoted, lines) in enumerate(groups):
        s, before = "", None
        for _, i, t in lines:
            if before is not None:
                s += "\n\n" if any(r.kind == "blank" for r in rows[before + 1:i]) else "\n"
            s, before = s + t, i
        if quoted:
            s, room = s[:room], room - len(s[:room])
            s = f"{QUOTED}\n{s}" + (f"\n{QUOTE_END}" if n < len(groups) - 1 else "") if s else ""
        parts.append(s)
    return "\n\n".join(p for p in parts if p).strip()
