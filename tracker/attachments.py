"""Text from email attachments (PDF, Word, plain text) that look like an invoice, contract, brief
or schedule, so deal terms, amounts and deadlines that only appear in a document are read too.

Only attachments that look relevant are downloaded: by their file name, or by the email they
came with talking about an invoice, contract and so on. Images, spreadsheets and anything large
are skipped. The text is capped so a long contract can't blow the daily budget.
"""
from __future__ import annotations

import base64
import io
import logging
import re
import zipfile
from xml.etree import ElementTree

log = logging.getLogger(__name__)
logging.getLogger("pypdf").setLevel(logging.CRITICAL)  # it quotes damaged files, and the sync's log is public

MAX_BYTES = 8 * 1024 * 1024        # skip anything bigger
MAX_CHARS_EACH = 40000             # text kept per attachment: about 15 pages
MAX_CHARS_THREAD = 60000           # and per thread, newest emails first
MAX_PDF_PAGES = 25

RELEVANT = re.compile(
    r"invoice|receipt|contract|agreement|\bterms\b|\bt&c|\bsow\b|statement of work|scope|brief|deliverable|"
    r"timeline|schedule|deadline|campaign|insertion order|\bio\b|purchase order|\bpo\b|payment|remittance|"
    r"\bw-?9\b|\bw-?8|rate card|proposal|offer|addendum|amendment|nda|release|usage|licen[cs]e|onboarding",
    re.I)
KINDS = {"application/pdf": "pdf", "text/plain": "text", "text/markdown": "text", "text/csv": "text",
         "application/rtf": "text", "text/rtf": "text",
         "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx"}
EXT = {".pdf": "pdf", ".txt": "text", ".md": "text", ".csv": "text", ".rtf": "text", ".docx": "docx"}


def kind_of(filename: str, mime: str) -> str | None:
    k = KINDS.get((mime or "").lower())
    if k:
        return k
    name = (filename or "").lower()
    for ext, k in EXT.items():
        if name.endswith(ext):
            return k
    return None


def is_relevant(att: dict, subject: str, body: str) -> bool:
    if not kind_of(att.get("filename", ""), att.get("mime", "")):
        return False
    if (att.get("size") or 0) > MAX_BYTES:
        return False
    return bool(RELEVANT.search(att.get("filename") or "") or RELEVANT.search(subject or "")
                or RELEVANT.search((body or "")[:4000]))


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception:
            return ""
    out = []
    for page in reader.pages[:MAX_PDF_PAGES]:
        out.append(page.extract_text() or "")
    return "\n".join(out)


def _docx_text(data: bytes) -> str:
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = ElementTree.fromstring(z.read("word/document.xml"))
    paras = []
    for p in root.iter(ns + "p"):
        text = "".join((t.text or "") for t in p.iter(ns + "t"))
        if text.strip():
            paras.append(text)
    return "\n".join(paras)


def extract_text(data: bytes, filename: str, mime: str) -> str:
    kind = kind_of(filename, mime)
    try:
        if kind == "pdf":
            text = _pdf_text(data)
        elif kind == "docx":
            text = _docx_text(data)
        elif kind == "text":
            text = data.decode("utf-8", errors="replace")
        else:
            return ""
    except Exception as e:  # a damaged or unusual file never stops the sync
        log.warning("An attached file could not be read (%s)", type(e).__name__)  # the log is public: no names
        return ""
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return text[:MAX_CHARS_EACH]


def decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def read_attachments(msgs: list, fetch) -> int:
    """Fill m.attachment_text for relevant attachments, newest emails first, within the thread
    cap. fetch(message_id, attachment_id) returns the base64url data. Returns files read."""
    budget, n = MAX_CHARS_THREAD, 0
    for m in reversed(msgs):
        blocks = []
        for att in getattr(m, "attachments", None) or []:
            if budget <= 0 or not is_relevant(att, m.subject, m.body):
                continue
            try:
                raw = att.get("data") or (fetch(m.id, att["attachment_id"]) if att.get("attachment_id") else "")
            except Exception as e:
                log.warning("An attached file could not be downloaded (%s)", type(e).__name__)
                continue
            if not raw:
                continue
            text = extract_text(decode(raw), att.get("filename") or "", att.get("mime") or "")
            if not text:
                continue
            text = text[:budget]
            budget -= len(text)
            n += 1
            blocks.append(f"[Attached file: {att.get('filename') or 'attachment'}]\n{text}\n[End of attached file]")
        m.attachment_text = "\n\n".join(blocks)
    return n
