"""Sender verification: does the sender's address really belong to the brand?

Produces a 0-100 confidence score (or "NA" when no brand domain can be
established to compare against) plus the reasons behind it. Everything here is
deterministic so the score is explainable and the same input always gives the
same result.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import tldextract

from .emailparse import Message

_EXTRACT = tldextract.TLDExtract(suffix_list_urls=())  # bundled list, no network

FREEMAIL = {
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "outlook.com", "hotmail.com",
    "live.com", "msn.com", "icloud.com", "me.com", "mac.com", "aol.com", "proton.me",
    "protonmail.com", "gmx.com", "gmx.net", "mail.com", "yandex.com", "yandex.ru", "zoho.com",
    "qq.com", "163.com", "126.com", "tutanota.com", "hey.com", "fastmail.com",
}

LABELS = [
    (80, "Verified"),
    (60, "Likely legit"),
    (40, "Unverified"),
    (20, "Suspicious"),
    (0, "Likely scam"),
]


def registrable(domain: str) -> str:
    domain = (domain or "").lower().strip().strip(".")
    if not domain:
        return ""
    ext = _EXTRACT(domain)
    top = getattr(ext, "top_domain_under_public_suffix", None) or ext.registered_domain
    return top or domain


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _label_part(domain: str) -> str:
    """'nike.co.uk' -> 'nike'"""
    return _EXTRACT(domain).domain.lower() if domain else ""


def _brand_tokens(brand_name: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (brand_name or "").lower())
    toks = {w for w in words if len(w) >= 4 and w not in {"inc", "llc", "corp", "company", "group", "brand", "official", "team"}}
    joined = "".join(words)
    if len(joined) >= 4:
        toks.add(joined)
    return toks


def parse_auth(auth: str) -> dict:
    auth = (auth or "").lower()

    def grab(key):
        m = re.search(rf"\b{key}=(\w+)", auth)
        return m.group(1) if m else None

    dkim_domains = re.findall(r"dkim=pass[^;]*?header\.(?:i|d)=@?([\w.-]+)", auth)
    return {"spf": grab("spf"), "dkim": grab("dkim"), "dmarc": grab("dmarc"),
            "dkim_domains": [registrable(d) for d in dkim_domains]}


def has_mx(domain: str) -> bool | None:
    """True/False if DNS answers, None if DNS is unavailable."""
    try:
        import dns.resolver

        dns.resolver.resolve(domain, "MX", lifetime=4)
        return True
    except Exception as e:  # noqa: BLE001
        name = type(e).__name__
        if name in ("NXDOMAIN", "NoAnswer"):
            return False
        return None


@dataclass
class Verification:
    score: int | str  # int 0-100 or "NA"
    label: str
    reasons: list[str] = field(default_factory=list)
    sender: str = ""
    sender_domain: str = ""
    official_domain: str = ""

    def as_dict(self) -> dict:
        return {
            "score": self.score,
            "label": self.label,
            "reasons": self.reasons,
            "sender": self.sender,
            "sender_domain": self.sender_domain,
            "official_domain": self.official_domain,
        }


def label_for(score: int) -> str:
    for floor, name in LABELS:
        if score >= floor:
            return name
    return LABELS[-1][1]


def verify_sender(
    inbound: list[Message],
    brand_name: str,
    official_domain: str | None,
    official_domain_source: str,
    agency_domain: str | None,
    red_flags: list[str],
    platform_domains: set[str],
    check_dns: bool = True,
) -> Verification:
    """Score the brand-side sender(s) of a thread.

    inbound: messages in the thread NOT sent by the account owner, oldest first.
    """
    if not inbound:
        return Verification("NA", "No inbound messages", ["Thread has no messages from the brand side."])

    first = inbound[0]
    sender_dom = registrable(first.from_domain)
    official = registrable(official_domain or "")
    agency = registrable(agency_domain or "")
    platforms = {registrable(p) for p in platform_domains}
    reasons: list[str] = []
    score = 50

    v = Verification(0, "", reasons, first.from_email, sender_dom, official)

    # --- Signals that apply even without a known brand domain -------------
    auth = parse_auth(first.auth_results)
    flag_penalty = min(30, 10 * len(red_flags))
    if red_flags:
        reasons.append(f"Content red flags (-{flag_penalty}): " + "; ".join(red_flags))

    if not official:
        # Nothing trustworthy to compare the sender against.
        extra = []
        if sender_dom in FREEMAIL:
            extra.append(f"Sender uses a free email provider ({sender_dom}).")
        if auth["spf"] == "fail" or auth["dkim"] == "fail" or auth["dmarc"] == "fail":
            extra.append("Email failed SPF/DKIM/DMARC authentication.")
        v.score = "NA"
        v.label = "NA (brand domain unknown)"
        v.reasons = ["Could not determine the brand's official domain, so the sender cannot be matched."] + extra + reasons
        return v

    # --- Core check: does the sender domain match the brand? --------------
    official_label = _label_part(official)
    sender_label = _label_part(sender_dom)

    if sender_dom == official:
        score += 35
        reasons.append(f"Sender domain {sender_dom} matches the brand's official domain (+35).")
    elif sender_dom in platforms:
        score += 10
        reasons.append(
            f"Sent through creator platform {sender_dom} (+10). Confirm the campaign inside the platform itself, not via email links."
        )
    elif agency and sender_dom == agency:
        score += 5
        reasons.append(
            f"Sent by agency domain {sender_dom}, not {official} (+5). Confirm the agency actually represents the brand."
        )
    elif sender_dom in FREEMAIL:
        score -= 30
        reasons.append(f"Brand pitch sent from a free email account ({sender_dom}) instead of {official} (-30).")
    else:
        dist = _levenshtein(sender_label, official_label)
        tokens = _brand_tokens(brand_name) | ({official_label} if len(official_label) >= 4 else set())
        if dist and dist <= 2 and len(official_label) >= 4:
            score -= 40
            reasons.append(f"Typosquat: {sender_dom} is {dist} character(s) off from {official} (-40).")
        elif any(t in sender_label for t in tokens):
            score -= 30
            reasons.append(f"Lookalike domain: {sender_dom} uses the brand name but is not {official} (-30).")
        else:
            score -= 20
            reasons.append(f"Sender domain {sender_dom} does not match brand domain {official} (-20).")

    if official_domain_source == "email_only":
        score -= 5
        reasons.append("Official domain came only from the email itself, not independent knowledge (-5).")

    # --- Email authentication ---------------------------------------------
    if auth["dmarc"] == "pass" or (auth["dkim"] == "pass" and sender_dom in auth["dkim_domains"]):
        score += 10
        reasons.append("Passed DMARC/DKIM authentication for the sender domain (+10).")
    if "fail" in (auth["spf"], auth["dkim"], auth["dmarc"]):
        score -= 25
        reasons.append(f"Authentication failure (spf={auth['spf']}, dkim={auth['dkim']}, dmarc={auth['dmarc']}) (-25).")

    # --- Header tricks ----------------------------------------------------
    if first.reply_to:
        rt = registrable(first.reply_to.rsplit("@", 1)[-1])
        if rt and rt != sender_dom:
            score -= 20
            reasons.append(f"Reply-To goes to a different domain ({rt}) than the sender (-20).")

    display = (first.from_name or "").lower()
    if official_label and official_label in display.replace(" ", "") and sender_dom != official and sender_dom not in platforms:
        score -= 10
        reasons.append("Display name claims the brand but the address is not on the brand domain (-10).")

    # --- Sender switching mid-thread (possible thread hijack) -------------
    other = {registrable(m.from_domain) for m in inbound[1:]} - {sender_dom, official, agency, ""} - platforms
    if other:
        score -= 15
        reasons.append(f"Later messages came from other domain(s): {', '.join(sorted(other))} (-15).")

    # --- DNS sanity ---------------------------------------------------------
    if check_dns and sender_dom not in FREEMAIL:
        mx = has_mx(sender_dom)
        if mx is False:
            score -= 15
            reasons.append(f"{sender_dom} has no mail (MX) records (-15).")

    score -= flag_penalty
    score = max(0, min(100, score))
    v.score = score
    v.label = label_for(score)
    return v
