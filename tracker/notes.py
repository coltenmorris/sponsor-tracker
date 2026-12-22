"""A note for every email in a thread: who wrote it, when, what it says and what it links to.

A short email is its own note, word for word. Claude writes the note for a longer one ("begins" holds
its first words until then), and a sentence with an amount, date, percentage or length of time that
Claude's answer leaves out is added as it was written. Only Claude's notes cost anything.
"""
from __future__ import annotations

import json

from .dates import pacific
from .emailparse import Message
from .facts import facts, missed
from .newtext import ONLY_QUOTES

SHORT = 200  # characters


def _own_words(m: Message) -> str:
    return "" if m.body == ONLY_QUOTES else " ".join(m.body.split())


def needed(msgs: list[Message], start: int = 0, have: list[dict] | None = None) -> list[int]:
    """Numbers (1 is the oldest) of the emails from `start` on that Claude has to write a note for."""
    done = {x.get("id") for x in have or [] if x.get("note")}
    return [i + 1 for i, m in enumerate(msgs) if i >= start and m.id not in done
            and (len(_own_words(m)) > SHORT or m.attachment_text)]


def listed(numbers: list[int]) -> str:
    """[1, 2, 3, 7] -> "emails #1 to #3 and #7"."""
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == runs[-1][-1] + 1:
            runs[-1].append(n)
        else:
            runs.append([n])
    parts = [f"#{r[0]}" if len(r) == 1 else f"#{r[0]} {'and' if len(r) == 2 else 'to'} #{r[-1]}" for r in runs]
    return ("email " if len(numbers) == 1 else "emails ") + (", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else "".join(parts))


def earlier(msgs: list[Message], saved: list[dict] | None, before: int, count: int = 6) -> str:
    """The notes of the last few emails before number `before`, for Claude to know what a new email answers."""
    by_id = {x.get("id"): x for x in saved or []}
    lines = [f"#{i + 1} {x['date']} {x['from']}: {x.get('note') or x['begins']}" for i, m in enumerate(msgs[:before])
             if (x := by_id.get(m.id)) and (x.get("note") or x.get("begins"))]
    return "\n".join(lines[-count:])


def _known(data: dict) -> set:
    """Facts the record itself shows."""
    deals = [d for d in data.get("deals") or [] if isinstance(d, dict)]
    said = {k: data.get(k) for k in ("summary", "next_step", "open_questions", "compensation_text", "deadlines_text")}
    out = facts(json.dumps([said, deals], ensure_ascii=False, default=str))
    for d in [data] + deals:
        if isinstance(d.get("compensation_amount"), (int, float)):
            out.add(("amount", float(d["compensation_amount"])))
            out.add(("percent", float(d["compensation_amount"])))
    return out


def build(msgs: list[Message], me: str, saved: list[dict] | None, answered: list[dict] | None, data: dict,
          start: int = 0, pitch: bool = False) -> tuple[list[dict], int, int]:
    """The thread's notes after reading the emails from `start` on, with how many facts those emails hold
    and how many of them Claude's answer left out (kept word for word instead). pitch: Claude's short
    summary of a pitch stands in for notes."""
    by_id = {x.get("id"): x for x in saved or []}
    by_n = {x["n"]: x["note"] for x in answered or []}
    about: dict[int, list] = {}
    deals = [d for d in data.get("deals") or [] if isinstance(d, dict)]
    for d in deals:
        for n in d.pop("from_emails", None) or []:
            about.setdefault(n, []).append(d.get("deal_id"))
    ids = {d.get("deal_id") for d in deals}
    known, out, found, added = _known(data), [], 0, 0
    for i, m in enumerate(msgs):
        old, own, day = by_id.get(m.id), _own_words(m), pacific(m.date_iso)[:10]
        mine = about.get(i + 1) or [x for x in (old or {}).get("deals") or [] if x in ids]
        if old and i < start:
            out.append({**{k: v for k, v in old.items() if k != "deals"}, "date": day, **({"deals": mine} if mine else {})})
            continue
        old = old or {}
        short = len(own) <= SHORT and not m.attachment_text
        note = by_n.get(i + 1) or old.get("note") or (own if short else "")
        more = [] if short else missed(m.body, note, known)
        if i >= start:
            has = facts(m.body)
            found, added = found + len(has), added + len({f for s in more for f in facts(s)} & has - facts(note) - known)
        entry = {"id": m.id, "date": day, "from": "ME" if m.from_email == me else m.from_name or m.from_email,
                 "note": note, "begins": "" if note or pitch or not own else own[:SHORT].rsplit(" ", 1)[0] + "...",
                 "more": more, "deals": mine, "docs": m.docs,
                 "files": [f["filename"] for f in m.attachments if not f.get("inline")][:10]}
        if any(entry[k] for k in ("note", "begins", "more", "docs", "files")):
            out.append({k: v for k, v in entry.items() if v})
    return out, found, added
