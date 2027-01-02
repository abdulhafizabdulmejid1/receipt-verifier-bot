# Test Fixtures Provenance

- `cbe_502_error.json`: **REAL response** captured verbatim from `GET https://mbreciept.cbe.com.et/api/receipt/FT26350FQCGM` (HTTP `502`) during browser inspection on `2026-12-31` and re-confirmed on `2027-01-01`.
- `cbe_valid.json`: **Redacted fixture using the EXACT schema** extracted directly from CBE's live public viewer bundle (`https://mbreciept.cbe.com.et/_nuxt/LoI3fl8i.js`).
- `cbe_invalid.json`: **Synthetic `404` fixture** matching CBE's own frontend error handler (`LoI3fl8i.js`).
- `cbe_changed.json`: **Synthetic fixture** simulating an incompatible CBE JSON schema change.
- `telebirr_valid.html`: **Synthetic fixture** modeled on public bilingual Telebirr receipt table labels (live `transactioninfo.ethiotelecom.et` receipts were verified directly from AletCloud in AS24757).
- `telebirr_invalid.html` / `telebirr_changed.html`: **Synthetic fixtures** simulating not-found and changed Telebirr HTML layouts.
- `awash_invalid.html`, `boa_invalid.json`, `bunna_failure.json`, `mpesa_invalid.json`, `zemen_invalid.json`, `amhara_500_error.json`, `ebirr_invalid.html`: **REAL error/invalid responses** captured from public endpoints during Step 0 / follow-up probes (names/accounts absent).
