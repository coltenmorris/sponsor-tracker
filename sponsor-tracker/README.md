# Partnership Tracker

Watches one Gmail inbox every hour, finds sponsorship, partnership and collab emails, checks whether the sender really belongs to the brand, and keeps a running tracker that updates as each email chain continues.

**Output** (committed back to this repo after every run, and optionally synced to a Google Sheet):

| File | What it is |
|---|---|
| `PARTNERSHIPS.md` | Readable table, with a "Needs caution" section at the top |
| `data/partnerships.csv` | Same data for Excel / Sheets |
| `data/state.json` | Full record per thread, including a change history |

**Tracked per deal:** brand, company type, industry, HQ location, deal type, status, requested deliverables, start/end dates and deadlines, compensation, sender confidence score, red flags, next step, and a link back to the Gmail thread.

> **Keep this repository PRIVATE.** It stores details of your deals.

---

## How it works

1. **Find candidates.** Each run lists mail received since the last run (plus a 90 minute overlap). A new thread goes to Claude only if an inbound message contains a sponsorship keyword (`config.yaml`). Threads already being tracked are re-read whenever a new reply arrives, even one that just says "sounds good".
2. **Extract.** Claude reads the thread (quoted replies stripped) along with the previous record and returns structured fields. Newer messages override older ones, so compensation, dates and status update as negotiations move. Every field change is logged in `history`.
3. **Verify the sender.** A deterministic scoring step compares the sender's address to the brand's real domain. Claude supplies the official domain from its own knowledge for known brands, so a pitch from `nike-collabs.com` is compared against `nike.com`, not against itself.
4. **Save.** Files are written and committed. Optional: Google Sheet sync and Gmail labels.

### Sender confidence score

Starts at 50, then:

| Signal | Effect |
|---|---|
| Sender domain = brand's official domain (subdomains count) | +35 |
| Sent through a known creator platform (Grin, Aspire, CreatorIQ, ...) | +10, verify inside the platform |
| Sent by the agency named in the email | +5, verify the agency represents the brand |
| Passes DMARC / DKIM for the sender domain | +10 |
| Domain only known from the email itself (unknown brand) | -5 |
| Different, unrelated domain | -20 |
| Free email (gmail.com, outlook.com, ...) | -30 |
| Lookalike domain using the brand name (`nike-partners.com`) | -30 |
| Typosquat (`nlke.com`) | -40 |
| SPF / DKIM / DMARC failure | -25 |
| Reply-To points to a different domain | -20 |
| Display name claims the brand on a non-brand address | -10 |
| A later message in the thread comes from a new domain | -15 |
| Domain has no mail (MX) records | -15 |
| Content red flags (pay a fee, crypto, download a file, share logins, ...) | -10 each, max -30 |

| Score | Label |
|---|---|
| 80 to 100 | Verified |
| 60 to 79 | Likely legit |
| 40 to 59 | Unverified |
| 20 to 39 | Suspicious |
| 0 to 19 | Likely scam |
| NA | Brand's real domain could not be established, so there is nothing to match against (red flags are still listed) |

Every score includes the reasons, so you can see exactly why something was flagged. A high score means the email really came from that domain. It does not mean the deal terms are good.

---

## Setup (about 20 minutes, once)

### 1. Create the repo

Unzip this project (it is already a git repo with one commit), then:

```bash
cd sponsor-tracker
gh repo create partnership-tracker --private --source=. --push
```

No GitHub CLI? Create an empty **private** repo on github.com, then:

```bash
git remote add origin https://github.com/YOUR-USERNAME/partnership-tracker.git
git push -u origin main
```

### 2. Google Cloud: allow the script to read Gmail

1. Go to <https://console.cloud.google.com/>, create a project (e.g. "Partnership Tracker").
2. **APIs & Services > Library**: enable **Gmail API** (and **Google Sheets API** if you want the sheet).
3. **APIs & Services > OAuth consent screen** (Google Auth Platform): choose **External**, fill in the app name and your email, and add the Gmail account you want tracked as a **test user**.
4. **Publish the app** (Audience > Publish app, status "In production"). This matters: while the app is in "Testing", Google expires refresh tokens after 7 days and the hourly job would stop working. For personal use you do not need Google's verification; you will just click through an "unverified app" warning once.
5. **Credentials > Create credentials > OAuth client ID > Desktop app**. Download the JSON file.

### 3. Get a refresh token (on your computer)

```bash
pip install google-auth-oauthlib
python scripts/get_refresh_token.py ~/Downloads/client_secret_XXXX.json
#   add --sheets  if you'll use a Google Sheet
#   add --labels  if you'll set apply_gmail_labels: true
```

Sign in with the Gmail account to monitor. The script prints three values. Delete the downloaded JSON afterwards (never commit it).

### 4. Anthropic API key

Create one at <https://console.anthropic.com/> (Settings > API keys).

### 5. Add GitHub secrets

Repo **Settings > Secrets and variables > Actions > New repository secret**:

| Secret | Required |
|---|---|
| `GMAIL_CLIENT_ID` | yes |
| `GMAIL_CLIENT_SECRET` | yes |
| `GMAIL_REFRESH_TOKEN` | yes |
| `ANTHROPIC_API_KEY` | yes |
| `GOOGLE_SHEET_ID` | optional: the long ID in the sheet's URL, sheet owned by the same Google account |

Optional repo **variable** `CLAUDE_MODEL` overrides the model in `config.yaml` (e.g. `claude-haiku-5-5` to cut cost).

### 6. Run it

**Actions > Sync partnerships > Run workflow.** The first run looks back 60 days (`initial_lookback_days`). After that it runs every hour on its own. Open `PARTNERSHIPS.md` in the repo to see results.

---

## Tuning

All in `config.yaml`:

- `keywords`: add words your pitches commonly use.
- `platform_domains`: add any creator platforms you work with.
- `include_spam: true` if brand emails tend to land in spam (scams often do too, which is useful to see).
- `apply_gmail_labels: true` labels each thread *Partnerships/Verified sender*, *Check sender*, *Possible scam* or *Unverified sender* (requires `--labels` token).
- `max_llm_calls_per_run`: cost cap. Anything beyond it queues for the next run.

**Cost:** Claude is only called for keyword-matching new threads and for tracked threads with new replies. Typical inboxes use a handful of calls per hour, often zero.

**Running locally:** export the same environment variables, then `python -m tracker.main --dry-run` to preview without writing files. Tests: `pip install pytest && pytest`.

## Limits worth knowing

- GitHub's hourly schedule can start several minutes late at busy times; the lookback overlap covers this.
- Company type, industry and HQ location come from the email or Claude's general knowledge (`location_source` records which). Small or brand-new companies may show as unknown.
- The score checks *who sent it*, not whether the brand is reputable. Always confirm payment terms in a contract before delivering content.
