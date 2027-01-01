# Ethiopian Payment Receipt Verifier Telegram Bot

A Python (`aiogram 3`) Telegram bot that helps Ethiopian sellers verify **Telebirr** and **Commercial Bank of Ethiopia (CBE)** payment receipts against the providers' public receipt pages.

- **Input modes:** Transaction reference (`DLQ86J2P4M`, `FT...`), receipt URL (`transactioninfo.ethiotelecom.et/receipt/...`, `mbreciept.cbe.com.et/...`, `apps.cbe.com.et:100/?id=...`), forwarded confirmation SMS (Amharic or English), or a photo/image document containing a receipt QR code (decoded offline with `pillow` + `zxing-cpp` and always verified live — screenshots are never trusted without live verification).
- **Default language:** Amharic (`am`), with an **English (`en`)** switch in Settings.
- **Database:** SQLite via SQLAlchemy 2.0 (`users`, `subscriptions`, `checks`, `receipt_cache`, `provider_states`).
- **Extensible connectors:** Add another provider later by dropping one `.py` file into `connectors/` (with its config in `connectors/configs/<provider>.json`).

> **Live status notes:**
> - **Telebirr (`transactioninfo.ethiotelecom.et`):** Verified live on **AletCloud** (Ethio Telecom AS24757): HTTP `200`, ~1s response time, returning `Settled Amount`, `Payment date`, masked phone numbers, and `Completed`.
> - **CBE (`mbreciept.cbe.com.et/api/receipt/{id}`):** JSON schema extracted directly from CBE's live viewer bundle (`LoI3fl8i.js`). Sellers are **never** asked for customer account digits. Note that bare/older `FT...` codes (such as `FT26350FQCGM`) currently return HTTP `502` (`"Could not retrieve the transaction"`), which the bot honestly reports as **`PROVIDER ERROR`** (not `NOT FOUND`, does not charge daily quota, and does not trip the circuit breaker) with a tip to request the full `mbreciept.cbe.com.et/...` receipt link. See [docs/providers.md](docs/providers.md) for historical notes.

---

## Project Structure

```text
receipt-verifier-bot/
├── bot/
│   ├── handlers/          # start, verify (text/SMS/QR photos), history, settings, admin
│   ├── formatters.py      # HTML-escaped localized message formatting
│   ├── keyboards.py       # Inline menus & settings keyboards
│   └── states.py          # FSM states
├── connectors/
│   ├── configs/
│   │   ├── telebirr.json  # URLs, regexes, table labels, exclude terms
│   │   └── cbe.json       # URLs, regexes, JSON schema field mappings
│   ├── base.py            # ReceiptConnector interface + retry logic
│   ├── registry.py        # Auto-discovery + reference auto-detection
│   ├── telebirr.py        # 3-pass Telebirr HTML receipt parser
│   └── cbe.py             # CBE JSON receipt parser (mbreciept.cbe.com.et)
├── db/
│   ├── models.py          # SQLAlchemy models
│   └── session.py         # DB helpers (plans, 24h cache, duplicates, stats)
├── locales/
│   ├── am.json            # Amharic (default)
│   └── en.json            # English
├── services/
│   ├── cheki_fallback.py  # Optional opt-in cheki.et fallback (disabled by default)
│   ├── circuit_breaker.py # 3 failures in 5m -> DOWN, auto-closes after 2m
│   ├── config.py          # .env loader
│   ├── masking.py         # Account/phone masking & log redaction
│   ├── rate_limit.py      # Sliding-window rate limiter
│   ├── receipt_image.py   # Offline QR + Telebirr EMVCo Base64 TLV/CRC decoder
│   └── verifier.py        # Verification orchestration, hard timeout & seller check
├── docs/
│   └── providers.md       # Historical Step 0 & bank research findings
├── tests/
│   ├── fixtures/          # Sample valid/invalid/changed Telebirr & CBE responses
│   └── test_*.py
├── Dockerfile
├── main.py
├── requirements.txt
├── requirements-dev.txt
├── .env.example
└── README.md
```

---

## Setup & Run

1. **Install Python 3.11+ and dependencies:**
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .venv\Scripts\Activate.ps1
   # Linux / macOS:
   # source .venv/bin/activate

   pip install -r requirements.txt
   # For running tests:
   pip install -r requirements-dev.txt
   ```

2. **Configure `.env`:**
   ```bash
   cp .env.example .env
   ```
   Key variables:
   - `BOT_TOKEN` (required) — Telegram bot token from `@BotFather`
   - `ADMIN_IDS` — comma-separated numeric Telegram user IDs allowed to run admin commands and receive DOWN alerts
   - `DEFAULT_LANGUAGE` — `am` (default) or `en`
   - `HTTP_TIMEOUT_SECONDS` (`8`), `HTTP_MAX_RETRIES` (`1`), `VERIFY_HARD_TIMEOUT_SECONDS` (`20`)
   - `CACHE_TTL_HOURS` (`24`), `FREE_DAILY_LIMIT` (`5`)
   - `RATE_LIMIT_USER_PER_MIN` (`10`), `RATE_LIMIT_PROVIDER_PER_MIN` (`30`)
   - `CIRCUIT_BREAKER_THRESHOLD` (`3`), `CIRCUIT_BREAKER_WINDOW_SECONDS` (`300`), `CIRCUIT_BREAKER_COOLDOWN_SECONDS` (`120`)
   - `CHEKI_FALLBACK_ENABLED` (`false` by default) — optional fallback only on `CHANGED PAGE` / `PROVIDER ERROR`

3. **Run the bot:**
   ```bash
   python -u main.py
   ```
   When `PORT` is set by a hosting platform, `main.py` also exposes a lightweight `GET`/`HEAD` health endpoint on `0.0.0.0:$PORT`.

4. **Run automated tests:**
   ```bash
   pytest -v
   ```

---

## Deploying on AletCloud

- App Type: **Background worker** (connected to this GitHub repo; uses `Dockerfile`).
- Set `BOT_TOKEN` and `ADMIN_IDS` in the app's **Variables** tab using `+ Add Variable`.
- After pushing updates to `main`, click **Redeploy** in AletCloud.

---

## Admin Commands

Only users listed in `ADMIN_IDS` can run these commands:

- `/stats` — total users, active paid plans, banned users, total/today checks, status breakdown
- `/grant <user_id> <days>` — grant unlimited checks for `<days>` days
- `/ban <user_id>` — block a user from using the bot
- `/unban <user_id>` — lift a ban
- `/providers` — show UP/DOWN status and failure counts (with a button to reset a DOWN provider)
- `/debug` — show recent failures, last response time, last success time, and last error

---

## Security & Privacy Notes

- Never commit `.env` or `*.db`, and never share `BOT_TOKEN` or cloud PATs in chat. Rotate any exposed token before going live to customers.
- Account and phone numbers are masked in logs and replies (e.g. `2519****8519`, `1****1234`).
- The `checks` table stores only `user_id`, `reference`, `provider`, `result`, and `created_at`.
- The `receipt_cache` table caches only `VALID` receipts (with `amount > 0`) using masked account values for 24 hours.
