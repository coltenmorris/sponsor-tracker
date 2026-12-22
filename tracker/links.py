"""Links in emails: shortened to what they say, and the ones to briefs and contracts kept."""
from __future__ import annotations

import re
from urllib.parse import parse_qs, unquote, urlparse

URL = re.compile(r"<?\bhttps?://[^\s<>\"')\]]+>?", re.I)
LINK = re.compile(r"\[link: [^\]]*\]")   # what a link becomes in the text Claude reads

# Where brands keep briefs, contracts, forms and files, and what to call a link with no name.
DOC_SITES = [
    ("docs.google.com/document", "Google Doc"), ("docs.google.com/spreadsheets", "Google Sheet"),
    ("docs.google.com/presentation", "Google Slides"), ("docs.google.com/forms", "Google Form"),
    ("forms.gle", "Google Form"), ("drive.google.com", "Google Drive file"), ("notion.so", "Notion page"),
    ("notion.site", "Notion page"), ("dropbox.com", "Dropbox file"), ("wetransfer.com", "WeTransfer file"),
    ("we.tl", "WeTransfer file"), ("canva.com", "Canva file"), ("docusign.com", "DocuSign document"),
    ("docusign.net", "DocuSign document"), ("pandadoc.com", "PandaDoc document"),
    ("hellosign.com", "Dropbox Sign document"), ("signwell.com", "SignWell document"),
    ("acrobat.adobe.com", "Adobe document"), ("airtable.com", "Airtable page"), ("typeform.com", "Typeform"),
    ("jotform.com", "Jotform"), ("tally.so", "Tally form"), ("frame.io", "Frame.io review"),
    ("figma.com", "Figma file"), ("box.com", "Box file"), ("1drv.ms", "OneDrive file"),
    ("sharepoint.com", "OneDrive file"),
]


def unwrap(url: str) -> str:
    """The real address behind a mail program's safety or tracking redirect."""
    url = url.strip("<>").rstrip(".,;")
    try:
        p = urlparse(url)
        host, q = (p.hostname or "").lower(), parse_qs(p.query)
    except ValueError:
        return url
    if host.endswith("safelinks.protection.outlook.com") and q.get("url"):
        return q["url"][0]
    if host in ("www.google.com", "google.com") and p.path == "/url" and (q.get("q") or q.get("url")):
        return (q.get("q") or q["url"])[0]
    m = re.match(r"https?://urldefense(?:\.proofpoint)?\.com/v3/__(.+?)__;", url)
    return unquote(m.group(1)) if m else url


def short(url: str) -> str:
    """https://www.nike.com/shoes/air-max?utm=... -> nike.com/shoes/air-max (tracking codes dropped)"""
    try:
        p = urlparse(unwrap(url))
        host = (p.hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""
    parts = [host]
    for seg in filter(None, p.path.split("/")):
        if max(map(len, re.split(r"[-_+.%]", seg))) > 20 or len(seg) > 60:
            break  # an ID, not words
        parts.append(seg)
    s = "/".join(parts)
    return s if len(s) <= 90 else host


def shorten(text: str) -> str:
    text = re.sub(r"<mailto:[^>\s]*>", "", text)
    text = URL.sub(lambda m: f"[link: {short(m.group(0))}]", text)
    return re.sub(r"(\[link: [^\]]*\])(?:\s*\1)+", r"\1", text)


_NO_NAME = re.compile(r"\W*(?:please |click |tap |see |open |view |at |via )*(?:here|link|this|this link|the link|open|view|click|access)?\W*", re.I)


def documents(links: list[tuple[str, str]]) -> list[dict]:
    """[{label, url}] for links to briefs, contracts and forms. `links`: (address, link text)."""
    out, had = [], set()
    for url, label in links:
        url = unwrap(url)
        s = short(url)
        kind = next((name for site, name in DOC_SITES
                     if s == site or s.startswith(site + "/") or s.split("/")[0].endswith("." + site)), None)
        key = re.sub(r"[?#].*", "", url)
        if not kind or not url.lower().startswith("https://") or key in had:
            continue
        had.add(key)
        label = " ".join(label.split())
        out.append({"label": kind if _NO_NAME.fullmatch(label) or URL.search(label) else label[:80], "url": url})
    return out[:10]
