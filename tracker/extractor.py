"""Use Claude to decide whether a thread is a brand deal and pull out the details."""
from __future__ import annotations

import json
import os
import re

SYSTEM = """You review email threads for a content creator and track brand sponsorship / partnership / collaboration deals.

Rules:
- Only mark is_partnership=true when a company (or an agency/platform acting for one) is proposing, negotiating, or running a paid, gifted, affiliate, ambassador, UGC, or event collaboration with the creator. Newsletters, receipts, generic marketing blasts, job applications, and platform notifications are NOT partnerships.
- The thread may contain a PREVIOUS RECORD from earlier runs. Keep earlier facts unless newer messages change them. Newer messages win on conflicts.
- Never invent numbers, dates, or deliverables. Use null or [] when not stated.
- official_domain is the brand's real website domain. For a brand you know, use your own knowledge (official_domain_source="known"), even if the email uses a different domain. Only fall back to a domain shown in the email (official_domain_source="email_only") if you do not know the brand. If neither, null with source "unknown". Do not just copy the sender's domain unless it genuinely is the brand's domain.
- red_flags: concrete scam indicators only, e.g. asks the creator to pay a fee or buy product first, crypto or gift card payment, asks to download/run a file or install software, asks for login/2FA/bank details, pressure to act within hours, compensation wildly out of line with the ask, vague or nonexistent brand, links to a different brand's domain. Short phrases.
- creator_accepted is about whether the CREATOR (messages marked "ME (the creator)") has agreed to the deal. Be strict:
  * "Accepted" ONLY if a message from ME explicitly agrees to BOTH the compensation AND the deliverables as last proposed (e.g. "Sounds good, $800 for 1 Reel and 3 Stories works for me", or signing/returning the contract), OR ME proposed specific price and deliverables and the brand then accepted those exact terms without changes. If any later message from either side changes price, deliverables or usage rights and ME has not re-confirmed, it is NOT accepted.
  * Actions also count as acceptance, even if the original "yes" message is not shown: ME delivered the agreed content, the content was approved or posted, ME signed or returned the contract, or ME invoiced for the agreed terms. Use the earliest such message for accepted_date and say what happened in acceptance_evidence (e.g. "Delivered 2 UGC videos; invoiced $1,000").
  * Interest, questions, sending a rate card, asking for a brief, or the brand saying "we'd love to work with you" are NOT acceptance.
  * "Counter-offered": ME proposed different terms and the brand has not accepted them unchanged. "Declined": ME or the brand turned it down. Otherwise "Not yet".
  * acceptance_evidence: when Accepted, quote ME's (or the brand's, if accepting ME's terms) agreeing words, max 15 words. accepted_date: date of that message.
  * Use "Completed" once every deliverable has been delivered and approved or posted, even if payment is still outstanding. "In progress" means agreed but content still being made, reviewed or scheduled.
  * status must be consistent: only use Agreed, Contract sent, In progress or Completed when creator_accepted is "Accepted".
- deals: a thread can hold more than one deal with the same brand (e.g. a second campaign months later with a new price or new deliverables). List EVERY separate deal in "deals", oldest first. Renegotiating the same campaign updates that deal; a new campaign after an earlier one was agreed, delivered, declined or abandoned is a NEW deal. Signs of a separate deal: its own contract, its own invoice, a different product, or new content requested after an earlier piece already went live. Long relationships with one brand often hold several deals in one thread; do not merge them into one. Keep every deal from the PREVIOUS RECORD in the same order and update them; never drop a deal just because this part of the thread does not mention it. Always return "deals" with at least one entry. Give each a short title (e.g. "Fall Reel campaign", "Holiday gifting"). The top-level deal fields (status, deliverables, dates, compensation, creator_accepted) must describe the MOST RECENT deal.
- deal_id and cleared: when a PREVIOUS RECORD is given, copy each deal's deal_id from it, even if you reword the title; use null for a deal that is not in it. Repeat every saved detail (dates, pay, payment history). If an email cancels or withdraws a saved detail with nothing to replace it, leave it empty and name that field in "cleared".
- status "Awaiting my reply" means the LAST message is from the brand and needs an answer from ME. If the last message is from ME, never use it: use "Waiting on brand" for an unagreed deal, or the right accepted status (e.g. "In progress" when work is delivered and an invoice is outstanding).
- Deadlines: for each deliverable, record when a DRAFT is due to the brand for review (draft_due) and when the final content must be POSTED or go live (post_due), plus how long it must stay up (keep_live, e.g. "30 days") if stated. draft_due_date / post_due_date on the deal are the earliest outstanding ones. Convert dates like "7/5" or "by 6th July" to YYYY-MM-DD using the email's year (or the next occurrence after the email date). A date counts whether the brand set it or the creator (ME) committed to it, e.g. "I'll send the first draft this weekend" that the brand accepts: that is a draft_due. If only a window or range is given ("go live 7/26 to 8/10", "draft by the weekend of Dec 12-13"), use the LAST day of the window (8/10, Dec 13) and put the window in notes. Never leave a date only in notes or deadlines_text when it can fill draft_due or post_due. Use null only when no date is stated at all; never guess.
- Done steps: set draft_done=true on a deliverable once the creator (ME) has sent the draft to the brand (a link, file or "here is the draft"), even if feedback is still pending; set post_done=true once the content is posted or live. Keep the due dates as they were. draft_due_date / post_due_date on the deal are the earliest ones not done yet (null if all are done).
- Attached files: an email may include the text of a file it came with, between "[Attached file: name]" and "[End of attached file]" (an invoice, contract, brief, schedule and so on). Treat it as part of that email, sent by that email's sender. Use it for amounts, invoice numbers and dates, deliverables, usage and exclusivity terms and due dates, especially where the email itself only says "see attached". An invoice file ME sent means the deal was invoiced on that email's date (use the invoice's own amount). A contract or brief is the brand's offer until ME agrees to it; it does not by itself mean ME accepted.
- Payment, per deal: payment_status is "Paid" once the brand confirms the payment was sent or ME confirms it arrived (or a payment platform email says so); "Partly paid" if only some of it was paid; "Invoiced" once ME sent an invoice (or the brand confirmed receiving one, or ME sent payment details the brand asked for to pay) and no payment is confirmed yet; "Not invoiced" for an accepted deal with money owed and no invoice yet; "No payment" for product-only or gifting deals; null for deals not agreed. "Processing payment" or "you should get it in a few weeks" is still Invoiced, not Paid. invoiced_date / paid_date: date of the latest invoice and of the payment, YYYY-MM-DD. payment_history: every invoice and payment event for this deal, oldest first, each {date, event} with a short event such as "Invoice sent ($1,200)", "Brand asked for a revised invoice", "Revised invoice sent ($1,000)", "W-9 sent", "Bank details sent", "Brand said payment is processing", "Payment received ($1,000)".
- Dates as ISO YYYY-MM-DD when a specific date is given; otherwise keep the wording in *_text.
- Write plain text with no em dashes or en dashes."""

DEAL_FIELDS = [
    "title", "partnership_type", "deliverables", "deliverable_items", "draft_due_date", "post_due_date",
    "start_date", "end_date", "deadlines_text",
    "compensation_amount", "compensation_currency", "compensation_type", "compensation_text",
    "status", "creator_accepted", "acceptance_evidence", "accepted_date", "source_emails",
    "payment_status", "invoiced_date", "paid_date", "payment_history", "deal_id", "cleared",
]

# Extra care for long threads (more than a few emails), where several deals, renegotiations
# and deadline changes pile up and are easy to blend together.
CAREFUL = """THIS IS A LONG THREAD. Read every email, oldest to newest, and be meticulous:
- Build a timeline first: for each email note who sent it and what it changes (offer, counteroffer, agreement, brief, product shipped, draft due or sent, feedback, approval, posting date, posted, invoice, payment).
- Keep deals SEPARATE. A different price, a different product or campaign, a different campaign month, its own brief, contract or invoice, or new content asked for after earlier content was delivered or posted all mean a separate deal. Never merge two campaigns into one deal, never add up payments from different deals, and never put one deal's deliverables or dates under another deal.
- Every offer or proposal for new content is its own deal from the moment it is made, even if it is not agreed yet (status Negotiating, Waiting on brand or Awaiting my reply) or was declined (Declined). Never fold a new proposal, its contract, its concepts, its drafts or its payment into an earlier deal, and never leave a deal only in the summary.
- Packages: when a brand books several pieces of content priced per piece (for example "3 videos at $1,000 each" or "$3,000 for 3 pieces") and the pieces get their own concepts, briefs, drafts or posting dates, list EACH piece as its own deal (e.g. "Winter package, video 1 of 3", "video 2 of 3") with its own price, deliverables, dates and status, so a piece that is already posted shows as Completed while the others are still In progress or pending. If the pieces are not separated in the emails yet, still list them as separate deals with the shared terms.
- Payment, invoice or bank-detail emails belong to the deal they pay for; check which content and amount they refer to before assigning them.
- Renegotiation of the SAME campaign updates that one deal: use the FINAL agreed price, deliverables and usage rights, and say in compensation_text what changed.
- For every deal, each deliverable gets its own deliverable_items entry with its own draft_due and post_due. Use the latest date agreed for it; if a date was moved, use the new one and mention the old one in notes.
- Status per deal: Completed only when that deal's content was delivered and approved or posted; In progress when agreed and content is still being made, reviewed or scheduled.
- Fill source_emails for every deal with the email numbers it comes from and what each shows, e.g. "#3 brand offered $1,000 for 1 Reel; #5 ME agreed; #11 draft sent; #14 posted Nov 10".
- Check every number and date against the emails before answering."""

TOOL = {
    "name": "record_partnership",
    "description": "Record the structured state of this email thread.",
    "input_schema": {
        "type": "object",
        "properties": {
            "is_partnership": {"type": "boolean"},
            "reason_if_not": {"type": ["string", "null"], "description": "One line if is_partnership is false."},
            "brand_name": {"type": ["string", "null"]},
            "official_domain": {"type": ["string", "null"]},
            "official_domain_source": {"type": "string", "enum": ["known", "email_only", "unknown"]},
            "via_agency_or_platform": {"type": "boolean"},
            "agency_name": {"type": ["string", "null"]},
            "agency_domain": {"type": ["string", "null"]},
            "company_type": {
                "type": ["string", "null"],
                "description": "What kind of company, e.g. 'DTC startup', 'Public enterprise', 'Mobile app / SaaS', 'Retailer', 'Marketing agency', 'Creator platform', 'Nonprofit', 'Local business'.",
            },
            "location": {"type": ["string", "null"], "description": "Company HQ as 'City, State/Region, Country'."},
            "location_source": {"type": "string", "enum": ["email", "known", "unknown"]},
            "partnership_type": {
                "type": ["string", "null"],
                "enum": ["Paid sponsorship", "Gifting / product seeding", "Affiliate / commission", "Ambassador",
                         "UGC (content for brand)", "Event / appearance", "Hybrid", "Other", None],
            },
            "deliverables": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Each requested deliverable, e.g. '1 Instagram Reel (30-60s)', '3 Stories with link sticker', '90-day usage rights'.",
            },
            "deliverable_items": {
                "type": "array",
                "description": "One entry per deliverable with its own deadlines.",
                "items": {
                    "type": "object",
                    "properties": {
                        "item": {"type": "string", "description": "e.g. '1 Instagram Reel (30-60s)'"},
                        "platform": {"type": ["string", "null"]},
                        "draft_due": {"type": ["string", "null"], "description": "YYYY-MM-DD draft due to brand"},
                        "post_due": {"type": ["string", "null"], "description": "YYYY-MM-DD must be posted / live by"},
                        "keep_live": {"type": ["string", "null"], "description": "e.g. '30 days', 'permanently'"},
                        "draft_done": {"type": ["boolean", "null"], "description": "true once ME sent this draft to the brand (or it was approved)."},
                        "post_done": {"type": ["boolean", "null"], "description": "true once this content is posted / live."},
                        "notes": {"type": ["string", "null"]},
                    },
                    "required": ["item"],
                },
            },
            "draft_due_date": {"type": ["string", "null"], "description": "Earliest outstanding draft deadline, YYYY-MM-DD."},
            "post_due_date": {"type": ["string", "null"], "description": "Earliest outstanding posting deadline, YYYY-MM-DD."},
            "start_date": {"type": ["string", "null"]},
            "end_date": {"type": ["string", "null"]},
            "deadlines_text": {"type": ["string", "null"], "description": "Any posting/draft deadlines in words."},
            "compensation_amount": {"type": ["number", "null"]},
            "compensation_currency": {"type": ["string", "null"]},
            "compensation_type": {
                "type": ["string", "null"],
                "enum": ["Flat fee", "Per deliverable", "Commission", "Product only", "Flat fee + commission",
                         "To be negotiated", "Not stated", None],
            },
            "compensation_text": {"type": ["string", "null"], "description": "Compensation in words, including product value or commission %."},
            "status": {
                "type": "string",
                "enum": ["New inquiry", "Awaiting my reply", "Waiting on brand", "Negotiating", "Agreed", "Contract sent",
                         "In progress", "Completed", "Declined", "Went quiet", "Unknown"],
            },
            "next_step": {"type": ["string", "null"], "description": "Short next action for the creator."},
            "summary": {"type": ["string", "null"], "description": "One or two sentence summary of the deal."},
            "red_flags": {"type": "array", "items": {"type": "string"}},
            "creator_accepted": {"type": "string", "enum": ["Accepted", "Counter-offered", "Not yet", "Declined"]},
            "acceptance_evidence": {"type": ["string", "null"]},
            "accepted_date": {"type": ["string", "null"]},
            "payment_status": {"type": ["string", "null"],
                               "enum": ["Not invoiced", "Invoiced", "Partly paid", "Paid", "No payment", None]},
            "invoiced_date": {"type": ["string", "null"], "description": "Latest invoice sent, YYYY-MM-DD."},
            "paid_date": {"type": ["string", "null"], "description": "Payment confirmed, YYYY-MM-DD."},
            "payment_history": {
                "type": "array",
                "description": "Invoice and payment events for this deal, oldest first.",
                "items": {"type": "object", "properties": {"date": {"type": ["string", "null"]}, "event": {"type": "string"}},
                          "required": ["event"]},
            },
        },
        "required": ["deals", "is_partnership", "official_domain_source", "via_agency_or_platform", "deliverables",
                     "status", "red_flags", "location_source", "creator_accepted"],
    },
}


_props = TOOL["input_schema"]["properties"]
_props["title"] = {"type": ["string", "null"], "description": "Short name for this deal, e.g. 'Fall Reel campaign'."}
_props["source_emails"] = {
    "type": ["string", "null"],
    "description": "Which emails this deal is based on, by email number, and what each shows "
                   "(e.g. '#3 offer $1,000 for 1 Reel; #5 ME agreed; #11 draft sent; #14 posted').",
}
_props["deal_id"] = {"type": ["integer", "null"], "description": "Copied from the PREVIOUS RECORD for the same deal; null if new."}
_props["cleared"] = {"type": "array", "items": {"type": "string"},
                     "description": "Fields an email cancelled without a replacement, e.g. 'post_due_date'. Usually empty."}
TOOL["input_schema"]["properties"]["deals"] = {
    "type": "array",
    "minItems": 1,
    "description": ("ALWAYS fill this, with at least one entry. Every separate deal in this thread, oldest first, "
                    "including earlier campaigns that are finished or only mentioned in passing "
                    "(e.g. 'the first Reel was delivered')."),
    "items": {
        "type": "object",
        "properties": {k: _props[k] for k in DEAL_FIELDS},
        "required": ["title", "status", "creator_accepted", "deliverables"],
    },
}
del _props["title"], _props["source_emails"], _props["deal_id"], _props["cleared"]  # these only live on individual deals


# USD per million tokens: (input, output). Haiku 5.5 costs 5x more on prompts over 100K tokens.
# Override in config.yaml (model_prices). Used only for the daily budget.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}
LONG_PROMPT_TOKENS = {"claude-haiku-5-5": (100_000, 5.0)}  # (threshold, multiplier)


CACHE_WRITE, CACHE_READ, BATCH = 1.25, 0.10, 0.5  # multipliers on the input price / whole call


def call_cost(model: str, usage, prices: dict | None = None, batch: bool = False) -> float:
    """Dollar cost of one API call from its usage block. Unknown models count at Opus rates
    so the budget errs on the safe side. Cached prompt parts and batch calls are cheaper."""
    prices = {**PRICES, **(prices or {})}
    pin, pout = prices.get(model, PRICES["claude-opus-5-5"])
    fresh = getattr(usage, "input_tokens", 0) or 0
    write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    read = getattr(usage, "cache_read_input_tokens", 0) or 0
    out = getattr(usage, "output_tokens", 0) or 0
    th = LONG_PROMPT_TOKENS.get(model)
    mult = th[1] if th and fresh + write + read > th[0] else 1.0
    cost = ((fresh + write * CACHE_WRITE + read * CACHE_READ) * pin + out * pout) * mult / 1_000_000
    return cost * (BATCH if batch else 1.0)


class Extractor:
    def __init__(self, model: str, client=None, careful_model: str | None = None, prices: dict | None = None,
                 batch: bool = False):
        if client is None:
            import anthropic

            client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
        self.client = client
        self.model = model
        self.careful_model = careful_model or model  # stronger model for long threads
        self.careful_ok = True  # set False for the rest of the run if the careful model is refused
        self.prices = prices or {}
        self.spent = 0.0  # dollars spent on API calls by this extractor
        self.batcher = None
        if batch:
            from .batching import Batcher

            self.batcher = Batcher(client)  # calls go out as Message Batches, at half price

    def estimate(self, chars: int, answer_tokens: int) -> float:
        """Rough dollar cost of a call before it is made, leaning high: 3 characters per token,
        plus the instructions and answer format."""
        from types import SimpleNamespace

        usage = SimpleNamespace(input_tokens=chars // 3 + 6000, output_tokens=answer_tokens)
        return call_cost(self.model, usage, self.prices, batch=self.batcher is not None)

    def _call(self, **kw):
        # The instructions and the answer format are the same on every call of a kind, so they
        # are cached: repeat calls in the same run pay a tenth of the price for that part.
        if isinstance(kw.get("system"), str):
            kw["system"] = [{"type": "text", "text": kw["system"], "cache_control": {"type": "ephemeral"}}]
        resp = self.batcher.call(**kw) if self.batcher else self.client.messages.create(**kw)
        usage = getattr(resp, "usage", None)
        if usage is not None:
            self.spent += call_cost(kw["model"], usage, self.prices, batch=self.batcher is not None)
        return resp

    def _create(self, careful: bool, **kw):
        """Call the API. Careful calls use the careful model; if the API refuses it (wrong name,
        no access, unsupported option), log the API's reason once and use the everyday model."""
        if careful and self.careful_ok and self.careful_model != self.model:
            try:
                # Some models (e.g. Opus) do not accept a forced tool_choice, so let the model
                # choose and check that it did call the tool.
                ckw = dict(kw, tool_choice={"type": "auto"})
                ckw["messages"] = kw["messages"][:-1] + [{
                    "role": "user",
                    "content": kw["messages"][-1]["content"] + "\n\nAnswer only by calling the "
                               f"{kw['tool_choice']['name']} tool."}]
                resp = self._call(model=self.careful_model, **ckw)
                if any(getattr(b, "type", None) == "tool_use" for b in resp.content):
                    return resp
                import logging
                logging.getLogger("tracker").warning(
                    "Careful-review model gave no structured answer; using %s for this thread.", self.model)
                return self._call(model=self.model, **kw)
            except Exception as e:
                status = getattr(e, "status_code", None)
                if status not in (400, 403, 404):
                    raise
                self.careful_ok = False
                import logging
                reason = str(getattr(e, "message", "") or "")[:300]
                logging.getLogger("tracker").warning(
                    "Careful-review model %s was refused (%s %s); using %s instead for this run.",
                    self.careful_model, status, reason, self.model)
        return self._call(model=self.model, **kw)

    def extract(self, thread_text: str, previous: dict | None, today: str, note: str | None = None,
                careful: bool = False, timeline: str | None = None) -> dict:
        prev = json.dumps(previous, indent=1, default=str) if previous else "(none, first time seeing this thread)"
        note_block = (
            "NOTE FROM THE CREATOR ABOUT THIS BRAND (treat as true). It describes the creator's whole "
            "relationship with the brand, which may span several email threads. Use it to split and label "
            "deals, but ONLY list deals that are actually discussed in THIS thread, and take dates, amounts "
            "and deliverables from the emails. Never add placeholder deals for things this thread does not "
            "mention.\n" + note + "\n\n"
        ) if note else ""
        user = (
            f"Today is {today}.\n\n{note_block}" + (CAREFUL + "\n\n" if careful else "")
            + f"PREVIOUS RECORD:\n{prev}\n\n"
            + (f"TIMELINE FROM A FIRST READ (check it against the emails; the emails win):\n{timeline}\n\n" if timeline else "")
            + f"EMAIL THREAD (oldest first; quoted replies removed):\n{thread_text}"
        )
        resp = self._create(
            careful,
            max_tokens=16000 if careful else 4000,
            system=SYSTEM,
            tools=[TOOL],
            tool_choice={"type": "tool", "name": TOOL["name"]},
            messages=[{"role": "user", "content": user}],
        )
        for block in resp.content:
            if getattr(block, "type", None) == "tool_use":
                return clean(dict(block.input))
        raise RuntimeError("Model returned no structured output")


    def pitch(self, thread_text: str, today: str) -> dict:
        """Light read of a pitch you have not replied to (see PITCH_SYSTEM)."""
        resp = self._create(
            False,
            max_tokens=2000,
            system=PITCH_SYSTEM,
            tools=[PITCH_TOOL],
            tool_choice={"type": "tool", "name": PITCH_TOOL["name"]},
            messages=[{"role": "user", "content": f"Today is {today}.\n\nEMAIL THREAD (oldest first):\n{thread_text}"}],
        )
        for block in resp.content:
            if getattr(block, "type", None) == "tool_use":
                d = clean(dict(block.input))
                d.update(status="Awaiting my reply", creator_accepted="Not yet", deals=[])
                return d
        raise RuntimeError("Model returned no structured output")

    def consolidate(self, record: dict, today: str, note: str | None = None) -> list[dict]:
        """After a long thread was read in parts, merge duplicate deals (the same deal named
        differently in different parts) into one entry per real deal."""
        deals = record.get("deals") or []
        if len(deals) < 2:
            return deals
        note_block = f"NOTE FROM THE CREATOR ABOUT THIS BRAND (treat as true):\n{note}\n\n" if note else ""
        user = (
            f"Today is {today}.\n\n{note_block}"
            "These deals were extracted from ONE long email thread that was read in parts, so the same real "
            "deal may appear several times under different titles. Merge duplicates into ONE entry per real "
            "deal, oldest first, keeping the most complete and most recent details for each (amounts, "
            "deliverables, dates, status, acceptance). Do not invent deals or details.\n"
            "Only merge entries that are clearly the SAME campaign. Keep entries separate when they have a "
            "different price, product, campaign month, brief, contract or invoice, or when one was requested "
            "after the other was delivered or posted. Never add payments together across deals, and keep each "
            "deal's own deliverables, dates and source_emails with it.\n\n"
            f"THREAD SUMMARY:\n{record.get('summary') or ''}\n\n"
            f"DEALS:\n{json.dumps(deals, indent=1, default=str)}"
        )
        resp = self._create(
            False,
            max_tokens=16000,
            system=SYSTEM,
            tools=[DEALS_TOOL],
            tool_choice={"type": "tool", "name": DEALS_TOOL["name"]},
            messages=[{"role": "user", "content": user}],
        )
        for block in resp.content:
            if getattr(block, "type", None) == "tool_use":
                merged = clean(dict(block.input)).get("deals") or []
                return [d for d in merged if isinstance(d, dict)] or deals
        return deals


    def timeline(self, thread_text: str, today: str) -> str:
        """First pass of a careful read: an email-by-email timeline, used to guide the extraction
        and the audit so nothing in the middle of a long thread is skipped."""
        user = (f"Today is {today}.\n\nRead EVERY email below, oldest to newest, and record one entry per "
                "email with what it changes. Do not skip any email, even short ones.\n\n"
                f"EMAIL THREAD (oldest first; quoted replies removed):\n{thread_text}")
        resp = self._create(
            False,
            max_tokens=12000,
            system=SYSTEM,
            tools=[TIMELINE_TOOL],
            tool_choice={"type": "tool", "name": TIMELINE_TOOL["name"]},
            messages=[{"role": "user", "content": user}],
        )
        for block in resp.content:
            if getattr(block, "type", None) == "tool_use":
                d = dict(block.input)
                lines = [f"#{e.get('email')} {e.get('date')} {e.get('from')}: {e.get('what_happened')}"
                         + (f" [deal: {e['deal']}]" if e.get("deal") else "") for e in d.get("emails") or []]
                found = [f"- {x}" for x in d.get("deals_found") or []]
                return "\n".join(lines) + ("\nDEALS FOUND:\n" + "\n".join(found) if found else "")
        return ""

    def audit(self, thread_text: str, record: dict, today: str, note: str | None = None,
              timeline: str | None = None) -> dict:
        """Second, independent check of a long thread: compare the extracted record with every
        email and return a corrected record (split blended deals, fix dates, amounts, statuses)."""
        note_block = f"NOTE FROM THE CREATOR ABOUT THIS BRAND (treat as true):\n{note}\n\n" if note else ""
        draft = {k: v for k, v in record.items() if k not in ("history", "verification")}
        user = (
            f"Today is {today}.\n\n{note_block}{CAREFUL}\n\n"
            "AUDIT TASK: below is a DRAFT RECORD made from this email thread, then the full thread. Check the "
            "draft against the emails, field by field and deal by deal, and return the corrected record. "
            "In particular:\n"
            "1. Are there deals that blend two separate campaigns? Split them. Are there two entries for one "
            "campaign? Merge them. Is any deal missing? Add it. Never add placeholder deals the emails do not support.\n"
            "2. For each deal check the final agreed price and currency, every deliverable, usage rights, "
            "draft and posting dates (latest agreed versions), status, creator_accepted, acceptance evidence "
            "and accepted_date against the emails.\n"
            "3. Make sure each deliverable and date sits under the deal it belongs to.\n"
            "4. Fill source_emails for every deal.\n"
            "5. Make sure every offer or proposal for new content, agreed or not, is listed as its own deal, "
            "and that per-piece packages are split into one deal per piece. Do not drop a deal just because "
            "it is not agreed yet.\n"
            "Keep anything in the draft that the emails support; fix or drop anything they do not.\n\n"
            f"DRAFT RECORD:\n{json.dumps(draft, indent=1, default=str)}\n\n"
            + (f"TIMELINE FROM A FIRST READ (check it against the emails; the emails win):\n{timeline}\n\n" if timeline else "")
            + f"EMAIL THREAD (oldest first; quoted replies removed):\n{thread_text}"
        )
        resp = self._create(
            True,
            max_tokens=16000,
            system=SYSTEM,
            tools=[TOOL],
            tool_choice={"type": "tool", "name": TOOL["name"]},
            messages=[{"role": "user", "content": user}],
        )
        for block in resp.content:
            if getattr(block, "type", None) == "tool_use":
                return clean(dict(block.input))
        raise RuntimeError("Model returned no structured output")


# ---------- Light first read: a cold pitch you have not replied to ----------
# Most brand emails are one-off pitches. They get a short prompt and a small answer (who, what,
# pay, scam signs); the full read with deals, deadlines and payments happens once you reply.
def _rules(*starts: str) -> str:
    keep = [ln for ln in SYSTEM.splitlines() if ln.startswith(starts)]
    return "\n".join(keep)


PITCH_SYSTEM = ("You review brand emails sent to a content creator. The creator has NOT replied to this thread "
                "yet. Record who the brand is, what they are pitching, what they would pay and any scam signs.\n\nRules:\n"
                + _rules("- Only mark is_partnership", "- Never invent", "- official_domain", "- red_flags",
                         "- Attached files", "- Dates as ISO", "- Write plain text"))

_PITCH_FIELDS = ["is_partnership", "reason_if_not", "brand_name", "official_domain", "official_domain_source",
                 "via_agency_or_platform", "agency_name", "agency_domain", "company_type", "location",
                 "location_source", "partnership_type", "deliverables", "deadlines_text", "post_due_date",
                 "compensation_amount", "compensation_currency", "compensation_type", "compensation_text",
                 "summary", "red_flags"]


TIMELINE_TOOL = {
    "name": "record_timeline",
    "description": "List every email in the thread, in order, with what it changes for any deal.",
    "input_schema": {
        "type": "object",
        "properties": {
            "emails": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "email": {"type": "integer", "description": "Email number (#1 is the oldest)."},
                        "date": {"type": "string", "description": "YYYY-MM-DD"},
                        "from": {"type": "string", "description": "'ME' for the creator, otherwise the sender's name or company."},
                        "what_happened": {"type": "string", "description": "One or two sentences: offers, counteroffers, agreements, prices, deliverables, products, briefs, contracts, drafts (due, sent, feedback, approved), posting dates, posted, invoices, payments, declines. Include exact amounts and dates as written."},
                        "deal": {"type": ["string", "null"], "description": "Which deal or campaign this email is about, in a few words (e.g. 'Sept Barrier Cream video', 'new 3-video package'). Use the same words for the same deal; a different price, product, campaign month or new content after earlier content went live is a different deal."},
                    },
                    "required": ["email", "date", "from", "what_happened"],
                },
            },
            "deals_found": {"type": "array", "items": {"type": "string"},
                            "description": "Every separate deal or proposal in the thread, oldest first, with its final terms in one line each."},
        },
        "required": ["emails", "deals_found"],
    },
}


DEALS_TOOL = {
    "name": "record_deals",
    "description": "Record the merged list of real deals, oldest first.",
    "input_schema": {
        "type": "object",
        "properties": {"deals": TOOL["input_schema"]["properties"]["deals"]},
        "required": ["deals"],
    },
}


_DASHES = re.compile(r"\s*[–—]\s*|\s+--\s+")


def clean(d: dict) -> dict:
    """Normalise model output: strip dashes, lowercase domains."""
    out = {}
    for k, v in d.items():
        if isinstance(v, str):
            v = _DASHES.sub(", ", v).strip()
        elif isinstance(v, list):
            v = [_DASHES.sub(", ", x).strip() if isinstance(x, str) else (clean(x) if isinstance(x, dict) else x)
                 for x in v]
        out[k] = v
    for k in ("official_domain", "agency_domain"):
        if out.get(k):
            out[k] = re.sub(r"^https?://", "", out[k].lower()).split("/")[0].removeprefix("www.")
    # Keep labels on the fixed lists even if the model improvises.
    status_alias = {"Expired": "Went quiet", "Stalled": "Went quiet", "Rejected": "Declined", "Accepted": "Agreed"}
    type_alias = {"Gifted / product seeding": "Gifting / product seeding", "Gifting": "Gifting / product seeding"}
    if out.get("status") in status_alias:
        out["status"] = status_alias[out["status"]]
    if out.get("partnership_type") in type_alias:
        out["partnership_type"] = type_alias[out["partnership_type"]]
    if isinstance(out.get("deals"), list):
        out["deals"] = [x for x in out["deals"] if isinstance(x, dict)]
    out.setdefault("deliverables", [])
    out.setdefault("red_flags", [])
    return out


PITCH_TOOL = {
    "name": "record_pitch",
    "description": "Record the brand pitch in this email thread.",
    "input_schema": {
        "type": "object",
        "properties": {k: TOOL["input_schema"]["properties"][k] for k in _PITCH_FIELDS},
        "required": [k for k in TOOL["input_schema"]["required"] if k in _PITCH_FIELDS],
    },
}
