"""Turn raw Gmail API thread payloads into clean, compact message objects."""
from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from datetime import date
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urlparse

from .links import URL, documents, shorten
from .newtext import Seen, new_text


@dataclass
class Message:
    id: str
    thread_id: str
    date_iso: str
    epoch_ms: int
    from_name: str
    from_email: str
    to: list[str]
    reply_to: str
    subject: str
    auth_results: str
    body: str
    link_domains: list[str] = field(default_factory=list)
    label_ids: list[str] = field(default_factory=list)
    list_unsubscribe: bool = False
    attachments: list[dict] = field(default_factory=list)  # [{filename, mime, size, attachment_id, data, inline}]
    attachment_text: str = ""  # filled by attachments.read_attachments for the relevant ones
    docs: list[dict] = field(default_factory=list)  # links to briefs, contracts and forms: [{label, url}]

    @property
    def from_domain(self) -> str:
        return self.from_email.rsplit("@", 1)[-1].lower() if "@" in self.from_email else ""


_CELL = "\x1f"  # between table cells, until the text is put together


class _HTMLText(HTMLParser):
    BLOCKS = {"p", "div", "tr", "li", "h1", "h2", "h3", "h4", "table", "blockquote"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.links: list[list[str]] = []  # [address, link text]
        self._skip = 0
        self._in_link = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self._skip += 1
        if tag == "br" or tag in self.BLOCKS:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(_CELL)
        elif tag == "a":
            href = dict(attrs).get("href")
            self._in_link = bool(href)
            if href:
                self.links.append([href, ""])

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head") and self._skip:
            self._skip -= 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")
        elif tag == "a":
            self._in_link = False

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)
            if self._in_link:
                self.links[-1][1] += data

    def text(self) -> str:
        lines = []
        for ln in "".join(self.parts).split("\n"):
            cells = [c for c in ln.split(_CELL) if c.strip()] if _CELL in ln else [ln]
            lines.append(" | ".join(c.strip() for c in cells) if len(cells) > 1 else "".join(cells))
        return "\n".join(lines)


def html_to_text(html: str) -> tuple[str, list[tuple[str, str]]]:
    p = _HTMLText()
    try:
        p.feed(html)
    except Exception:  # malformed html should never crash a run
        return re.sub(r"<[^>]+>", " ", html), []
    return p.text(), [(u, t) for u, t in p.links]


# Characters that show nothing: padding that hides in newsletters and pasted text
_INVISIBLE = re.compile("[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064"
                        "\u206a-\u206f\u2800\u3164\ufeff\uffa0]")
_IMAGE = re.compile(r"\[(?:cid|image):[^\]]*\]|<image\d+\.\w+>|\[[^\[\]\n]*automatically generated\]", re.I)  # stand-ins for pictures
_ENTITY = re.compile(r"&(?:lt|gt|amp|nbsp|quot|apos|#\d+);")  # some programs leave these in plain text


def tidy(text: str) -> str:
    """The readable part of an email's text: no invisible characters, short links, single spaces."""
    text = shorten(_IMAGE.sub("", _INVISIBLE.sub("", text)))
    text = _ENTITY.sub(lambda m: unescape(m.group(0)), text)
    text = re.sub(r"[^\S\n]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def _decode(data: str | None) -> str:
    if not data:
        return ""
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


def _is_inline(part: dict) -> bool:
    """A picture shown inside the email, such as a logo in a signature."""
    heads = {h["name"].lower(): h["value"].lower() for h in part.get("headers") or []}
    picture = part.get("mimeType", "").startswith("image/")
    return bool(re.match(r"(image\d+|outlook-\w+)\.\w+$", part["filename"], re.I)) or picture and (
        "content-id" in heads or heads.get("content-disposition", "").startswith("inline"))


def _walk_parts(payload: dict, files: list | None = None) -> tuple[str, str]:
    """Return (plain_text, html) found anywhere in a MIME tree; attached files go in `files`."""
    plain, html = [], []
    stack = [payload]
    while stack:
        part = stack.pop()
        mime = part.get("mimeType", "")
        body = part.get("body", {}) or {}
        data = body.get("data")
        if part.get("filename"):
            if files is not None:
                files.append({"filename": part["filename"], "mime": mime, "size": body.get("size") or 0,
                              "attachment_id": body.get("attachmentId"), "data": data, "inline": _is_inline(part)})
        elif mime == "text/plain" and data:
            plain.append(_decode(data))
        elif mime == "text/html" and data:
            html.append(_decode(data))
        stack.extend(reversed(part.get("parts", []) or []))
    return "\n".join(plain), "\n".join(html)


def domain_of_url(url: str) -> str:
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        return ""
    return host.lower().removeprefix("www.")


def parse_message(raw: dict) -> Message:
    payload = raw.get("payload", {})
    headers: dict[str, str] = {}
    for h in payload.get("headers", []):
        headers.setdefault(h["name"].lower(), h["value"])  # the topmost one: Gmail adds its own above what came with the email
    name, addr = parseaddr(headers.get("from", ""))
    _, reply_to = parseaddr(headers.get("reply-to", ""))
    to = [a for _, a in getaddresses([headers.get("to", ""), headers.get("cc", "")]) if a]

    files: list[dict] = []
    plain, html = _walk_parts(payload, files)
    links: list[tuple[str, str]] = []
    if html:
        html_text, links = html_to_text(html)
        if not plain.strip():
            plain = html_text
    links += [(u.strip("<>"), "") for u in URL.findall(plain)]
    link_domains = sorted({d for d in (domain_of_url(u) for u, _ in links) if d})

    epoch_ms = int(raw.get("internalDate", "0"))
    try:
        date_iso = parsedate_to_datetime(headers["date"]).isoformat()
    except Exception:
        from datetime import datetime, timezone

        date_iso = datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc).isoformat()

    return Message(
        id=raw["id"],
        thread_id=raw.get("threadId", raw["id"]),
        date_iso=date_iso,
        epoch_ms=epoch_ms,
        from_name=name,
        from_email=addr.lower(),
        to=[t.lower() for t in to],
        reply_to=reply_to.lower(),
        subject=headers.get("subject", ""),
        auth_results=checked if (checked := headers.get("authentication-results", "")).strip().lower().startswith("mx.google.com") else "",
        body=tidy(plain),
        link_domains=link_domains,
        docs=documents(links),
        label_ids=raw.get("labelIds", []),
        list_unsubscribe="list-unsubscribe" in headers,
        attachments=files,
    )


def parse_thread(raw_thread: dict) -> list[Message]:
    """The thread's emails, oldest first, each with only the words and links it adds. A draft was never sent."""
    msgs = sorted((parse_message(m) for m in raw_thread.get("messages", []) if "DRAFT" not in (m.get("labelIds") or [])), key=lambda m: m.epoch_ms)
    seen, docs = Seen(), set()
    for m in msgs:
        whole = m.body
        m.body = new_text(whole, m.from_email, seen, m.from_name)
        seen.add(m.from_email, whole)
        m.docs = [d for d in m.docs if d["url"] not in docs]
        docs |= {d["url"] for d in m.docs}
    return msgs


def tokens(text: str) -> int:
    """About how many tokens Claude counts for a text, leaning high (Korean, Chinese and Japanese
    letters take more than Latin ones)."""
    wide = sum(1 for c in text if ord(c) > 0x2E7F)
    return int((len(text) - wide) / 2.4 + wide * 1.3) + 1


_REPLY = re.compile(r"^\s*((re|fwd?|fw|aw|antw|sv|回复|回覆|答复|转发|답장|전달)\s*(\[\d+\])?\s*[:：]\s*)+", re.I)


def _block(msgs: list[Message], i: int, me: str, per_message: int, first: bool = False) -> str:
    """One email as Claude reads it: who, when, and only the lines that say something. first: no
    earlier email is shown, so this one says what the thread is about."""
    m = msgs[i]
    try:
        day = date.fromisoformat(m.date_iso[:10]).strftime("%a %Y-%m-%d")
    except ValueError:
        day = m.date_iso[:10]
    who = "ME" if m.from_email == me else f"{m.from_name} <{m.from_email}>".strip()
    subject = _REPLY.sub("", m.subject).strip()
    top = [f"--- Email #{i + 1} of {len(msgs)} | {day} | From: {who}"]
    if subject and (first or i == 0 or subject.lower() != _REPLY.sub("", msgs[i - 1].subject).strip().lower()):
        top.append(f"Subject: {subject}")
    if m.reply_to and m.reply_to != m.from_email:
        top.append(f"Reply-To: {m.reply_to}")
    sites = [d for d in m.link_domains if f"[link: {d}" not in m.body and d not in m.body.lower()]
    if sites:
        top.append("Links to: " + ", ".join(sites[:10]))
    names = [f["filename"] for f in m.attachments if not f.get("inline") and f"[Attached file: {f['filename']}]" not in m.attachment_text]
    if names:
        top.append("Files not shown: " + ", ".join(names[:10]))
    return "\n".join(top) + f"\n\n{m.body[:per_message]}\n" + (f"\n{m.attachment_text}\n" if m.attachment_text else "")


def render_thread_for_llm(msgs: list[Message], me: str, start: int = 0, per_message: int = 15000) -> str:
    """The thread's emails as text, from number `start` (0 is the first) on."""
    return "\n".join(_block(msgs, i, me, per_message, first=i == start) for i in range(start, len(msgs)))


def thread_chunks(msgs: list[Message], me: str, max_tokens: int = 75000, per_message: int = 15000) -> list[str]:
    """A whole thread as text, split into parts (oldest first) only if it is too long for one read."""
    parts, size = [[]], 0
    for i in range(len(msgs)):
        b = _block(msgs, i, me, per_message)
        n = tokens(b)
        if parts[-1] and size + n > max_tokens:
            parts.append([])
            size = 0
        parts[-1].append(b)
        size += n
    if len(parts) == 1:
        return ["\n".join(parts[0])]
    return [f"[Part {i} of {len(parts)} of this thread, oldest first. Add what this part says to the record.]\n\n"
            + "\n".join(p) for i, p in enumerate(parts, 1)]
