# Test Fixtures Provenance

- `cbe_502_error.json`: **REAL response** captured verbatim from `GET https://mbreciept.cbe.com.et/api/receipt/FT26350FQCGM` (HTTP `502`) during browser inspection on `2026-12-31` and re-confirmed on `2027-01-01` (both `FT26350FQCGM` and `TESTREF123` returned the same HTTP `502`). Used to verify that `502` returns honest `PROVIDER ERROR` (never `NOT FOUND`).
- `cbe_valid.json`: **Redacted fixture using the EXACT schema** extracted directly from CBE's live public viewer bundle (`https://mbreciept.cbe.com.et/_nuxt/LoI3fl8i.js`) on `2026-12-31`, with placeholder names (`<PAYER_NAME>`, `<RECEIVER_NAME>`) and masked accounts (`1****1234`, `1****5678`).
- `cbe_invalid.json`: **Synthetic `404` fixture** matching CBE's own frontend error handler (`LoI3fl8i.js`).
- `cbe_changed.json`: **Synthetic fixture** simulating an incompatible CBE JSON schema change (verifies parser returns `CHANGED PAGE`).
- `telebirr_valid.html`: **Synthetic fixture** modeled on public bilingual Telebirr receipt table labels (live `transactioninfo.ethiotelecom.et` receipts were verified directly from AletCloud in AS24757 with real references, returning `999.00 ETB`, `Payment date`, masked phone numbers, and `Completed`).
- `telebirr_invalid.html`: **Synthetic fixture** simulating a Telebirr "not found" page.
- `telebirr_changed.html`: **Synthetic fixture** simulating a changed Telebirr HTML layout (verifies parser returns `CHANGED PAGE`, never a false `VALID`).
- `telebirr_screenshot_qr.png`: **Synthetic redacted screenshot** (no real personal details) with `ethio telecom | telebirr` branding, `DLQ86J2P4M`, and a real scannable QR code pointing to `https://transactioninfo.ethiotelecom.et/receipt/DLQ86J2P4M`.
- `cbe_screenshot.png`: **Synthetic redacted screenshot** (no real personal details, no QR code) with `Commercial Bank of Ethiopia` header and `Reference No. (VAT Invoice No): FT26350FQCGM` for OCR testing.
- `blurry_receipt.png`: **Gaussian-blurred copy** (`radius=12`) of `cbe_screenshot.png` verifying blurry unreadable images are refused politely.
