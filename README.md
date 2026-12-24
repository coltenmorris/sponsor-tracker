# Partnership Tracker

Watches one Gmail inbox once a day (noon Eastern), finds sponsorship, partnership and collab emails, checks whether the sender really belongs to the brand, and keeps a running tracker that updates as each email chain continues.

**Where results go** (set by `save_deals_to_repo` in `config.yaml`, currently `true`):

| File in this repo | What it is |
|---|---|
| `vault/PARTNERSHIPS.md.enc` | Readable table, with a "Needs caution" section at the top |
| `vault/partnerships.csv.enc` | Same data for Excel / Sheets |
| `vault/state.json.enc` | Full record per thread, including a change history |

The repo is public, so these are committed **encrypted** with the `SITE_PASSWORD` secret (AES-256-GCM, key from PBKDF2-SHA256), and the deal pages on the website are published as a password screen that decrypts in the browser. Anyone can download the encrypted files and guess passwords offline, so use a long passphrase (four or more random words). To read the files on your own computer, run `python -m tracker.vault unlock`; it writes the plain files to `data/` and `PARTNERSHIPS.md`, which are gitignored. Commits from before encryption still hold plain copies in the repo's history. Optionally, the same table is also written to a Google Sheet (`GOOGLE_SHEET_ID`), with a **Change log** tab.

**Tracked per deal:** brand, company type, HQ location, deal type, status, requested deliverables, start/end dates and deadlines, compensation, sender confidence score, red flags, next step, and a link back to the Gmail thread. (The Gmail link only opens for the account owner.)

Your Gmail access and API keys are stored as GitHub secrets, which are never visible to anyone, whatever the repo's visibility. Run logs show only counts.

### Website (GitHub Pages)

The site matches the winter-ig analytics site: the same dark forest palette (moss, fern green, mist text, a warm lamp-gold accent for anything urgent), Schibsted Grotesk with big tight sentence-case headings, hairline rules, square corners, and the slow-drifting thermal background with film grain. Fonts (Schibsted Grotesk, SIL Open Font License) are bundled in `docs/fonts/`, so pages load no third-party fonts. Motion stops for visitors who have reduced motion turned on.

Every sync also rebuilds a two-page deal board in `docs/`, served at **https://winterscopex.com/sponsorships** (which opens winterscopex.com/sponsor-tracker/; the domain belongs to the [coltenmorris.github.io](https://github.com/coltenmorris/coltenmorris.github.io) home page repo, which GitHub uses for every project site) once Pages is on (Settings > Pages > Deploy from a branch > `main` / `/docs`):

| Page | What it shows |
|---|---|
| **Deals** (`index.html`) | Summary numbers; **Active** and **Completed** deals (you agreed to both the pay and the deliverables; hover the status to see your reply); **In discussion** (you replied, but no final terms agreed) |
| **Unanswered** (`unanswered.html`) | One table with filters: **Awaiting reply**, **Declined**, **Went quiet**. Awaiting reply starts with brands you have worked with, then lists the others, newest email first. Brands whose newest email is more than 90 days old are folded away under the last heading; a search finds them there too |

Click any column heading to sort. Hover a cell to see its full text, and click a brand for the details, with a link to the email thread. Unanswered emails that look risky carry a **Check sender** or **Possible scam** label; hover it for the reason ([how it is worked out](#sender-check)). On smaller screens, less important columns are hidden.

**Accepted is strict.** A deal counts as accepted only when a message from your account explicitly agrees to both the compensation and the deliverables (or you proposed exact terms and the brand accepted them unchanged). Interest, questions, rate cards or a brand saying "we would love to work with you" do not count, and any later change to the terms you have not re-confirmed moves it back to In discussion.

**Deadlines.** For every deliverable, the tracker pulls out when a draft is due to the brand and when the final post must go live (plus how long it has to stay up, if stated). The **Due** column shows the next draft date and the next posting date as two bubbles, amber within a week. **Tap a bubble** (or **Details** on deals without dates) for a pop-up with every requested deliverable and its draft and post dates, platform, how long it stays live, notes, pay, deadlines, what you agreed to, the next step and a link to the email thread. **Needs action**, at the very top of the Deals page, lists each brand with something due, then every deliverable marked **Draft** or **Post** with its date: every upcoming deadline for accepted deals. It lists drafts and posts only, never a missing invoice: someone else may send the invoice, or it may go through another account. The **Needs action** button above the tables narrows them to just those deals. Under it, a **week calendar** (Sunday to Saturday, in the style of Google Calendar) places each of those deliverables on its due day as a gold **Draft** or green **Post** chip; use **‹ ›** to move a week and **Today** to come back. Tap a chip for the details pop-up. On phones the week shows as a day-by-day list. Days are counted from when you open the page, so the labels never go stale.

**Brands without a name.** When the emails do not name the brand, or Claude took your own name for it, the pages show the agency, else the sender's site or address. The words from the emails ("Unnamed fashion retailer") tell one agency's pitches apart.

**Brands that go quiet.** If a deal is not accepted, your email (a reply or a counteroffer) is the newest one, and the brand has not answered for 3 weeks, the deal moves to **Went quiet** on the Unanswered tab. If the brand replies, it moves back on the next sync. Change the wait with `counteroffer_quiet_after_days` in `config.yaml`. A deal you agreed to goes there too if nothing came of it: no due date, nothing sent, posted, billed or paid, and no email from anyone for 30 days (`agreed_quiet_after_days`). A new email, or setting it to In progress in its pop-up, brings it back to **Active**.

**Unanswered brand emails.** If a brand's email has been waiting on your reply for 14 days, the deal moves to **Awaiting reply** on the Unanswered tab, even in a conversation you already replied in. Replying moves it back. Change the wait with `needs_reply_unanswered_after_days`. The label always follows whoever sent the newest email: yours means **Waiting on brand**, theirs means **Needs reply**.

**In-depth reading.** A conversation (2 or more emails, `careful_review_min_messages`) gets one full read when it starts and a second look that compares the result with every email. After that only new emails are read, and Claude answers with just what they add or change, so nothing already known is reworded or lost. For every email Claude writes a short note with each amount, date, percentage, condition and question in it; short emails are kept word for word. The tracker then looks for amounts, dates, percentages and lengths of time that the answer left out and adds those sentences exactly as written. Each deal also has its own fields for the product, usage rights, exclusivity, payment terms, what the content must include and revisions. All of it is in the deal pop-up, with questions that are still open, links to briefs and contracts, and **Email by email**.

Strict rules keep separate deals apart: a different price, product, campaign month, brief, contract or invoice, or new content after earlier content went live, means a separate deal. Every offer for new content is its own deal even before it is agreed, and a package priced per piece (for example 3 videos at $1,000 each) is split into one deal per video.

**Daily spending cap.** The tracker uses Claude Haiku by default and stops calling Claude once it has spent `daily_budget_usd` (5 cents) in a day, New York time. It counts the real token usage of every call. Emails it has not got to yet wait for the next run, so nothing is lost, only delayed. To allow more, raise the number in `config.yaml`.

**Done steps.** Each deliverable records whether its draft was already sent and whether it was posted. Done steps drop out of Needs action, the calendar and the Due column, and the pop-up shows "✓ Draft sent" instead. If the flags are missing, notes like "draft sent Dec 13" or "posted Dec 17" count too. **A passed due date also counts as done:** the day after it (Pacific time), an accepted deal's draft or post is treated as sent or posted, and the deal becomes Completed once every video is. If a deal is for 3 videos and only one is listed with a date, the pop-up shows the others as "2 more videos" and the deal stays Active until they are done too. Each reel you link takes one off that count. Two things keep a deal Active after its due date. The first is an email from after that date which says the video is not out yet (a new draft, changes, feedback, "please hold off on posting"); once the deal has had no email for 14 days, the due date counts as done again. The second is you: a status you set in the pop-up always wins, whatever the dates or emails say. Nothing is shown as late.

Before reading a conversation it estimates the cost, and only starts if that fits in what is left of the day's budget.

**Weekly check.** Each accepted deal that is still running is checked against its whole thread once a week (`recheck_live_deals_days`), one per sync, after all new email and only if the budget has room. If no email came in since the last check there is nothing to catch, so it is skipped. When an older conversation is read again only to add notes (`notes_for_saved_deals`), it can fill in missing details, but it can't add or drop a deal or change whether one is agreed. Only a new email or you can do that.

**Steady deals.** Every deal keeps a permanent number, so your edits and payments stay on it when deals are added or renamed. An offer that ends up in the list twice, once agreed and once not, is joined into one. A detail Claude leaves out of an answer is kept unless an email cancels it (`tracker/deals.py`).

**Order of work.** Each sync reads the most important conversations first: deals that are agreed and still running, then conversations with new emails, then new conversations, and only then older backlog and one-time re-reads. So a live deal is never stuck behind the daily budget or the per-run call limit.

**Promised draft dates.** If the notes for a deal say when a draft is coming (for example "creator promised first draft by Dec 12-13") but the draft due field is empty, the tracker fills it in from the notes, using the last day of a range. Drafts already sent or approved, and finished deals, are left alone.

**Dates in words.** The site can only show and sort exact days, so "January 2027" becomes January 31 and "Jan 5-7" becomes January 7. What the email really said ("January 2027", "7 days after approval") stays next to **Deadlines** in the deal's pop-up.

**Brand notes.** If the tracker gets a brand wrong, add a note under `brand_notes` in `config.yaml` in your own words (for example how many deals there really are). Claude treats the note as true when reading that brand's emails, while still taking dates, pay and deliverables from the emails. Adding, changing or removing a note re-reads that brand's threads once on the next sync.

**Fixed deals.** When you know a brand's deals exactly, list them under `fixed_deals` in `config.yaml` (title, deliverables, pay, status: Completed, In progress, Agreed or Pending). They replace whatever the tracker reads from that brand's emails, and only the brand's main email thread is shown. No brands are set this way right now.

**Repeat deals.** A brand can do several deals with you, at different prices and with different deliverables. Each deal is tracked separately, even when they happen in the same email thread (a new campaign after an earlier one becomes a new deal; renegotiating a campaign updates it). On the page, a brand with more than one deal in a table is one collapsed row that looks like any other row (status, total pay, "2 deals"), with a small ▸; click it to show each deal on its own line. Rows are grouped by the brand's name, so pitches an agency sends for different brands stay apart, and a closed group shows the most serious sender warning inside it. Searching or using the filter above the tables opens groups that match. Long threads read in parts get one extra read that merges the same deal named differently in different parts. Sorting keeps a brand's deals together. Each deal appears in the table that fits it, so a finished deal can be under Completed while the same brand's new pitch is under In discussion.

"Replied" is detected from the thread itself (any message sent from your account), not guessed. Drafts you have not sent do not count.

**Wording.** Deal texts talk to you ("you agreed to two reels"). Older notes that say "the creator" or "ME #17" are reworded when the pages are built (`tracker/wording.py`); the saved deals are not changed.

### Keeping the cost down

- **Nothing is read twice.** Replies carry the emails before them. The tracker compares every line with the emails already in the thread and sends Claude only what is new, including answers typed inside a quoted email (`tracker/newtext.py`). Signatures, tracking links and invisible characters are left out too.
- **Claude writes only what changed.** Writing costs five times as much as reading, so an answer holds the note for each new email and the details it changes. The rest of the deal stays as it was saved (`tracker/changes.py`).
- **Light read for pitches.** A brand email you have not replied to gets a short prompt and a small answer (brand, what they want, pay, conditions, scam signs). Once you reply, the thread gets its full read. Agencies and apps that ask you to join them for brand work count as pitches too; newsletters, receipts and job emails do not.
- **Prompt caching.** The instructions and answer format are the same on every call, so they are cached; repeat calls in a run pay a tenth of the price for that part.
- **Batches.** With `use_batch_api: true` (the default), each round of Claude calls goes out as one Message Batch at half price. A run waits for its batches (usually minutes; at most `batch_time_limit_minutes`, after which the rest waits for the next run). Threads are read in waves of `batch_wave_size`, and the daily budget is checked between waves, so one run can go over the budget by up to one wave. Set `use_batch_api: false` to send calls one by one.

### Attachments

Attached files are read along with the emails when they look like they matter for a deal: PDFs, Word documents (.docx) and text files whose name, or the email they came with, mentions an invoice, contract, agreement, brief, schedule, deadline, payment and so on. Their text is sent to Claude as part of that email, so amounts, invoice dates, deliverables and due dates that only appear in a document are picked up. Images, spreadsheets, old .doc files and files over 8 MB are skipped, and each file is cut to about 40,000 characters (60,000 per thread). Links to Google Docs, Notion, DocuSign and similar are not opened, but they are listed in the deal pop-up. Deals you had already replied to are checked once: only threads with a relevant attachment are read again.

### Payments and your own changes

Each accepted deal has a **Payment** status: Not invoiced, Waiting for payment (invoiced), Partly paid, Paid or No payment, with its invoice and payment history. The tracker reads these from the emails. The **Money** section on the Deals page adds up what was earned this year and last year (by paid date) and what is still owed.

To change a deal yourself, tap its payment status (or open its details) and use the form at the bottom: payment status, paid date, amount received, deal status (In progress, Completed, Declined) and a note. Your change wins over what the emails say until you choose **Use automatic** again.

**Adding a payment.** At the bottom of the Deals page, under Money, **Add a payment** logs money that came in: pick the deal it was for (in progress or finished), or **Not linked to a deal** and type who it was from, then the amount, date and an optional note. Payments count toward Earned on the date you give, lower what that deal still owes, and mark it Partly paid or Paid (unless you set its payment status yourself). A payment that arrives up to 5% short, as after PayPal fees, still counts as Paid. They are listed under **Payments you added**, where you can remove one.

**Letting anyone with the password save (recommended).** Changes go to a small private repo that holds nothing but the encrypted changes file, and a token for that repo is built into the locked pages. Anyone who can unlock the site can then save, without a GitHub account. One-time setup:

1. Create a **private** repo named `sponsor-tracker-edits` (tick **Add a README**). Another name works if you set `edits_repo: owner/name` in `config.yaml`.
2. Create a fine-grained token at github.com/settings/personal-access-tokens/new: **Only select repositories: sponsor-tracker-edits** (that repo only) and **Permissions: Contents, Read and write**. Pick a long expiry.
3. In this repo, add it under **Settings > Secrets and variables > Actions** as `EDITS_TOKEN`, then run **Actions > Rebuild site > Run workflow**.

Changes show for everyone as soon as they open the page; the tables and totals catch up with the next rebuild, which costs nothing (no Gmail, no Claude). With the [clock](#set-up-the-clock) set up that takes up to about 20 minutes. Without it, it can take several hours, because GitHub skips most scheduled runs. Anyone who has the password can also get the token, but it can only change that one repo's changes file; it can't touch this repo, the deals or your secrets. To cut someone off, change `SITE_PASSWORD` and replace the token. Changes saved the older way (below) are carried over on the first save.

**Without `EDITS_TOKEN`** (the older way), changes are saved in this repo as `docs/edits.enc`, and each device pastes its own GitHub token once (fine-grained, **sponsor-tracker** only, **Contents: Read and write**). Each save then starts the rebuild right away.

Either way the changes are encrypted with `SITE_PASSWORD`; if you change it, earlier saved changes can no longer be read.

### Historic sync

To pull in older deals once, go to **Actions > Sync partnerships > Run workflow**, enter a date in **Historic sync** (e.g. `2026-06-15`), and click **Run workflow**. It searches Gmail from that date using the sponsorship keywords, reads up to 400 matching threads (change with **Max emails**), and anything beyond that is picked up by the following scheduled runs. Leave the fields blank for a normal sync.

### Changing who can see deals later

- **Share the board:** give people the `SITE_PASSWORD`. To revoke access, change the secret and run a sync; the pages and files are re-encrypted with the new password. (Anyone who saved an old copy can still open that copy with the old password.)
- **Make the repo private** (Settings > Danger Zone > Change visibility) and add people under **Settings > Collaborators**. This also hides the commit history.
- **Or keep the repo public but stop publishing deals:** set `save_deals_to_repo: false` and add the `GOOGLE_SHEET_ID` secret. Deals then go only to the Sheet, then delete `PARTNERSHIPS.md` and `data/` from the repo. Note that deleted files remain in the repo's **commit history**, so anyone could still find past deals there. To truly remove them, make the repo private, or create a fresh repo from the current files.

---

## How it works

1. **Find candidates.** Each run lists mail received since the last run (plus a 90 minute overlap). A new thread goes to Claude only if an inbound message contains a sponsorship keyword (`config.yaml`). In threads already being tracked, every new reply is read, even one that just says "sounds good".
2. **Extract.** Claude reads what is new in the thread (quoted replies stripped) along with the previous record and returns what changed. Newer messages override older ones, so compensation, dates and status update as negotiations move. Every field change is logged in `history`.
3. **Check the sender.** Fixed rules, no AI, compare the sender's address with the brand's real site and look at what the email asks for. Claude supplies the official site from its own knowledge for known brands, so a pitch from `nike-collabs.com` is compared with `nike.com`, not with itself.
4. **Save.** Tracker files are committed to the repo (and the Google Sheet updated, if set). Optional: Gmail labels.

### Sender check

What an email shows about its sender is read once and saved with the deal. The score and label follow from it by the rules in `tracker/verify.py` and are worked out again at every rebuild, so better rules count for older emails too. The score starts at 50, then:

| Signal | Effect |
|---|---|
| Sent from the brand's own address (subdomains count) | +35 |
| Says it is from the brand's address, but Gmail could not confirm that | -40 |
| Sent through a known creator platform (Grin, Aspire, CreatorIQ, ...) | +10, confirm inside the platform |
| Sent by the agency named in the email | +5 |
| Gmail confirmed the sender's address (SPF, DKIM or DMARC) | +10 |
| Gmail could not confirm it | -25 |
| Another, unrelated address | -20 |
| Free email (gmail.com, outlook.com, ...) | -30 |
| Lookalike address that uses the brand's name (`nike-partners.com`) | -30 |
| Misspelled address (`nlke.com`) | -40, and Gmail's confirmation adds nothing |
| The brand's site is only known from the email itself | -5, and half to three quarters of the deductions above |
| Replies go to a different address | -20 |
| The sender's name says it is the brand, but the address is unrelated | -10 |
| A later message in the thread comes from a new address | -15 |
| The address has no mail server | -15 |
| The email asks for money, crypto, a login, an ID, or to open a program | -40 each, and the score stays under 40 whoever sent it |
| Bank details asked for too early, pay that is too good, pressure to answer within hours | -15 each |
| You already accepted a deal from this sender | +30, and asking for payment details is no longer a warning |

| Score | Kept as | Label on the pages |
|---|---|---|
| 80 to 100 | Verified | none |
| 60 to 79 | Likely legit | none |
| 40 to 59 | Unverified | none |
| 20 to 39 | Suspicious | Check sender |
| 0 to 19 | Likely scam | Possible scam |
| NA | The brand's own site is not known | Depends on what the email asks for, and on whether its address is free or unconfirmed |

Every score includes the reasons, so you can see why something was flagged. A high score means the email really came from that address. It does not mean the deal terms are good.

---

## Setup (about 20 minutes, once)

### 1. Google Cloud: allow the tracker to read Gmail

1. Go to <https://console.cloud.google.com/>, create a project (e.g. "Partnership Tracker").
2. **APIs & Services > Library**: enable **Gmail API** and **Google Sheets API**.
3. **APIs & Services > OAuth consent screen** (Google Auth Platform): choose **External**, fill in the app name and your email, and add the Gmail account you want tracked as a **test user**.
4. **Publish the app** (Audience > Publish app, status "In production"). This matters: while the app is in "Testing", Google expires sign-ins after 7 days and the scheduled job would stop working. For personal use you do not need Google's verification; you will just click through an "unverified app" warning once.
5. **Credentials > Create credentials > OAuth client ID > Desktop app**. Download the JSON file.

### 2. Get a refresh token (on your computer)

Download this repo (green **Code** button > **Download ZIP**, then unzip), open a terminal in that folder, and run:

```bash
pip install google-auth-oauthlib
python scripts/get_refresh_token.py ~/Downloads/client_secret_XXXX.json
#   add --labels  if you'll set apply_gmail_labels: true
```

Sign in with the Gmail account to monitor and allow access (Sheets access is requested too, so you can turn the Sheet on later without redoing this). The script prints three values. Delete the downloaded JSON afterwards and never upload it to GitHub.

### 3. (Optional) Create a Google Sheet

Skip this unless you also want the tracker in Google Sheets. It is required only if you set `save_deals_to_repo: false`.

While signed in to that **same Google account**, create a blank sheet at <https://sheets.new> and name it (e.g. "Partnership Tracker"). Copy its ID from the address bar, the long part between `/d/` and `/edit`:

`https://docs.google.com/spreadsheets/d/`**`1AbC...xyz`**`/edit`

Keep the sheet private, or share it view-only with specific people.

### 4. Anthropic API key

Create one at <https://console.anthropic.com/> (Settings > API keys).

### 5. Add GitHub secrets

Repo **Settings > Secrets and variables > Actions > New repository secret**:

| Secret | Value |
|---|---|
| `GMAIL_CLIENT_ID` | from step 2 |
| `GMAIL_CLIENT_SECRET` | from step 2 |
| `GMAIL_REFRESH_TOKEN` | from step 2 |
| `GOOGLE_SHEET_ID` | from step 3 (optional) |
| `ANTHROPIC_API_KEY` | from step 4 |
| `SITE_PASSWORD` | a long passphrase you choose; it locks the deal pages and the saved deals (required when `save_deals_to_repo` is true) |

Optional repo **variable** (Variables tab) `CLAUDE_MODEL` overrides the model in `config.yaml`. Sonnet and Opus cost 20 to 40 times as much per email.

### 6. Run it

**Actions > Sync partnerships > Run workflow.** If GitHub asks you to enable workflows first, click the button to allow them. The first run looks back 60 days (`initial_lookback_days`), then it runs once a day on its own, at about noon Eastern. GitHub skips most scheduled runs, so the workflow has a start time every half hour, all day; the first run to arrive at or after noon New York time syncs and the rest stop within seconds (`tracker/gate.py`). Until the clock below is set up, that can be hours after noon. To change the time, edit the `cron` line in `.github/workflows/sync.yml` and the hour in `tracker/gate.py`. You can also trigger a sync anytime with **Run workflow**. See results on the website (or run `python -m tracker.vault unlock` and open `PARTNERSHIPS.md`).

### Set up the clock

About a minute, once. It makes the sync start at noon and saved changes show up within about 20 minutes (`tracker/clock.py`).

1. **Settings > Environments > New environment**. Name it `timer` and press **Configure environment**.
2. Tick **Wait timer**, enter `15`, and press **Save protection rules**.
3. **Actions > Clock > Run workflow**.

The Clock then shows a run that is "Waiting" most of the time. That is normal, and waiting is free on a public repo. To stop it: **Actions > Clock**, the **...** menu, **Disable workflow**. If you make the repo private, the clock stops by itself, because every run would use up paid minutes there.

---

## Tuning

All in `config.yaml`:

- `keywords`: add words your pitches commonly use.
- `platform_domains`: add any creator platforms you work with.
- `include_spam: true` if brand emails tend to land in spam (scams often do too, which is useful to see).
- `apply_gmail_labels: true` labels each thread *Partnerships/Verified sender*, *Check sender*, *Possible scam* or *Unverified sender* (requires `--labels` token).
- `max_llm_calls_per_run`: cost cap. Anything beyond it queues for the next run.

**Cost:** Claude is only called for new threads that match a keyword and for new replies in tracked threads, and never spends more than `daily_budget_usd` a day plus one wave of batches.

**Running locally:** export the same environment variables, then `VERBOSE=1 python -m tracker.main --dry-run` to preview with full details and save nothing. Local runs save to `data/` and `PARTNERSHIPS.md`; these are git-ignored on your computer so a local run is never pushed by accident. Tests: `pip install pytest && pytest`. The ones in `tests/test_browser.py` open the pages in a browser and are skipped unless Node and Playwright are installed.

## Limits worth knowing

- GitHub starts its scheduled runs hours late or skips them, which the clock above makes up for. No email is missed either way: each sync picks up where the last one stopped.
- GitHub pauses schedules on public repos after 60 days without activity. Weeks with no new deals mean no commits, so the workflow re-enables itself on every run to prevent this; if it ever does pause, GitHub emails you and one click under **Actions** turns it back on.
- Company type and HQ location come from the email or Claude's general knowledge (`location_source` records which). Small or brand-new companies may show as unknown.
- The score checks *who sent it*, not whether the brand is reputable. Always confirm payment terms in a contract before delivering content.

## Ad reels and deals

The Deals page suggests which Instagram reels are ads (from the public analytics data) and which deal each belongs to. Nothing changes until you confirm one there. Choices are saved encrypted with the other edits. Only reel ids and brand names of confirmed ads are published, in `docs/ads.json`, so the analytics site can tag them.
