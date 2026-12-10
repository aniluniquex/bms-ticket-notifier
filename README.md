# BMS Ticket & Seat Row Notifier

Monitors [BookMyShow](https://in.bookmyshow.com) and sends instant **Telegram** alerts when:
- 🎉 **Movie tickets get released** (first showtimes appear or new dates open for booking)
- 🎬 **A selected theatre adds a movie show** (new showtime or screen format added)
- 🟢 **Sold-out categories reopen**
- 🔓 **Selected rows or seats get unblocked** (supports specific rows like `G, H`, seat ranges like `G5-G12`, and minimum adjacent seats)

Includes a **local Web Dashboard + Background Monitor** (`app.py`) as well as **CLI / GitHub Actions** mode (`main.py`).

## Quick Start (Web App)

For laptop-independent monitoring, use [Free cloud deployment](#free-cloud-deployment).

Works with Python 3.11+ (uses only standard library if `requests` is not installed, or `uv sync` / `pip install requests`).

1. Run the app:
   ```bash
   python app.py
   ```
   (Or double-click `start_app.bat` on Windows.)
2. Your browser opens `http://127.0.0.1:8765`.
3. Configure **Telegram Settings**:
   - Message `@BotFather` on Telegram → `/newbot` → copy the **Bot Token**.
   - Message your new bot once, then get your **Chat ID** via `@userinfobot`.
   - Paste both into **Telegram & Monitor Settings** and click **Send Test Telegram**.
4. Add a **Watch**:
   - Paste any BookMyShow movie page URL (e.g. `https://in.bookmyshow.com/movies/chennai/.../buytickets/ET00478890`).
   - Click **Discover** to load available theatres and dates and click to select them.
   - Optionally enter **Selected Rows / Seats** (e.g., `G, H` or `G5-G12`) and **Min Adjacent Seats** (e.g., `2`).
   - Click **Save Watch** and **Check Now**!

## Seat Layout Inspection & Anti-Bot Note

- In the **Live Fetched Showtimes** panel, click **Inspect Seats** on any showtime to view its row-by-row seat map and add rows with one click.
- BookMyShow protects seat-layout endpoints with Cloudflare/WAF on some sessions. If direct API seat fetching returns HTTP 403/HTML challenge:
  - **Option A:** Paste your BookMyShow browser `Cookie` header in **Settings → Optional BMS Session Cookie**, OR
  - **Option B:** Install Playwright (`pip install playwright && playwright install chromium`) and set **Seat Layout Fetch Mode** to `Auto` or `Playwright Browser`.

## CLI / Headless Mode

```bash
# Test Telegram credentials
python main.py --test-telegram

# Run a single check (e.g. for cron / GitHub Actions)
python main.py

# Run continuously every 60 seconds
python main.py --watch --interval 60
```

Environment variables supported by `main.py`:
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`
- `BMS_URL`, `BMS_DATES`, `BMS_THEATRE`, `BMS_TIME`, `BMS_SHOW_TIMES`
- `BMS_ROWS` (e.g. `G,H` or `G5-G12`), `BMS_MIN_ADJACENT` (e.g. `2`)
- `BMS_COOKIE`, `BMS_SEAT_MODE`, `BMS_SEAT_API_URL`
- Optional email fallback: `RESEND_API_KEY`, `RESEND_TO_EMAIL`, `RESEND_FROM_EMAIL`

## Free cloud deployment

The dashboard uses Cloudflare Workers Free and D1. The Python checker runs on a standard GitHub-hosted runner for a public repository. Leave Cloudflare on its Free plan. Cloud state, watch settings, and alerts stay in private D1 storage. The public repository contains source code. The checker never commits database updates.

1. Copy the source changes to the public fork's default branch. Exclude the local `bms_notifier.db` and `bms_state.json` from the upload. If the fork already tracks those files, untrack them in the new commit while retaining your local copies. Disable the previous workflow until the updated workflow has replaced it.
2. In the Cloudflare Free account, activate the free `workers.dev` subdomain and create a D1 database named `bms-ticket-notifier`. Copy the account ID and database ID. Create an API token scoped to your account with **Workers Scripts: Edit** and **D1: Edit** permissions.
3. In the fork under **Settings → Secrets and variables → Actions**, add these entries.

   | Type | Name | Value |
   | --- | --- | --- |
   | Variable | `CLOUDFLARE_ACCOUNT_ID` | Cloudflare account ID |
   | Variable | `CLOUDFLARE_D1_DATABASE_ID` | D1 database ID |
   | Secret | `CLOUDFLARE_API_TOKEN` | Scoped Cloudflare token |
   | Secret | `CLOUD_RUNNER_KEY` | A unique random key of at least 32 characters |
   | Secret | `CLOUD_DASHBOARD_KEY` | A different random key of at least 32 characters. Use this to sign into the dashboard. |
   | Secret | `TELEGRAM_BOT_TOKEN` | Your rotated Telegram token. Chat ID `1277852757` is already configured. |
   | Secret (optional) | `TMDB_READ_TOKEN` | A free personal-use TMDB API read token for poster search |
   | Variable (optional) | `BMS_SEAT_API_URL` | A permitted HTTPS seat data endpoint if one is available for your use |

4. Under **Actions**, enable workflows for the fork and run **Deploy Free Cloud Dashboard**. Copy the resulting `https://…workers.dev` URL into the Actions variable `CLOUD_DASHBOARD_URL`.
5. Run **BMS Ticket Checker** once, then sign into the dashboard. Add a watch and use **Send Test Telegram**. Wait for the next runner cycle and confirm the message arrives. Scheduled checks can continue once both tests pass.

### Cloud limits

- GitHub's five-minute schedule can run late or be skipped. The dashboard queues watch edits, discovery, manual checks, and Telegram tests for the next runner cycle. A public fork's schedule can be disabled after 60 days of inactivity.
- The free plan has request and database quotas. Requests fail or wait for quotas to reset if capacity is exhausted. Watch intervals below five minutes are unavailable in cloud mode. Across many shows, seat checks are spread across successive runs.
- Keep the previously shared Telegram token revoked. Existing local watches can be recreated in the cloud dashboard. The cloud starts with a fresh private database.
- BookMyShow can omit screen identifiers, withhold seat maps or rate-limit a cloud IP. The cloud uses HTTP only and records those failures. Exact screens need a matching source label. A BookMyShow movie link is required for titles outside the bundled links. The optional TMDB search supplies movie metadata and posters.
- Alert history and pending messages survive a runner restart. Retries can rarely duplicate a notification if Telegram accepts a message and the runner loses the response or stops before saving delivery state.

### Local verification

```bash
python -B -m unittest discover -s tests
node tests/test_cloud_worker.mjs
node cloud/build.mjs
```
