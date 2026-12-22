"""Sender check: does the sender's address really belong to the brand, and does the email ask for
something a real brand would not?

What the emails show about their sender is read once and kept with the deal ("checks"). The score
(0 to 100, or "NA" when the brand's site is not known), the label and the reasons follow from it by
fixed rules, and are worked out again each time the pages are built, so better rules count for saved
deals too. No AI is involved: the same email always gets the same result.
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


# Everyday words: sharing one of these with a brand's name does not make an address a lookalike.
_EVERYDAY = set("""inc llc corp company group brand brands official team beauty skin skincare cosmetics cosmetic health global home
    color studio studios media agency creator creators collab creative shop store world life care labs style fashion jewelry
    wear music video photo app apps online korea seoul international the and""".split())


def _plain(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _names(brand_name: str) -> set[str]:
    """The whole brand name and its longer own words, without spaces: what a lookalike address would contain."""
    own = {w for w in re.findall(r"[a-z0-9]+", (brand_name or "").lower()) if len(w) >= 4}
    return {n for n in own | {_plain(brand_name)} if len(n) >= 3 and n not in _EVERYDAY}


def _uses(names: set[str], label: str) -> bool:
    """'nike' in 'nike-creators'. A name of three letters has to be a word of its own: 'kv2-collaborators'."""
    return any(n in _plain(label) if len(n) >= 4 else n in label.split("-") for n in names)


def _misspells(name: str, label: str) -> bool:
    """'nlke' for 'nike', 'duchessmoly' for 'duchessmolly': almost the name, but not quite."""
    return len(name) >= 4 and 0 < _levenshtein(_plain(label), name) <= (1 if len(name) < 7 else 2)


def _hides(name: str, label: str) -> bool:
    """'mstulllyswim' for 'mstully': almost the name, with something added."""
    label = _plain(label)
    return len(name) >= 7 and any(_levenshtein(label[i:i + n], name) <= 1 for n in (len(name) - 1, len(name), len(name) + 1)
                                  for i in range(len(label) - n + 1))


def _is_agency(domain: str, agency: str, agency_name: str | None) -> bool:
    """The agency's own address, or another one that carries its name (softglowamerica.com for Softglow, softglow.ai)."""
    if domain and domain == agency or len(_plain(agency_name)) >= 4 and _plain(agency_name) == _plain(domain):  # an agency called "Talent.co"
        return True
    names = {_label_part(agency), _plain(agency_name)} | {w for w in re.findall(r"[a-z0-9]+", (agency_name or "").lower()) if len(w) >= 5}
    return any(len(n) >= 4 and n not in _EVERYDAY and n in _label_part(domain) for n in names)


def gmail_check(auth: str, sender_domain: str) -> tuple[str, str]:
    """Did Gmail confirm that the email came from the domain it names? "pass", "fail" or "" (nothing to go by), and the results."""
    auth = re.sub(r'"[^"]*"|\([^()]*\)', " ", (auth or "").lower())  # words in quotes or brackets are not results
    got, confirmed = {}, False
    for part in auth.split(";"):
        if not (m := re.match(r"\s*(spf|dkim|dmarc)=(\w+)", part)):
            continue
        key, result = m.groups()
        got.setdefault(key, result)
        if result == "pass" and key != "dmarc":
            named = re.findall(r"(?:header\.[id]|smtp\.mailfrom)=(\S+)", part)
            confirmed |= any(registrable(x.rsplit("@", 1)[-1]) == sender_domain for x in named)
    results = ", ".join(f"{k}={got.get(k, 'none')}" for k in ("spf", "dkim", "dmarc"))
    if got.get("dmarc") == "pass" or confirmed:
        return "pass", results
    if got.get("dmarc") == "fail" or {got.get("spf"), got.get("dkim")} & {"fail", "softfail"}:
        return "fail", results
    return "", results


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


# What a pitch asks for. Claude notes anything it finds odd in red_flags; only these are signs of a scam, a generic
# greeting or a missing price is not.
_WHO = r"(?:the )?(?:creators?|you|influencers?)"
_BUY = r"(?:pay|buy|purchase|order|deposit|cover|advance|send money)"
_MONEY = [
    rf"\b(?:must|has to|have to|needs? to|(?:asked|required|expected|told) to|{_WHO} to)\s+(?:first\s+|also\s+)?{_BUY}\b",
    r"\bcreator (?:pays|buys|purchases|orders)\b",
    r"\b(?:ask|request|requir|demand|charg|collect)\w*\b[^.;]{0,30}\b(?:upfront|up-front|up front|advance|shipping|delivery|platform|registration|"
    r"sign-?up|joining|membership|subscription|activation|processing|training|application|security|refundable|customs|verification|\$ ?\d[\d,.]*)"
    r"\s+(?:(?:shipping|platform|registration|membership|joining|refundable|customs|upfront)\s+)*(?:fee|deposit|payment|charge|cost)s?\b",
    r"\basks? for (?:a |an |the |small |one-time )*(?:fee|deposit|payment|money)\b(?!\s+(?:details?|info\w*|method|email|terms|rates?))",
    r"\b(?:fee|deposit|purchase) (?:is )?(?:required|needed)\b",
    r"\b(?:membership|platform|registration|joining|sign-?up|activation) fee\b",
    r"\b(?:buy|purchas|order)\w*\b[^.;]{0,60}\breimburs",
]
_CRYPTO = [r"\b(?:crypto\w*|bitcoin|btc|usdt|ethereum|gift ?cards?|nfts?)\b"]
_FILES = [r"\.(?:exe|zip|rar|7z|scr|msi|apk|dmg|iso|bat|lnk)\b",
          r"\b(?:install|run|execute|download|open)\w*\b[^.;]{0,30}\b(?:software|program|executable|attachment|archive|extension|file)s?\b", r"\bmalware\b|\bvirus\b"]
_LOGINS = [r"\b(?:passwords?|log-?in (?:details?|info\w*|credentials?|codes?)|credentials|2fa|two-factor|(?:verification|one-time|security|backup) codes?|"
           r"seed phrase|private keys?)\b",
           r"\baccess to (?:the |your |their )?(?:creator'?s? )?(?:instagram|tiktok|facebook|meta|youtube|google|social(?: media)?|email) accounts?\b",
           r"\blog ?in with (?:instagram|facebook|tiktok|google)\b"]
_SAID = [r"\bscams?\b|\bfraud\w*|\bphish\w*|\bimpersonat\w*|\bspoof\w*"]
_IDENTITY = [r"\bpassport\b|\b(?:government|national|photo)[- ](?:issued )?id\b|\bid card\b|\bdriver'?s? licen[cs]e\b|\bsocial security\b|\bssn\b"]
_BANK = [r"\bbank(?:ing)?\b[^.;]{0,20}\b(?:details?|info\w*|account|certificate|statement)\b|\brouting number\b|\btax id\b"]
_ODD = [r"\b(?:unusually|unrealistically|suspiciously|implausibly|excessively|abnormally|extraordinarily)\s+(?:high|large|generous)\b",
        r"\btoo good to be true\b|\bunrealistic\w* (?:pay|rate|fee|earnings|income|compensation)\b|\b(?:far|wildly) (?:above|out of line)\b|\bout of line with\b",
        r"\bwithin (?:the next )?(?:\d+|a few|one|two|three)[ -]?hours?\b|\b(?:12|24|48)[- ]?hours?\b"]


def _any(patterns: list[str]) -> re.Pattern:
    return re.compile("|".join(patterns), re.I)


_STRONG, _PERSONAL, _SOFT_BANK, _SOFT = _any(_MONEY + _CRYPTO + _FILES + _LOGINS + _SAID), _any(_IDENTITY), _any(_BANK), _any(_ODD)
_NOT = re.compile(r"^\s*(?:no|none|not)\b(?!.*\b(?:but|and|yet)\b)", re.I)  # "No fee required"


def signs(red_flags: list[str] | None, accepted: bool = False) -> list[tuple[bool, str]]:
    """The scam signs among Claude's remarks, each with whether it is a strong one. After you accept a deal the brand
    needs your payment details, so asking for them says nothing then."""
    out = []
    for f in red_flags or []:
        if not isinstance(f, str) or not f.strip() or _NOT.search(f):
            continue
        personal, bank = _PERSONAL.search(f), _SOFT_BANK.search(f)
        if accepted and (personal or bank):
            continue
        if _STRONG.search(f) or personal:
            out.append((True, f.strip().rstrip(".")))
        elif bank or _SOFT.search(f):
            out.append((False, f.strip().rstrip(".")))
    return out


@dataclass
class Verification:
    score: int | str  # int 0-100 or "NA"
    label: str
    reasons: list[str] = field(default_factory=list)  # what counts most first
    sender: str = ""
    sender_domain: str = ""
    official_domain: str = ""
    checks: dict = field(default_factory=dict)
    against: str = ""  # what speaks against the sender, for the warning

    def as_dict(self) -> dict:
        return {
            "score": self.score,
            "label": self.label,
            "reasons": self.reasons,
            "sender": self.sender,
            "sender_domain": self.sender_domain,
            "official_domain": self.official_domain,
            "checks": self.checks,
            "against": self.against,
        }


def label_for(score: int) -> str:
    for floor, name in LABELS:
        if score >= floor:
            return name
    return LABELS[-1][1]


def _rate(sender: str, checks: dict, brand_name: str, official_domain: str | None, source: str | None, agency_domain: str | None,
          agency_name: str | None, red_flags: list[str] | None, accepted: bool, platform_domains: set[str]) -> Verification:
    """The rules."""
    dom, official, agency = registrable(sender.rsplit("@", 1)[-1]), registrable(official_domain or ""), registrable(agency_domain or "")
    platforms = {registrable(p) for p in platform_domains}
    label, known, gmail = _label_part(dom), source == "known", checks.get("gmail") or ""
    names, their = _names(brand_name), _is_agency(dom, agency, agency_name)
    site, agency_id = _plain(_label_part(official)), _plain(agency_name) + " " + _plain(_label_part(agency))
    if their and not any(n in agency_id for n in names):  # a company with a name of its own
        names = {n for n in names | {site} if n not in agency_id}
    else:
        names = names | {site}
    whole = {n for n in names if n in (_plain(brand_name), site) and (len(n) >= 7 or not their)}
    lookalike = _uses(names, label)
    misspelled = not _uses(whole, label) and (any(_misspells(n, label) for n in whole) or not lookalike and any(_hides(n, label) for n in whole))
    found = signs(red_flags, accepted)
    strong = any(s for s, _ in found)
    points: list[tuple[int, str]] = [(-40 if s else -15, f"Warning sign: {text}.") for s, text in found]
    ours = {official, agency} | platforms  # addresses that belong in the conversation

    if not official:
        # Nothing trustworthy to compare the sender against: only what the email asks for counts.
        reasons = [t for _, t in points]
        if dom in FREEMAIL and not accepted:
            reasons.append(f"Sent from a free email account ({dom}).")
        if gmail == "fail" and not accepted:
            reasons.append(f"Gmail could not confirm that the email came from {dom}.")
        name = "Likely scam" if strong else "Suspicious" if len(reasons) > len(points) or len(points) > 1 else "NA (brand domain unknown)"
        reasons.append("The brand's own site is not known, so the sender could not be matched to it.")
        return Verification("NA", name, reasons, sender, dom, official, checks, " ".join(reasons[:3]))

    # --- Whose address is it? ---------------------------------------------
    own, middleman = dom == official, False
    if own and gmail == "fail":
        points.append((-40 if known else -25, f"The address says {dom}, but Gmail could not confirm that the email came from there."))
    elif own:
        points.append((35, f"Sent from the brand's own address, {dom}."))
        if not known:
            points.append((-5, "The brand's site is only known from the email itself."))
    elif dom in platforms:
        middleman = True
        points.append((10, f"Sent through the creator platform {dom}. Confirm the campaign on the platform itself, not through links in the email."))
    elif dom in FREEMAIL:
        points.append((-30 if known else -20, f"Sent from a free email account ({dom}), not from the brand's site, {official}."))
    elif misspelled:
        points.append((-40 if known else -30, f"Misspelled address: {dom} is almost the brand's name, but its site is {official}."))
    elif lookalike:
        points.append((-30 if known else -20, f"Lookalike address: {dom} uses the brand's name but is not its site, {official}."))
    elif their:
        middleman = True
        points.append((5, f"Sent by an agency ({agency_name or dom}), not from the brand's site, {official}."))
    else:
        points.append((-20 if known else -10, f"Sent from {dom}, not from the brand's site, {official}."))

    # --- Did it really come from there? -------------------------------------
    if gmail == "pass" and dom not in FREEMAIL and (own or not misspelled):  # coming from gmail.com or nlke.com says nothing for the brand
        points.append((10, f"Gmail confirmed that the email came from {dom}."))
    elif gmail == "fail" and not own:
        points.append((-25, f"Gmail could not confirm that the email came from {dom}."))

    # --- Other oddities -----------------------------------------------------
    back = checks.get("reply_to")
    if back and back not in ours and not _is_agency(back, agency, agency_name):
        points.append((-20, f"Replies go to a different address ({back})."))
    if checks.get("claims_brand") and not (own or middleman or lookalike or misspelled):
        points.append((-10, "The sender's name says it is the brand."))
    if other := [d for d in checks.get("later_from") or [] if d not in ours | {dom} and not _is_agency(d, agency, agency_name)]:
        points.append((-15, f"Later emails came from another address ({', '.join(other)})."))
    if checks.get("no_mail_server"):
        points.append((-15, f"{dom} has no mail server, so a reply may reach nobody."))
    if accepted:
        points.append((30, "You have already accepted a deal from this sender."))

    score = max(0, min(100, 50 + sum(n for n, _ in points)))
    if strong:
        score = min(score, 39)  # whoever sent it
    points.sort(key=lambda x: x[0])
    return Verification(score, label_for(score), [t for _, t in points], sender, dom, official, checks,
                        " ".join([t for n, t in points if n < -5][:3]))


def verify_sender(
    inbound: list[Message],
    brand_name: str,
    official_domain: str | None,
    official_domain_source: str,
    agency_domain: str | None,
    red_flags: list[str],
    platform_domains: set[str],
    check_dns: bool = True,
    agency_name: str | None = None,
) -> Verification:
    """Score the brand-side sender(s) of a thread.

    inbound: messages in the thread NOT sent by the account owner, oldest first.
    """
    if not inbound:
        return Verification("NA", "No inbound messages", ["Thread has no messages from the brand side."])
    first = inbound[0]
    dom, official = registrable(first.from_domain), registrable(official_domain or "")
    gmail, results = gmail_check(first.auth_results, dom)
    back = registrable(first.reply_to.rsplit("@", 1)[-1]) if first.reply_to else ""
    checks = {
        "gmail": gmail, "gmail_results": results,
        "reply_to": back if back != dom else "",
        "claims_brand": any(len(n) >= 3 and n in _plain(first.from_name) for n in (_label_part(official), _plain(brand_name))),
        "later_from": sorted({registrable(m.from_domain) for m in inbound[1:]} - {dom, ""}),
        "no_mail_server": check_dns and dom not in FREEMAIL and has_mx(first.from_domain) is False
                          and (first.from_domain == dom or has_mx(dom) is False),
    }
    return _rate(first.from_email, {k: v for k, v in checks.items() if v}, brand_name, official_domain, official_domain_source, agency_domain,
                 agency_name, red_flags, False, platform_domains)


def _old_checks(v: dict, sender_domain: str) -> dict:
    """What the emails showed, from the reasons that were saved before "checks" was."""
    text = " ".join(v.get("reasons") or [])
    failed = re.search(r"Authentication failure \(([^)]*)\)", text)
    back = re.search(r"Reply-To goes to a different domain \(([^)]*)\)", text)
    later = re.search(r"Later messages came from other domain\(s\): (.*?) \(-", text)
    checks = {
        "gmail": "pass" if "Passed DMARC" in text else "fail" if failed or "failed SPF" in text else "",
        "gmail_results": failed[1] if failed else "",
        "reply_to": back[1] if back else "",
        "claims_brand": "Display name claims the brand" in text,
        "later_from": later[1].split(", ") if later else [],
        "no_mail_server": f"{sender_domain} has no mail (MX) records" in text,  # the site was looked up, not the part before it
    }
    return {k: x for k, x in checks.items() if x}


def accepted_deal(r: dict) -> bool:
    return any(d.get("creator_accepted") == "Accepted" for d in [d for d in r.get("deals") or [] if isinstance(d, dict)] or [r])


def recheck(r: dict, platform_domains: set[str], partners: set[str] = frozenset()) -> dict:
    """The sender check of a saved thread by today's rules, from what was saved with it (nothing is read again)."""
    v = r.get("verification") or {}
    if not v.get("sender"):
        return v
    host = v["sender"].rsplit("@", 1)[-1]
    checks = v["checks"] if "checks" in v else _old_checks(v, host)
    return _rate(v["sender"], checks, r.get("brand_name") or "", r.get("official_domain"), r.get("official_domain_source"), r.get("agency_domain"),
                 r.get("agency_name"), r.get("red_flags"), accepted_deal(r) or registrable(host) in partners, platform_domains).as_dict()


def recheck_all(records: list[dict], platform_domains: set[str]) -> list[dict]:
    """The saved threads, each rated by today's rules. Someone you accepted a deal from is trusted in their other emails too."""
    partners = {registrable(((r.get("verification") or {}).get("sender") or "").rsplit("@", 1)[-1]) for r in records if accepted_deal(r)} - FREEMAIL - {""}
    return [{**r, "verification": recheck(r, platform_domains, partners)} for r in records]
