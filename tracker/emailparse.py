"""Turn raw Gmail API thread payloads into clean, compact message objects."""
from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urlparse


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
    attachments: list[dict] = field(default_factory=list)  # [{filename, mime, size, attachment_id, data}]
    attachment_text: str = ""  # filled by attachments.read_attachments for the relevant ones

    @property
    def from_domain(self) -> str:
        return self.from_email.rsplit("@", 1)[-1].lower() if "@" in self.from_email else ""


class _HTMLText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.links: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self._skip += 1
        if tag in ("br", "p", "div", "tr", "li", "h1", "h2", "h3"):
            self.parts.append("\n")
        if tag == "a":
            for k, v in attrs:
                if k == "href" and v:
                    self.links.append(v)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> tuple[str, list[str]]:
    p = _HTMLText()
    try:
        p.feed(html)
    except Exception:  # malformed html should never crash a run
        return re.sub(r"<[^>]+>", " ", html), []
    return "".join(p.parts), p.links


_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)


def _decode(data: str | None) -> str:
    if not data:
        return ""
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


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
                              "attachment_id": body.get("attachmentId"), "data": data})
        elif mime == "text/plain" and data:
            plain.append(_decode(data))
        elif mime == "text/html" and data:
            html.append(_decode(data))
        stack.extend(reversed(part.get("parts", []) or []))
    return "\n".join(plain), "\n".join(html)


_QUOTE_START = re.compile(
    r"^(On .{5,200} wrote:|-{2,} ?Original Message ?-{2,}|From: .+\nSent: .+)$", re.M | re.I
)


def strip_quoted(text: str) -> str:
    """Remove quoted earlier replies so each message only carries what is new."""
    m = _QUOTE_START.search(text)
    if m:
        text = text[: m.start()]
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith(">")]
    text = "\n".join(lines)
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def domain_of_url(url: str) -> str:
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        return ""
    return host.lower().removeprefix("www.")


def parse_message(raw: dict) -> Message:
    payload = raw.get("payload", {})
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    name, addr = parseaddr(headers.get("from", ""))
    _, reply_to = parseaddr(headers.get("reply-to", ""))
    to = [a for _, a in getaddresses([headers.get("to", ""), headers.get("cc", "")]) if a]

    files: list[dict] = []
    plain, html = _walk_parts(payload, files)
    links: list[str] = []
    if html:
        html_text, links = html_to_text(html)
        if not plain.strip():
            plain = html_text
    links += _URL_RE.findall(plain)
    link_domains = sorted({d for d in (domain_of_url(u) for u in links) if d})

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
        auth_results=headers.get("authentication-results", "")
        + " "
        + headers.get("arc-authentication-results", ""),
        body=strip_quoted(plain),
        link_domains=link_domains,
        label_ids=raw.get("labelIds", []),
        list_unsubscribe="list-unsubscribe" in headers,
        attachments=files,
    )


def parse_thread(raw_thread: dict) -> list[Message]:
    msgs = [parse_message(m) for m in raw_thread.get("messages", [])]
    return sorted(msgs, key=lambda m: m.epoch_ms)


def render_thread_for_llm(msgs: list[Message], me: str, max_chars: int = 40000,
                          per_message: int = 5000) -> str:
    blocks = []
    for m in msgs:
        who = "ME (the creator)" if m.from_email == me else f"{m.from_name} <{m.from_email}>"
        body = m.body[:per_message] + (f"\n\n{m.attachment_text}" if m.attachment_text else "")
        blocks.append(
            f"--- Message {m.id} | {m.date_iso} | From: {who}\n"
            f"Subject: {m.subject}\n"
            f"Reply-To: {m.reply_to or '(none)'}\n"
            f"Link domains: {', '.join(m.link_domains[:15]) or '(none)'}\n\n{body}\n"
        )
    text = "\n".join(blocks)
    if len(text) > max_chars:
        # keep the first message (the pitch) and the most recent ones
        head = blocks[0][: max_chars // 3]
        tail, size = [], 0
        for b in reversed(blocks[1:]):
            if size + len(b) > max_chars - len(head):
                break
            tail.insert(0, b)
            size += len(b)
        text = head + "\n[... earlier messages omitted ...]\n" + "\n".join(tail)
    return text


def _block(m: Message, me: str, per_message: int, num: str = "") -> str:
    who = "ME (the creator)" if m.from_email == me else f"{m.from_name} <{m.from_email}>"
    return (f"--- {num}Message {m.id} | {m.date_iso} | From: {who}\n"
            f"Subject: {m.subject}\n"
            f"Reply-To: {m.reply_to or '(none)'}\n"
            f"Link domains: {', '.join(m.link_domains[:15]) or '(none)'}\n\n{m.body[:per_message]}\n"
            + (f"\n{m.attachment_text}\n" if m.attachment_text else ""))


def thread_chunks(msgs: list[Message], me: str, max_chars: int = 40000, per_message: int = 5000) -> list[str]:
    """Split a thread into chronological parts that each fit max_chars, so a long
    conversation can be read in full, part by part. Short threads give one part."""
    n_msgs = len(msgs)
    blocks = [_block(m, me, per_message, f"Email #{i} of {n_msgs} | ") for i, m in enumerate(msgs, 1)]
    parts, cur, size = [], [], 0
    for b in blocks:
        if cur and size + len(b) > max_chars:
            parts.append(cur)
            cur, size = [], 0
        cur.append(b)
        size += len(b)
    if cur:
        parts.append(cur)
    if len(parts) == 1:
        return ["\n".join(parts[0])]
    n = len(parts)
    return [f"[Part {i} of {n} of this thread, oldest first. Update the record with what this part adds.]\n\n"
            + "\n".join(p) for i, p in enumerate(parts, 1)]
