# Ethiopian Payment Receipt Verifier Telegram Bot

A lightweight Python (`aiogram 3`) Telegram bot that helps Ethiopian sellers verify payment receipts across **19 Ethiopian banks and wallets** — **100% free & unlimited**, with native blue/green buttons and friendly Gemini AI support.

- **Photo / QR / OCR verification is intentionally disabled** to keep the bot fast, lightweight on free-tier hosting (no OpenCV / Tesseract / Pillow), and free from screenshot misreads. Sending a photo replies politely with instructions to paste the receipt link (or ID for supported banks).
- **Clean link-first menus:** Bank buttons show just the bank name; after tapping a bank, the bot tells you cleanly whether it needs a link or number (no messy example URLs). Tap **Support / AI** (or send `/banks`) to see the color-coded column (`🔵` = `LINK ONLY`, `🟢` = `LINK / ID`) and chat with Gemini AI support in natural Amharic or English once `GEMINI_API_KEY` is set.
- **Default language:** Amharic (`am`), with an **English (`en`)** switch in Settings.
- **Database:** SQLite via SQLAlchemy 2.0 (`users`, `subscriptions`, `checks`, `receipt_cache`, `provider_states`).

---

## Supported Banks & Input Modes

### Link only (`ሊንክ ብቻ`) — bot requires a full receipt URL
| Provider | Example Link | Why Link Only |
| --- | --- | --- |
| **CBE** | `https://mbreciept.cbe.com.et/<ReceiptID>` | Bare `FT...` codes return HTTP `502` on `mbreciept`; legacy PDF needs last 8 receiver digits |
| **Awash Bank** | `https://awashpay.awashbank.com:8225/-<base36>-<counter>` | Requires server counter token from SMS/app link |
| **Bank of Abyssinia (BoA)** | `https://cs.bankofabyssinia.com/slip/?trx=FT...<last5>` | Needs FT ref + last 5 account digits embedded in link |
| **Bunna Bank** | `https://online.bunnabanksc.com/receipt/#/<token>` | Requires full token hash from share link |
| **Zemen Bank** | `https://share.zemenbank.com/ft/<24-char>/pdf` | Requires 24-char share token |
| **Wegagen Bank** | `https://transinfo.wegagenbanksc.com.et:8183/?id=<24-char>` | Requires 24-char share ID |
| **Abay Bank** | `https://abaymobile.com.et/info/<27-char>` | Requires 27-char share token |
| **CBE Birr** | `https://cbepay1.cbe.com.et/aureceipt?TID=<REF>&PH=<PHONE>` | Needs full link so phone number isn't typed manually |
| **Nib Bank** | `https://receipt.ebirr.com/nib/<token>` | eBirr link-only receipt page |
| **Ahadu Bank** | `https://receipt.ebirr.com/ahadu/<token>` | eBirr link-only receipt page |
| **COOPay (Coopbank)** | `https://receipt.ebirr.com/coopay/<token>` | eBirr link-only receipt page |
| **KAAFI** | `https://receipt.ebirr.com/kaafimf/<token>` | eBirr link-only receipt page |
| **eBirr** | `https://receipt.ebirr.com/<tenant>/<token>` | Generic eBirr link-only receipt page |

### Link or ID (`ሊንክ/ቁጥር`) — receipt link preferred; ID also accepted
| Provider | Example Link | Note |
| --- | --- | --- |
| **Telebirr** | `https://transactioninfo.ethiotelecom.et/receipt/DLQ86J2P4M` | Verified live on AletCloud (AS24757); also accepts 10-char ID & forwarded SMS |
| **Amhara Bank** | `https://receipt.amharabank.com.et/?trx=FT...` | Link or `FT` + 5 digits + 5 chars |
| **Dashen Bank** | `https://receipts.dashenbanksc.com/receipt/B22W...` | Link or FT ref (not Transfer Reference) |
| **M-Pesa Ethiopia** | `https://m-pesabusiness.safaricom.et/api/receipt/getReceipt?trxNo=...` | Link or `trxNo` ID |
| **Siinqee Bank** | `https://receipts.siinqeebank.com:871/generate/<16-char>` | Case-sensitive; `max_retries=0` (~5 open limit) |
| **ZamZam Bank** | `https://receipt.zamzambank.com.et/receipt/<id>` | Link or numeric invoice ID |

> **Honest live-status note:** Only **Telebirr** has been verified returning a real `VALID` receipt live in production on AletCloud so far. The other 12 connectors are implemented from verified endpoint bundles / real invalid-response probes / MIT `1RB/cheki` specs — test each bank with one real customer share link on your Ethiopian host and report any `CHANGED PAGE` or `PROVIDER ERROR` via `/debug`. See [docs/providers.md](docs/providers.md).

---

## Setup & Run

```bash
python -m venv .venv
.venv\Scripts\Activate.ps1   # Windows PowerShell
pip install -r requirements.txt
pip install -r requirements-dev.txt  # for pytest
cp .env.example .env
# Set BOT_TOKEN, ADMIN_IDS, and optional GEMINI_API_KEY in .env
python -u main.py
```

Run tests:
```bash
pytest -v
```

---

## Admin Commands
- `/stats` — users, paid plans, banned users, today/total checks, status breakdown
- `/grant <user_id> <days>` — grant unlimited checks
- `/ban <user_id>` / `/unban <user_id>` — manage access
- `/providers` — UP/DOWN status with reset buttons
- `/debug` — last error, response time, and last success time per bank
- `/banks` — list all 13 banks and required input formats

---

## Security & Privacy Notes
- Keep `BOT_TOKEN` only in `.env` / AletCloud environment variables. Never commit `.env` or `*.db`.
- Account and phone numbers are masked in logs and replies.
- `receipt_cache` caches only `VALID` receipts (with `amount > 0`) for 24 hours.
