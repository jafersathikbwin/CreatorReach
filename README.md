# CreatorReach

Find YouTube creators, score them, write personalised pitches with AI, send outreach and track replies - all from one local web app built with Streamlit.

> A web app: run it with `streamlit run app.py` and open it in your browser.

## What it does

| Tab | What you get |
|---|---|
| **Lead Scraper** | Search by niche or keyword across several countries at once. Only channels with a usable contact (email, LinkedIn, Instagram or X) are kept, and channels you already saved are skipped. |
| **Leads** | A lightweight CRM: search, filter, paginate, move leads through stages (New → Contacted → Replied → Demo booked → Not interested / Do not contact), add notes, export to Excel or CSV. |
| **Outreach** | Review and edit AI pitches inline, send selected emails with a test-to-myself button, daily limit, delay between emails and a clear reason for every failure. |
| **Settings** | API keys, SMTP, brand details, sending limits and an optional app password. Everything is saved to your local `.env`. |

### How leads are scored (maximum possible: 180 points)

- Subscribers: based on subscriber count (up to 65 points; sweet spot 10k-200k)
- Reach: based on total views (up to 30 points)
- Country: based on declared country (up to 25 points); if the channel declares none, the market it was found in earns partial credit
- Commercial intent: shop / course / sponsor / business-enquiry keywords, matched as whole words (50 points when detected)
- Directly emailable: 10 points when an email is available

The points earned from these rules are added together to calculate the lead's total score.

**Priority A = score ≥ 125.** The threshold is absolute, so priorities are comparable across searches. It lives in `src/database.py` (`PRIORITY_A_THRESHOLD`).

## Quick start

Requires Python 3.10+.

```bash
git clone https://github.com/jafersathikbwin/CreatorReach.git
cd CreatorReach
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                 # then add your keys (or use the Settings tab)
streamlit run app.py
```

Open <http://127.0.0.1:8501> in your browser. The server runs headless, so it does not open a tab by itself.

### You will need

- **YouTube Data API v3 key** - Google Cloud Console → enable *YouTube Data API v3* → create an API key.
- **Groq API key(s)** *(optional)* - for AI-written pitches. Without one, a plain template is used.
- **SMTP account** *(only to send)* - for Gmail or Outlook create an *App Password*; your normal password will not work.

### Optional: scraper fallback

The default YouTube API quota (10,000 units/day) allows roughly 100 search pages per day. When it runs out, the search is **paused and saved**, and you can resume the next day. If you also want a quota-free fallback, install the optional package:

```bash
pip install -r requirements-optional.txt
```

It is unofficial, depends on YouTube internals and may stop working - treat it as a convenience, not a guarantee.

## Usage

1. Open **Settings** and enter your YouTube API key. Add Groq key(s) for AI pitches and your SMTP details if you want to send email.
2. In **Lead Scraper**, pick a niche or type a keyword, choose the geo markets and the subscriber range, then press **Start new search**. If the YouTube quota runs out, a **Resume search** button appears so you can continue the next day.
3. In **Leads**, filter the saved channels, change a lead's stage, add notes and export the filtered list to Excel or CSV.
4. In **Outreach**, edit pitches inline, tick the leads to email, confirm the checkbox and press **Send selected**. Use **Send test to myself** first and **Write missing pitches** for leads that have none.

## Sending email responsibly

CreatorReach is built to make cold outreach less risky, but you are responsible for how you use it.

- Every email carries an unsubscribe line and your postal address (set it in Settings). Reply "unsubscribe" → set the lead's stage to **Do not contact**; those leads are never emailed.
- A **daily limit** (counted per UTC day) and a **delay between emails** protect your mailbox reputation. Start low and warm up a new mailbox slowly.
- Use **Send test to myself** before a real batch.
- Make sure outreach complies with the laws that apply to you and your recipients (e.g. CAN-SPAM, GDPR/PECR, CASL).
- Emails are only taken from public channel descriptions and links.

## Security

- API keys and the SMTP password are stored in `.env` (git-ignored, file permissions tightened on Linux/macOS).
- By default Streamlit listens on `127.0.0.1` only. If you host the app anywhere reachable by others, **set `APP_PASSWORD`** (Settings → Access protection) and put it behind HTTPS.
- Never commit `.env` or your `.db` file.
- Excel and CSV exports prefix cells that start with `=`, `+`, `-` or `@` with an apostrophe, so channel names and pitches cannot run as spreadsheet formulas.

## Configuration

All settings can be set in the Settings tab or in `.env` - see [`.env.example`](.env.example). Real environment variables override `.env`, which is handy for Docker and hosting.

## Technology stack

- Python 3.10+
- Streamlit for the web interface
- SQLite through the standard library `sqlite3` for local storage
- YouTube Data API v3 through `google-api-python-client` for channel search and statistics
- Groq SDK for AI-written pitches (optional)
- `smtplib` for email delivery over STARTTLS or SSL
- pandas and openpyxl for tables and Excel export
- `ytscrape` as an optional, unofficial scraper fallback
- `unittest` for the test suite

## Architecture

`app.py` is the only entry point. It renders four Streamlit tabs and calls into `src/`:

- **Sourcing** - `youtube_client.fetch_leads` searches the selected markets in rotation through the YouTube Data API, extracts contacts from channel descriptions, scores each channel with `database.calculate_lead_score`, stores new leads and asks `llm_pipeline` for a pitch for every lead that has an email. When the quota runs out it saves a resume snapshot and can fall back to the optional scraper.
- **Storage** - `database` keeps leads and the paused-search state in one SQLite file and migrates older schemas in place. The Leads and Outreach tabs read and update the same table.
- **Pitches** - `llm_pipeline` tries each Groq key and model in turn and uses a plain template when none works.
- **Sending** - `mailer.send_many` sends one message at a time with a delay and a daily cap and reports each result straight away, so `database` can record it.
- **Settings** - `config` reads `.env` and environment variables and writes changes back to `.env`.

## Project layout

```
app.py                  Streamlit UI (4 tabs)
src/config.py           Settings + safe .env read/write
src/database.py         SQLite schema, migrations, scoring, CRM queries
src/youtube_client.py   Contact extraction, geo-rotating search, resume, fallback
src/llm_pipeline.py     Groq failover + honest template fallback
src/mailer.py           SMTP (STARTTLS/SSL), throttling, daily cap, footer
src/export.py           Spreadsheet-safe export helpers
src/ui.py               Theme and UI helpers
tests/                  Unit tests (no network or API keys needed)
```

## Development

```bash
python -m unittest discover -s tests -t . -v
```

The tests use a temporary database and a fake YouTube API, so they run offline. GitHub Actions runs the same command on Python 3.10, 3.11 and 3.12 (`.github/workflows/ci.yml`).

## Known limitations

- Most creators do not publish an email in their description, so expect a modest share of leads to be directly emailable; the rest come with a LinkedIn / Instagram / X link for manual outreach.
- YouTube's `regionCode` biases search results toward a market; it does not guarantee the channel is based there.
- Sending runs inside the browser session, so keep the tab open while a batch is going out.
