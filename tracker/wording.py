"""Deal texts in the reader's own words.

Older notes say "the creator" or "ME #17" (the creator's own email, number 17 of the thread) where newer ones say "you".
`to_you` changes that when a page is built; the saved notes stay as they are. Words in quotation marks are somebody's exact
words, so they stay too, and so do creators in general ("a creator agency", "the creator program", "per creator")."""
import re

YOU, YOUR = "\x01", "\x02"  # stand for "you" and "your" until the words around them fit

_QUOTED = re.compile(r'"[^"]*"|“[^”]*”')
# Email numbers: "(#6, #7)", "ME #17", "Kim #16 said", "On #3 (Oct 15)", and "#7 " at the start of a statement
_REFS = re.compile(r"\s*\(#\d+(?:[-–]#?\d+)?(?:(?:, ?| and |/)#\d+(?:[-–]#?\d+)?)*\)|(?<=\()#\d+, ")
_ME_REF = re.compile(r"\bME #\d+")
_NAME_REF = re.compile(r"\b([A-Z][a-z]+) #\d+(?=:| (?:said|says|asked|offered|confirmed|agreed|sent)\b)")
_DATED_REF = re.compile(r"#\d+ \(([A-Z][a-z]{2,8} \d{1,2})\)")
_LEAD_REF = re.compile(r"(?:^|(?<=; ))#\d+(?:(?:,| and|/|-|–)\s*#?\d+)* (?=[a-z]|ME\b|[A-Z][a-z]+ [a-z]+ed\b)")

# A handle or a first name right after "creator" or "ME" says who that is: "creator winterscopex", "ME (Winter)"
_NAMED = re.compile(r"\b([Cc]reator|ME)\b(?:(?: \((?:@?\w+|Winter Scopex)\)| [\"“]?@?[Ww]inter(?: ?scopex|\w*)\b[\"”]?| WINTER\b(?: SCOPEX\b)?))+")

_ADVERB = r"(?:also|never|then|first|later|originally|once|already|always|only|now|still|just|currently|initially|previously)"
_PRESENT = (r"(?:accepts|agrees|applies|asks|buys|chooses|completes|confirms|covers|creates|declines|delivers|drives|earns|enjoys|features|"
            r"films|follows|gets|gives|goes|joins|keeps|likes|links|makes|mentions|needs|offers|orders|pays|picks|posts|prefers|promotes|provides|"
            r"quotes|receives|records|registers|replies|requests|retains|reviews|says|selects|sends|shares|shows|signs|styles|submits|tags|takes|"
            r"tests|tries|uploads|uses|wants|wears|works|writes)")
_PAST = (r"(?:[a-z]+ed|bought|chose|did|gave|got|had|has|have|held|kept|made|met|paid|put|read|said|sat|saw|sent|told|took|was|went|were|wrote)")
_HELPER = r"(?:is|are|does|do|can|could|may|might|must|should|will|would|not|away|open|flexible|interested|available|using|choose|confirm)"
_LINK = (r"(?:about|after|again|and|as|at|because|before|but|by|directly|during|for|from|if|in|on|once|or|plus|through|to|twice|until|via|when|"
         r"while|with|within|yet|three)")
_PERSON_NEXT = rf"(?=$|\.(?!\w)|[,;:)]|'s\b| (?:{_ADVERB} )*(?:{_PRESENT}|{_PAST}|{_HELPER}|{_LINK})\b)"
# What may stand before "creator" without an article when it means the creator: "invited creator to", "reply from creator"
_BEFORE = (r"(?:after|agreed|allows?|and|approached|as|[Aa]sk(?:s|ed|ing)?|at|because|before|but|by|contact(?:s|ed)?|emailed|features?|featuring|follow(?:s|ed)?|"
           r"for|from|gave|gets|gives?|help(?:s|ing)?|if|in|into|invit(?:es?|ed|ing)|lets?|offer(?:s|ed)?|on|once|pa(?:id|ys?)|pick(?:s|ed)?|"
           r"re(?:presents?|presenting|imburses?|quires?)|select(?:s|ed)?|sends?|sent|since|so|that|then|thinks?|through|to|told|unless|until|"
           r"via|wants?|wanted|when|where|whether|while|with)")
_START = r"(?:^|(?<=[.;:,!?(\n] )|(?<=[(\n])|(?<=\d )|(?<=\d\) ))"
# "the creator program", "the creator partnerships team": creators in general
_GENERAL = (r"(?: (?:accounts?|agenc\w+|apps?|applications?|badges?|briefs?|campaigns?|codes?|collabs?|collaborations?|communit\w+|content|dashboard|deals?|economy|"
            r"events?|fees?|forms?|funds?|growth|guides?|house|hub|invites?|kits?|labs?|links?|lounge|management|managers?|marketing|marketplaces?|"
            r"network\w*|opportunit\w+|outreach|partners?|partnerships?|payments?|payouts?|platforms?|pool|portal|programs?|programme|relations|rosters?|"
            r"scouts?|selection|spaces?|tasks?|teams?|tiers?|tools?|workspace)\b)")
_HAVE = r"(?:reply|response|acceptance|confirmation|approval|answer|quote|rates?|availability|counter|counter-?offer|counter-proposal)"

_ON_FILE = r"(?:contact|details|email|info|information|media kit|name|profile|rates?)"  # what a brand keeps of the creator's
_SHOWS_HER = r"(?=$|[.,;:)]| (?:to|on|for|in|at|about|with|by|and|if|whether|when|via|through|directly|again|a|an|the|some|\$?\d+|monetize|grow|sell|build|create|make|get|reach)\b)"
_REPORTS = r"(?:said|says|asked|asks|will|offered|confirmed|replied|wrote|sent|is|was|has|explained|added)"

_AGREE = {"has": "have", "is": "are", "was": "were", "does": "do", "hasn't": "haven't", "isn't": "aren't", "wasn't": "weren't", "doesn't": "don't"}
_VERB = rf"(?:has|is|was|does|hasn't|isn't|wasn't|doesn't|{_PRESENT})"
_NO_VERB = r"(?:as|across|always|besides|its|less|perhaps|plus|this|towards|unless|us)"
_SUBJECT = re.compile(r"(?:^|[.;:,(]\s*|\d |\b(?:after|and|because|before|but|if|once|said|says|since|so|that|unless|until|when|whether|while) )$")
_OBJECT = re.compile(r"\b(?:from|to|with|by|for|of|on|about|asked|asks|invited|invites|via|through) $")
# After these, a later "and offers $500" belongs to the sentence's own subject: "asks if you are free and offers $500"
_ASIDE = re.compile(r"\b(?:after|because|before|if|once|since|unless|until|when|where|whether|while) $", re.I)
_MODAL = re.compile(rf"(?: {_ADVERB})* (?:can|could|did|may|might|must|should|will|would)\b")
# Another subject takes over: "..., and the brand pays", "which includes"
_NEW_SUBJECT = re.compile(r"[.;:()]|\b(?:which|that|who|where|whose)\b|(?:,| and| but| while| so| if| when| once| after| because) "
                          rf"(?:(?:the|its|their) \w+|brand|agency|[A-Z]\w+) (?:{_VERB}|{_PAST}|will|would)\b")


def _base(verb: str) -> str:
    if verb in _AGREE:
        return _AGREE[verb]
    if verb == "focuses":
        return "focus"
    if verb.endswith("ies"):
        return verb[:-3] + "y"
    return verb[:-2] if re.search(r"(?:ss|sh|ch|x|zz|o)es$", verb) else verb[:-1]


def _mark(text: str) -> str:
    """Put the markers where the text means the creator."""
    text = re.sub(r"\bME's\b", YOUR, text)
    text = re.sub(r"(?<!, )\bME\b|\bME\b(?![.,;)]|$)", YOU, text)
    text = re.sub(rf"\b([Nn]o|[Ww]ithout|[Aa]waiting|[Pp]ending) (?:the )?creator ({_HAVE})\b", rf"\1 \2 from {YOU}", text)
    text = re.sub(rf"{_START}Creator (?={_HAVE}\b)", YOUR + " ", text)
    text = re.sub(rf"\b(for|wants?|needs?|requires?|requested|share) creator (?=(?:confirmation|approval|availability|rates?)\b)", rf"\1 {YOUR} ", text)
    text = re.sub(r"\b[Tt]he creator's\b", YOUR, text)
    text = re.sub(r"(?<!\ba )(?<!\beach )(?<!\bany )(?<!\bevery )(?<!\bother )(?<!\bUGC )(?<!\bcontent )\b[Cc]reator's\b", YOUR, text)
    text = re.sub(rf"\b[Tt]he creator\b(?!{_GENERAL})", YOU, text)
    creator = rf"(?:{_START}|\b({_BEFORE}) )[Cc]reator\b"
    for rx, words in ((r"(?= (?:asked to|asked for (?:a |an |their )?(?:availability|quotes?|rates?))\b)", YOU + " are"),  # in short: "is asked to"
                      (r"(?= (?:not accepted|told details)\b)", YOU + " were"), (rf"{_PERSON_NEXT}(?!{_GENERAL})", YOU)):
        text = re.sub(creator + rx, lambda m: (m[1] + " " if m[1] else "") + words, text)
    return re.sub(rf"{YOU} (?=(?:available|away|flexible|interested|open)\b)", YOU + " are ", text)


def _mark_name(text: str) -> str:
    """In a text about "the creator", "Winter" is the same person (but not in "Winter package")."""
    text = re.sub(rf"\b({_BEFORE}|cold-emailed) Winter(?: [Ss]copex)?\b(?: \(@?\w+\))?{_PERSON_NEXT}", rf"\1 {YOU}", text)
    return re.sub(rf"\b({_BEFORE}) Winter(?: [Ss]copex)?'s\b", rf"\1 {YOUR}", text)


def _statements(text: str) -> str:
    """Fix the words around the markers, one statement at a time."""
    out, about_you = [], False
    for part in re.split(r"(?<=[.;!?])(?= )", text):
        if about_you:  # "The creator has not accepted; she had asked for the budget"
            part = re.sub(r"^ [Ss]he\b", " " + YOU, part)
        about_you = bool(re.match(rf"\s*{YOU}", part))
        out.append(_agree(_pronouns(part)))
    return "".join(out)


def _pronouns(sentence: str) -> str:
    """"She" and "her" after the creator in one sentence are the creator, unless somebody else speaks in between."""
    first = min((i for i in (sentence.find(YOU), sentence.find(YOUR)) if i >= 0), default=-1)
    if first < 0:
        return sentence
    other = re.search(rf"\b[A-Z][a-z]+ {_REPORTS}\b", sentence[first:])
    end = first + other.start() if other else len(sentence)
    part = sentence[first:end]
    part = re.sub(r"\bshe\b", YOU, part)
    part = re.sub(r"\bherself\b", "yourself", part)
    part = re.sub(r"\bhers\b", "yours", part)
    part = re.sub(rf"\bher\b{_SHOWS_HER}", YOU, part)
    part = re.sub(r"\bher\b", YOUR, part)
    return sentence[:first] + part + sentence[end:]


def _agree(sentence: str) -> str:
    """"You has" is "you have", also for the verbs that follow: "you receive a kit and post one Reel"."""
    sentence = re.sub(rf"\b([Hh]as|[Ii]s|[Ww]as|[Dd]oes) (?={YOU})", lambda m: (m[1][0] + _AGREE[m[1].lower()][1:] if m[1].lower() != "is"
                                                                              else ("A" if m[1][0] == "I" else "a") + "re") + " ", sentence)
    out, at = "", 0
    for m in re.finditer(YOU, sentence):
        if m.start() < at or _OBJECT.search(sentence[:m.start()]):
            continue
        out += sentence[at:m.end()]
        rest = sentence[m.end():]
        stop = _NEW_SUBJECT.search(rest)
        clause = rest[:stop.start()] if stop else rest
        nxt = clause.find(YOU)
        clause = clause[:nxt] if nxt >= 0 else clause
        any_verb = rf"{_VERB}|(?!{_NO_VERB}\b)[a-z]{{3,}}s" if _SUBJECT.search(sentence[:m.start()]) else _VERB
        fixed = re.sub(rf"^((?: {_ADVERB})*) ({any_verb})(?!\w)", lambda v: f"{v[1]} {_base(v[2])}", clause)
        if not (_ASIDE.search(sentence[:m.start()]) or _MODAL.match(clause)):
            fixed = re.sub(rf"((?:,| and|, and| or| but)(?: {_ADVERB})*) ({_VERB})(?!\w)", lambda v: f"{v[1]} {_base(v[2])}", fixed)
        out += fixed
        at = m.end() + len(clause)
    return out + sentence[at:]


def to_you(text, numbered: bool = False):
    """The text with "the creator" and "ME" as "you". `numbered`: the text is the list of emails, whose numbers stay."""
    if not isinstance(text, str) or not text:
        return text
    named = _NAMED.sub(r"\1", text.replace('\\"', '"'))
    quotes = []
    body = _QUOTED.sub(lambda m: quotes.append(m[0]) or f"\x00{len(quotes) - 1}\x00", named)
    body = _ME_REF.sub("ME", body)
    if not numbered:
        body = _DATED_REF.sub(r"\1", _NAME_REF.sub(r"\1", _REFS.sub("", body)))
        lead = _LEAD_REF.sub("", body)
        body = lead[:1].upper() + lead[1:] if lead[:12] != body[:12] else lead
    marked = _mark(body)
    if YOU in marked or YOUR in marked:
        marked = _statements(_mark_name(marked))
        marked = re.sub(rf"\b(keep|kept|adds?|added|saves?|saved) her (?={_ON_FILE}\b)", rf"\1 {YOUR} ", marked)
        marked = re.sub(rf"({YOU} (?:are asked )?to (?:give|name|offer|propose|provide|quote|send|share|state|submit)) their\b", rf"\1 {YOUR}", marked)
        # "You" at the start of a sentence, "you" everywhere else
        marked = re.sub(rf"(^|[.!?\n] ?)({YOU}|{YOUR})", lambda m: m[1] + ("You" if m[2] == YOU else "Your"), marked)
        marked = marked.replace(YOUR, "your").replace(YOU, "you")
    elif body == named:
        return text
    return re.sub(r"\x00(\d+)\x00", lambda m: quotes[int(m[1])], marked)
