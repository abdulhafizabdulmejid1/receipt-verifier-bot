# Ethiopian Payment Receipt Verifier Telegram Bot

A Python (`aiogram 3`) Telegram bot that helps Ethiopian sellers verify **Telebirr** and **Commercial Bank of Ethiopia (CBE)** payment receipts against the providers' public receipt pages.

- **Default language:** Amharic (`am`), with an **English (`en`)** switch in Settings.
- **Database:** SQLite via SQLAlchemy 2.0 (`users`, `subscriptions`, `checks`, `receipt_cache`, `provider_states`).
- **Extensible connectors:** Add a new bank/wallet by dropping one `.py` file into `connectors/` (with its config in `connectors/configs/<provider>.json`).

> **Important Step 0 finding:** See [docs/providers.md](docs/providers.md) before deploying to production. `mbreciept.cbe.com.et` (and its JSON API `/api/receipt/{id}`) was verified live, while `transactioninfo.ethiotelecom.et` timed out from the development host (likely geo-restricted to Ethiopian IPs) and no live valid reference was available during development.

---

## Project Structure

```text
receipt-verifier-bot/
├── bot/
│   ├── handlers/          # start, verify, history, settings, admin
│   ├── formatters.py      # HTML-escaped localized message formatting
│   ├── keyboards.py       # Inline menus & settings keyboards
│   └── states.py          # FSM states
├── connectors/
│   ├── configs/           # One JSON config per provider (URLs, selectors, fields)
│   │   ├── telebirr.json
│   │   └── cbe.json
│   ├── base.py            # ReceiptConnector interface + retry logic
│   ├── registry.py        # Auto-discovery + reference auto-detection
│   ├── telebirr.py
│   └── cbe.py
├── db/
│   ├── models.py          # SQLAlchemy models
│   └── session.py         # DB helpers (plans, cache, duplicates, stats)
├── locales/
│   ├── am.json            # Amharic (default)
│   └── en.json            # English
├── services/
│   ├── circuit_breaker.py # 3-failure DOWN breaker + cooldown
│   ├── config.py          # .env loader
│   ├── masking.py         # Account/phone masking & log redaction
│   ├── rate_limit.py      # Sliding-window rate limiter
│   └── verifier.py        # Verification orchestration & seller check
├── docs/
│   └── providers.md       # Step 0 real browser research findings
├── tests/
│   ├── fixtures/          # Sample valid/invalid/changed responses
│   └── test_*.py
├── main.py
├── requirements.txt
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
   ```

2. **Configure `.env`:**
   ```bash
   cp .env.example .env
   ```
   Edit `.env` and set:
   - `BOT_TOKEN` — your Telegram bot token from `@BotFather`
   - `ADMIN_IDS` — comma-separated numeric Telegram user IDs (required for `/stats`, `/grant`, `/ban`, `/unban`, `/providers`, and DOWN alerts)

3. **Run the bot:**
   ```bash
   python main.py
   ```

4. **Run automated tests:**
   ```bash
   pytest -v
   ```

---

## Adding a New Bank / Wallet

1. Create `connectors/configs/<provider_id>.json` with URLs, regexes, selectors/field names, and headers.
2. Create `connectors/<provider_id>.py` subclassing `ReceiptConnector` with `provider_id`, `display_name`, `extract_reference()`, `validate_reference()`, `matches_input()`, and `async def verify()`.
3. `connectors/registry.py` automatically discovers it on startup—no edits needed elsewhere!

---

## Admin Commands

Only users listed in `ADMIN_IDS` can run these commands:

- `/stats` — total users, active paid plans, banned users, total/today checks, status breakdown
- `/grant <user_id> <days>` — grant unlimited checks for `<days>` days
- `/ban <user_id>` — block a user from using the bot
- `/unban <user_id>` — lift a ban
- `/providers` — show UP/DOWN status and failure counts (with a button to reset a DOWN provider)

---

## Security & Privacy Notes

- Never commit `.env` or share `BOT_TOKEN` publicly. If a token was shared in chat, revoke/regenerate it in `@BotFather`.
- Account and phone numbers are masked in logs and replies (e.g. `1000****1234`, `2519****3344`).
- The `checks` table stores only `user_id`, `reference`, `provider`, `result`, and `created_at`.
- The `receipt_cache` table stores only masked account values and expires after 24 hours.
