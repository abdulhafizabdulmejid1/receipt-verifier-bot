# Ethiopian Payment Receipt Providers — Step 0 Research

Date of live browser verification: `2026-12-31`  
Tool used: Built-in browser agent (visited real public URLs directly without proxies or credentials).

This file strictly separates **what was directly observed in the browser**, **what is cited from public documentation**, and **what could NOT be verified** from this environment.

---

## 1. Telebirr (Ethio Telecom)

### URLs Checked in Browser
| URL | Result |
| --- | --- |
| `https://transactioninfo.ethiotelecom.et/receipt/INVALIDREF00` | **FAILED — `net::ERR_CONNECTION_TIMED_OUT`** (10s navigation timeout; no HTTP status, no HTML received) |
| `https://transactioninfo.ethiotelecom.et/receipt/AID1OR3NN1` | **FAILED — `net::ERR_CONNECTION_TIMED_OUT`** (10s navigation timeout; no HTTP status, no HTML received) |
| `https://transactioninfo.ethiotelecom.et/receipt/DLQ86J2P4M` *(real reference from user's Telebirr app screenshot)* | **FAILED — `net::ERR_CONNECTION_TIMED_OUT`** (10s navigation timeout; no HTTP status, no HTML received) |

### Summary of Findings
- **Exact URL pattern (from public sources, not directly reachable from this host):**  
  `https://transactioninfo.ethiotelecom.et/receipt/{reference}`
- **Input fields:** None required on the URL itself (reference is passed as the path segment `{reference}`). No extra field (like account last digits) is documented for Telebirr.
- **Response type (public sources, UNVERIFIED live):** Server-rendered bilingual (English / Amharic) HTML table page.
- **Captcha / Login wall / Bot block:** Could **not** be verified live due to TCP connection timeout (`net::ERR_CONNECTION_TIMED_OUT`). Public third-party guides note that `transactioninfo.ethiotelecom.et` commonly only responds to **Ethiopian local network IPs** (geo-restricted / unreachable from many international hosts).
- **Valid reference format (public sources):** 10–14 uppercase alphanumeric characters (commonly seen prefixes include `AID`, `DET`, `CHQ`, `DAB`, `DJA`, etc., e.g. `AID1OR3NN1`).
- **Invalid reference behavior:** **UNVERIFIED live.** Must be tested from an Ethiopian IP with a real invalid reference to confirm the exact HTTP status and "not found" text/selector.
- **Documented receipt field labels (public sources, UNVERIFIED live HTML structure):**
  - Payer Name (`የከፋይ ስም`) / Payer Telebirr Number
  - Credited Party name (`የገንዘብ ተቀባይ ስም`) / Credited Party Account No
  - Transaction Status (`Completed`, etc.)
  - Settled Amount (`የተከፈለው መጠን`) / Total Paid Amount / Service fee / VAT
  - Invoice No. / Receipt No.
  - Payment date / time
- **Terms of service / automation notes:** Public search did not surface an official open Telebirr receipt-scraping API. Heavy automated polling risks IP throttling or WAF blocks. Confirm Ethio Telecom's current terms before high-volume commercial use, and deploy on an Ethiopian network (or authorized relay) if geo-blocked.

### What Must Be Confirmed Manually (on an Ethiopian IP)
1. Open `https://transactioninfo.ethiotelecom.et/receipt/INVALIDREF00` — confirm HTTP status, page HTML, and exact "not found" message.
2. Open a real valid receipt URL — confirm exact HTML `<table>` / `<tr>` / `<td>` labels, CSS classes, whether captcha or bot check appears, and whether any JavaScript rendering (Playwright) is needed.
3. Save the real sanitized HTML (with personal details redacted) into `tests/fixtures/telebirr_valid.html` and `tests/fixtures/telebirr_invalid.html`, then update `connectors/configs/telebirr.json` if any label or selector differs.

---

## 2. Commercial Bank of Ethiopia (CBE)

### URLs Checked in Browser
| URL | HTTP Status | Result |
| --- | --- | --- |
| `https://mbreciept.cbe.com.et/` | `404` | **REACHABLE.** HTML Nuxt.js SPA (`CBE Receipt Viewer`). Renders SVG `404` / `Page Not Found` / `Sorry, the page you are looking for doesn't exist or has been moved.` |
| `https://mbreciept.cbe.com.et/TESTREF123` | HTML `200`, API `502` | **REACHABLE.** SPA loads (`Loading receipt…`), then calls **`GET https://mbreciept.cbe.com.et/api/receipt/TESTREF123`** which returns JSON HTTP `502`. Renders `Oops! Something went wrong` / `Failed to fetch receipt details. Please try again.` + `Try Again` button. |
| `https://apps.cbe.com.et:100/?id=FT25001TEST012345678` | None | **FAILED — `net::ERR_CONNECTION_RESET`.** Connection reset before HTTP response. |
| `https://cbepay1.cbe.com.et/` | Redirect → `200` | Redirected to `https://cbepay1.cbe.com.et/customError.html?aspxerrorpath=/CBEBirr.asmx` showing red `<h1>Invalid Access Request</h1>` (legacy CBE Birr portal, not CBE mobile banking receipt viewer). |

*(Note the bank's official domain spelling: `mbreciept.cbe.com.et` with `ie`, not `ei`.)*

### Directly Observed Details for `mbreciept.cbe.com.et`
- **Page URL:** `https://mbreciept.cbe.com.et/{reference}` (note: no text input form on the page; the reference is a path segment).
- **Underlying JSON endpoint observed in browser network requests:**  
  `GET https://mbreciept.cbe.com.et/api/receipt/{reference}`
- **Captcha / Login wall / Bot block:** **None observed** on `mbreciept.cbe.com.et` (no captcha, no login prompt, no Cloudflare challenge).
- **Observed invalid reference JSON response (HTTP `502`, verbatim):**
  ```json
  {
    "error": true,
    "url": "https://mbreciept.cbe.com.et/api/receipt/TESTREF123",
    "statusCode": 502,
    "statusMessage": "Could not retrieve the transaction. Please try again later.",
    "message": "Could not retrieve the transaction. Please try again later."
  }
  ```
  > **Important observation:** For an invalid reference (`TESTREF123`), the CBE viewer API returned HTTP **`502`** (not `404`) with `"Could not retrieve the transaction. Please try again later."`. Because a real outage also returns `502`/`503`, this connector treats:
  > - If `mbreciept.cbe.com.et` returns `502` + `"Could not retrieve the transaction"`, it is **honestly reported as `PROVIDER ERROR`** (never `NOT FOUND`, never `VALID`).
- **Valid reference response schema:** **UNVERIFIED live with a real Receipt ID** (only bare `FT26350FQCGM` was available; schema extracted directly from CBE's live `LoI3fl8i.js` bundle).

### Follow-Up CBE Investigation (`2027-01-01`) — Proving the ID Format & `502` Cause

Directly inspected live responses and CBE's live Nuxt JS bundle `https://mbreciept.cbe.com.et/_nuxt/LoI3fl8i.js` (note: browser subagent was canceled by user mid-run; direct `httpx` requests captured the exact HTML, JS bundle, and JSON API responses verbatim).

#### Verbatim JS Bundle Code (`LoI3fl8i.js`)
```js
L = c(),
oe = d(() => String(L.params.id || ``)),
...
j.value = await et(`/api/receipt/${encodeURIComponent(oe.value)}`)
```
Error mapping `z` in `LoI3fl8i.js`:
- `404` -> `"Receipt not found. Please check the reference and try again."`
- `400` -> `"Invalid receipt reference."`
- `429` -> `"Too many requests. Please wait a moment and try again."`
- `503` -> `"The service is busy. Please try again shortly."`
- Anything else (including `502`) -> `"Failed to fetch receipt details. Please try again."`

#### Side-by-Side Live Endpoint Comparison (`2027-01-01`)
| Request | HTTP Status | Observed Response |
| --- | --- | --- |
| `GET https://mbreciept.cbe.com.et/FT26350FQCGM` | `200` | HTML SPA (`CBE Receipt Viewer`, 3441 bytes); JS calls `/api/receipt/FT26350FQCGM` |
| `GET https://mbreciept.cbe.com.et/FT26350FQCGM00000000` | `200` | HTML SPA (`CBE Receipt Viewer`, 3449 bytes); JS calls `/api/receipt/FT26350FQCGM00000000` |
| `GET https://mbreciept.cbe.com.et/?id=FT26350FQCGM` | `404` | HTML `Page Not Found` (2143 bytes) — viewer does **not** read `?id=` |
| `GET https://mbreciept.cbe.com.et/api/receipt/FT26350FQCGM` | `502` | `{"error":true,"statusCode":502,"statusMessage":"Could not retrieve the transaction. Please try again later."}` |
| `GET https://mbreciept.cbe.com.et/api/receipt/FT26350FQCGM00000000` | `502` | Exact same `502` JSON (`"Could not retrieve the transaction. Please try again later."`) |
| `GET https://mbreciept.cbe.com.et/api/receipt/FT26350FQCGM12345678` | `502` | Exact same `502` JSON |
| `GET https://mbreciept.cbe.com.et/api/receipt/FT26350FQCGM-12345678` | `502` | Exact same `502` JSON |
| `GET https://mbreciept.cbe.com.et/api/receipt?id=FT26350FQCGM` | `404` | `{"error":true,"statusCode":404,"statusMessage":"Page not found: /api/receipt?id=FT26350FQCGM"}` |
| `GET https://mbreciept.cbe.com.et/api/receipt/TEST12345678` | `502` | Exact same `502` JSON |
| `GET https://apps.cbe.com.et:100/?id=FT26350FQCGM00000000` | Timeout | `ConnectTimeout: timed out` (previously `ERR_CONNECTION_RESET`) |

#### Conclusion (Proven, Not Guessed)
1. **`mbreciept.cbe.com.et` does NOT append 8 digits and does NOT use `?id=`.** It passes `route.params.id` verbatim to `GET /api/receipt/{id}` with no cookies, no captcha, and no suffix.
2. **Adding 8 arbitrary digits (`FT26350FQCGM00000000`, `FT26350FQCGM12345678`, `FT26350FQCGM-12345678`) returned the exact same HTTP `502`.**
3. **Why a real customer's link works while bare `FT26350FQCGM` fails:** As confirmed by `1RB/cheki` (`python/cheki/banks/cbe.py`), CBE's modern `mbreciept.cbe.com.et/<RECEIPT_ID>` viewer uses an **opaque Receipt ID share token** generated by the CBE app (while `FT26350FQCGM` appears *inside* the JSON as `payment.referenceNo`). Without that share link/Receipt ID, only the **legacy** `apps.cbe.com.et:100/?id=<FT><LAST_8_DIGITS_OF_RECEIVING_ACCOUNT>` PDF endpoint exists — which requires the **last 8 digits of the receiving account** AND is currently timing out from this machine.
4. **Honest bot behavior:** Removed the misleading claim that sellers "never need the account number." The bot now tells sellers honestly in Amharic/English: *"Ask the customer to share the receipt link from the CBE app and paste it here."* It accepts `mbreciept.cbe.com.et/<id>`, `mbreciept.cbe.com.et/api/receipt/<id>`, `mbreciept.cbe.com.et/?id=<id>`, `apps.cbe.com.et:100/?id=<FT><optional 8 digits>`, forwarded SMS `FT...` codes, and QR/OCR screenshots. It never returns `VALID` unless `amount > 0`, sender, `receiver`, and `transaction_date` are all parsed from a real HTTP `200` JSON response.
- **Extra field requirement (FT references vs Receipt IDs):**
  - Modern CBE mobile banking app receipts generate a share link/ID on `https://mbreciept.cbe.com.et/{receipt_id}` which resolves without needing an account number.
  - Legacy / SMS **`FT...` references** (typically `FT` + 10 alphanumeric chars, e.g. `FT26XXXXXXXX`) often require the **last 8 digits of the account number** (commonly the receiver account) on CBE's legacy PDF endpoint (`https://apps.cbe.com.et:100/?id={FT}{last8}`), which returned `net::ERR_CONNECTION_RESET` from this host.
  - Our CBE connector supports:
    1. A full `mbreciept.cbe.com.et/{id}` URL or short receipt token (calls `https://mbreciept.cbe.com.et/api/receipt/{id}` via `httpx` directly — no Playwright needed because it is a JSON API!).
    2. A raw `FT...` reference (12 chars) — the bot asks for the **last 8 digits of the account number** (optional/skippable) and passes it as `extra={"account_last8": "..."}`. If `mbreciept.cbe.com.et/api/receipt/{ref}` succeeds, great; if `account_last8` is provided and `mbreciept` cannot find it, the connector can optionally attempt the configured legacy PDF URL (`apps.cbe.com.et:100/?id={ref}{last8}`) only when `CBE_ENABLE_LEGACY_ENDPOINT=true` (disabled by default until verified on an Ethiopian IP).
- **Terms of service / automation notes:** CBE's published mobile banking terms (`combanketh.et`) focus on customer PIN/password confidentiality, e-receipt rights, and bank secrecy under NBE regulations. No official public third-party receipt-check API was found. Only public receipt URLs are used with strict rate limiting. Review CBE's terms before high-volume commercial deployment.

### What Must Be Confirmed Manually (with a Real Valid CBE Reference)
1. Open a real `https://mbreciept.cbe.com.et/{REAL_RECEIPT_ID}` in browser DevTools → Network tab and copy the exact JSON response of `/api/receipt/{REAL_RECEIPT_ID}` (redact personal names/accounts).
2. Confirm the exact JSON keys for: amount, currency, sender name/account, receiver name/account, date/time, and status.
3. Update `connectors/configs/cbe.json` field lists to match the exact real response keys.
4. Test with a real invalid `FT...` reference to confirm whether `mbreciept.cbe.com.et/api/receipt/{FT}` returns HTTP `404`, `400`, or the observed `502` JSON payload.
## Follow-Up Fix Research (`2026-12-31`)

### CBE `FT26350FQCGM` Live Browser Check & Viewer Bundle Analysis
- Opened `https://mbreciept.cbe.com.et/FT26350FQCGM` in the browser:
  - HTML document: `200 OK`
  - Single API fetch made by the page: `GET https://mbreciept.cbe.com.et/api/receipt/FT26350FQCGM` (no suffix, no query param, no cookie, no captcha).
  - Response from this host: **HTTP `502`** JSON:
    ```json
    {
      "error": true,
      "url": "https://mbreciept.cbe.com.et/api/receipt/FT26350FQCGM",
      "statusCode": 502,
      "statusMessage": "Could not retrieve the transaction. Please try again later.",
      "message": "Could not retrieve the transaction. Please try again later."
    }
    ```
  - **Root cause found:** Our first connector incorrectly mapped HTTP `502` + `"Could not retrieve the transaction"` to **`NOT FOUND`**. That is why the user's real valid receipt `FT26350FQCGM` falsely showed `NOT FOUND`. It is now honestly mapped to **`PROVIDER ERROR`**.
- **Exact JSON schema extracted directly from CBE's live public viewer JS (`https://mbreciept.cbe.com.et/_nuxt/LoI3fl8i.js`):**
  - Top-level object contains `payment`, `customer`, `amountInWords`, `qrCodeBase64`.
  - `payment` fields: `payer`, `payerAccount`, `receiver`, `receiverAccount`, `dateTime`, `referenceNo`, `reason`, `amount`, `commission`, `vatOnCommission`, `disasterRecovery`, `totalDebited`, `status`, `thirdPartyStatus`, `statusDesc`, `platformTransactionType`, `otherBank`, `merchant`, `billPayment`.
  - Error status codes handled by CBE's own frontend: `404` (receipt not found), `400` (invalid receipt reference), `429` (too many requests), `503` (service busy), other (fetch failure).
  - **Fix applied:** Updated `connectors/configs/cbe.json` and `connectors/cbe.py` to read `payment.*` (plus `merchant`, `otherBank`, `billPayment` fallbacks) and match CBE's exact `thirdPartyStatus` / `status` / `statusDesc` failure logic. Removed prompting sellers for account digits (`extra_field = None`).

### Telebirr Timing Diagnostic (`transactioninfo.ethiotelecom.et`)
Measured directly from this machine (`Python` diagnostic script, no proxy env vars, Playwright not installed):
- **DNS resolution:** `100.4 ms` -> `AF_INET` **`196.188.116.120`**
- **TCP connect `:443`:** FAILED in **`8014.0 ms`** (`TimeoutError: timed out`)
- **TCP connect `:80`:** FAILED in **`5000 ms`** (`TimeoutError: timed out`)
- **`httpx` GET with browser headers:** FAILED in **`12641.1 ms`** (`ConnectTimeout: timed out`)
- **`httpx` GET with `verify=False` (diagnostic only):** FAILED in **`8044.3 ms`** (`ConnectTimeout: timed out`)
- **Playwright installed locally:** `False` — and because raw TCP `:443` and `:80` both time out before TLS/HTTP, neither browser headers nor Playwright can bypass a network-layer timeout from this host.
- **Fixes applied:** Reduced per-attempt timeout to `8s` with `1` retry, added a **hard `20s` total `asyncio.wait_for` cap** so `"Checking..."` never hangs, changed circuit breaker to **3 failures within 5 minutes** with **2-minute auto-close**, and added **`/debug`** admin command showing last error, response time, and last success time per provider.

---

## 3. All 11 Ethiopian Providers Live Probe (`2026-12-31`, Wi-Fi `192.168.8.16`)

| Provider | Endpoint Tested | Result | Included in Bot? |
| --- | --- | --- | --- |
| **Bank of Abyssinia (BoA)** | `https://cs.bankofabyssinia.com/api/onlineSlip/getDetails/?id=FT26000TEST0` | TCP OK `236ms`, HTTP `200` JSON (`1.9s`), invalid body verbatim: `body[0]["Payer's Name"] == "Invalid reference number"` | **YES** (`boa.py` + `boa.json`; valid field keys still need 1 real slip) |
| **M-Pesa Ethiopia** | `https://m-pesabusiness.safaricom.et/api/receipt/getReceipt?trxNo=TESTREF123` | TCP OK `129ms`, HTTP `200` JSON (`1.5s`), invalid body verbatim: `{"responseCode":"2032","responseDescription":"The transaction receipt number does not exist."}` | **YES** (`mpesa.py` + `mpesa.json`; valid field keys still need 1 real ref) |
| **Awash Bank (AwashPay)** | `https://awashpay.awashbank.com:8225/-{token}` | TCP OK `235ms`, HTTP `200` HTML (`1.5s`), no captcha. **Live discovery (`2027-01-01`):** nginx returns **`403 Forbidden`** without leading `-`, and HTTP `200` `"Invalid receipt id"` with leading `-`. | **YES** (`awash.py` + `awash.json`; now auto-prepends `-` & matches `"invalid receipt id"`) |
| **Zemen Bank** | `https://share.zemenbank.com/ft/TESTTOKEN/pdf` | TCP OK `163ms`, HTTP `404` JSON (`1.3s`), invalid body verbatim: `{"messages":"Transaction not found.","status":"404"}` | **YES** (`zemen.py` + `zemen.json`; valid PDF returns `CHANGED PAGE` until real PDF sample parsed) |
| **CBE** | `https://mbreciept.cbe.com.et/api/receipt/FT26350FQCGM` | TCP OK `176ms`, HTTP `502` (`1.5s`), real schema extracted from `LoI3fl8i.js` | **YES** (already included) |
| **Telebirr** | `https://transactioninfo.ethiotelecom.et/receipt/DLQ86J2P4M` | **100% PRODUCTION VERIFIED ON ALETCLOUD (`2027-01-01 01:26`)!** Returned real `VALID`: **`999.00 ETB`**, real sender/receiver (masked), real date **`26-12-2026 12:17:20`**, `Completed`. | **YES** (+ EMVCo Base64 TLV CRC-16 QR decoder) |
| **CBE Birr** | `https://cbepay1.cbe.com.et/aureceipt?TID=...&PH=...` | TCP OK `174ms`, HTTP `200` ASP.NET WebForms (`__VIEWSTATE`, needs `TID` + payer phone) | **NO** (skipped until verified with real `TID`+`PH` & without asking unknown info) |
| **Dashen Bank** | `https://receipts.dashenbanksc.com/receipt/...` | TCP OK `165ms`, HTTP `ConnectTimeout` (`15s`) | **NO** (timed out) |
| **Coopay-Ebirr** | `https://transactioninfo.ebirr.com/...` | `DNS FAIL` (`gaierror`) | **NO** (DNS failed) |
| **Wegagen Bank** | `https://transinfo.wegagenbanksc.com.et:8011/...` | TCP OK `163ms`, `RemoteProtocolError: Server disconnected` | **NO** (disconnected) |
| **Siinqee Bank** | `https://receipts.siinqeebank.com:871/...` | TCP FAIL (`196.189.159.25:871` timed out) | **NO** (timed out) |
| **Amhara Bank** | `https://transaction.amharabank.com.et/{ref}` | TCP OK `345ms`, exact keys extracted from `receipt.amharabank.com.et/static/js/main.6e221367.js`, invalid ref HTTP `500` -> `PROVIDER ERROR` | **YES** (`amhara.py` + `amhara.json`) |
| **Bunna Bank** | `https://online.bunnabanksc.com/st_backend/api/v1/advice?data={token}` | TCP OK `245ms`, HTTP `200` JSON, keys extracted from `main.1470565b28420416.js`, invalid token `{"status":"FAILURE","message":"Something went wrong!"}` -> `PROVIDER ERROR` | **YES** (`bunna.py` + `bunna.json`) |
| **Berhan Bank** | `https://transactioninfo.berhanonline.et/ereceipt/{ref}.pdf` | TCP FAIL (`196.188.232.43:443` timed out) | **NO** (timed out) |
| **Abay Bank** | `https://abaymobile.com.et/info/{token}` | TCP FAIL (`213.55.103.77:443` timed out) | **NO** (timed out) |
| **ZamZam Bank** | `https://receipt-backend.zamzambank.com.et/api/v1/invoice/{id}` | Frontend loaded once (`200`), backend API timed out (`ConnectTimeout`) | **NO** (timed out) |
| **Ahadu Bank** | `https://receipt.ahadubank.com/` | TCP FAIL (`196.188.173.52:443` timed out) | **NO** (timed out) |
| **Oromia Bank** | `https://receipt.oromiabank.com/` | `DNS FAIL` (`gaierror`) | **NO** (DNS failed) |




---

## 4. Complete 13-Provider Matrix (Upgraded `2027-01-01` using MIT `1RB/cheki` protocol specs)

| Provider | What the Seller Must Paste / Send | Response Format | Live Status |
| --- | --- | --- | --- |
| **Telebirr** | Reference (e.g. `DLQ86J2P4M`), link, or **in-app QR photo** | HTML | **Verified live on AletCloud** (`999.00 ETB`, `26-12-2026 12:17:20`) |
| **CBE** | Full `mbreciept.cbe.com.et/...` link or Receipt ID (bare `FT...` may return `502`) | JSON | Schema verified from live `LoI3fl8i.js`; needs 1 real `mbreciept` ID test |
| **Awash Bank** | **Full SMS share link** (`awashpay.awashbank.com:8225/-<base36>-<counter>`) or QR photo. *(Bare numeric Transaction ID like `261227100913336` CANNOT open the receipt — Awash requires the counter token!)* | HTML | Invalid response verified live; real valid link test needed |
| **Bank of Abyssinia** | Full slip link (`/slip/?trx=...`) or **QR photo** (auto-decrypts AES-256-CBC to get `ref + last5`, then verifies live!) | JSON | Invalid response verified live; real slip/QR test needed |
| **M-Pesa Ethiopia** | Reference (`trxNo`) or link | PDF-in-JSON (`base64Data`) | Invalid `2032` verified live; PDF parser added via `pypdf` |
| **Dashen Bank** | **FT Ref** (e.g. `B22W...`) or link (not the longer Transfer Reference) | HTML / PDF | Added (`dashen.py`); test on AletCloud |
| **Amhara Bank** | FT Ref (`FT` + 5 digits + 5 alnum) or `receipt.amharabank.com.et/?trx=...` | JSON | Bundle & protocol verified (`status=="MAT"`); test on AletCloud |
| **Bunna Bank** | **Full receipt link** (`online.bunnabanksc.com/receipt/#/...`) or QR photo | JSON | Invalid response verified live; real schema fixed |
| **Zemen Bank** | **Full share link** (`share.zemenbank.com/ft/{24-char}/pdf`) or QR photo | PDF | Invalid `404` verified live; PDF parser added via `pypdf` |
| **Wegagen Bank** | **Full share link** (`:8183/?id={24-char}`) or 24-char share ID | JSON | Added (`wegagen.py`); test on AletCloud |
| **Abay Bank** | **Full share link** (`abaymobile.com.et/info/{27-char}`) or QR photo | HTML | Added (`abay.py`); test on AletCloud |
| **Siinqee Bank** | Exact case-sensitive 16-char ref or link (`max_retries=0`, limited opens!) | HTML / PDF | Added (`siinqee.py`); test on AletCloud |
| **ZamZam Bank** | Receipt link (`receipt.zamzambank.com.et/receipt/{id}`) or numeric ID | JSON | Added (`zamzam.py`); test on AletCloud |

> **Why Awash `261227100913336` failed:** It is **not** a bug in the bot. AwashPay's SMS URL is `https://awashpay.awashbank.com:8225/-2KLI2N773S-<counter>` (where `2KLI2N773S` is base-36 of `261227100913336`, plus a 6-char server counter token that only appears in the SMS link). The bot now immediately explains this in Amharic/English without wasting a network call.

---

## 5. Additional Banks Probed (`2027-01-02`, expanded to 19 providers)

| Provider | Endpoint | Live Probe Result | Added? |
| --- | --- | --- | --- |
| **eBirr** (`ebirr`) + **Nib** (`nib`), **Ahadu** (`ahadu`), **COOPay** (`coopay`), **KAAFI** (`kaafi`) | `https://receipt.ebirr.com/{tenant}/{token}` | **HTTP `200`** live (`Not Found Page`, saved in `tests/fixtures/ebirr_invalid.html`) | **YES** (Link only) |
| **CBE Birr** (`cbebirr`) | `https://cbepay1.cbe.com.et/aureceipt?TID={ref}&PH={phone}` | Timed out from local Wi-Fi today; PDF schema verified in `1RB/cheki` against 2 real receipts | **YES** (Link only) |
| **Hijra Bank** | `https://receipt.hijradigital.com/pdf?refNo={REFNO}` | SSL error: **`certificate has expired`** | **NO** (unsafe TLS) |
| **Rammis Bank** | `https://invoice.rammisbank.et/pdf?refNo={REFNO}` | `ConnectTimeout` | **NO** (unreachable) |
| **Berhan Bank** | `https://transactioninfo.berhanonline.et/ereceipt/{ref}.pdf` | `ConnectTimeout` | **NO** (unreachable) |
| **Oromia Bank** | `https://obinfo.oromiabank.com/` | HTTP `200` landing portal only — no verified receipt endpoint | **NO** (no receipt API) |
