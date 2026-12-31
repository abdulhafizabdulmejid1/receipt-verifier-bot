# Test Fixtures Provenance

- `cbe_502_error.json`: **REAL response** captured verbatim from `GET https://mbreciept.cbe.com.et/api/receipt/FT26350FQCGM` (HTTP `502`) during browser inspection on `2026-12-31`. Used to verify that `502` returns `PROVIDER ERROR` (never `NOT FOUND`).
- `cbe_valid.json`: **Redacted fixture using the EXACT schema** extracted directly from CBE's live public viewer bundle (`https://mbreciept.cbe.com.et/_nuxt/LoI3fl8i.js`) on `2026-12-31`, with placeholder names (`<PAYER_NAME>`, `<RECEIVER_NAME>`) and masked accounts (`1****1234`, `1****5678`). Note: `GET /api/receipt/FT26350FQCGM` itself returned HTTP `502` from this host, so full live field values were NOT captured.
- `cbe_invalid.json`: **Synthetic `404` fixture** matching CBE's own frontend error handler (`LoI3fl8i.js`: `n===404 ? "Receipt not found. Please check the reference and try again."`).
- `cbe_changed.json`: **Synthetic fixture** simulating an incompatible schema change (verifies parser returns `CHANGED PAGE`).
- `telebirr_valid.html`: **Synthetic fixture** modeled on public bilingual Telebirr receipt table labels (`transactioninfo.ethiotelecom.et` timed out at TCP layer on `196.188.116.120:443` from this host).
- `telebirr_invalid.html`: **Synthetic fixture** simulating a Telebirr "not found" page.
- `telebirr_changed.html`: **Synthetic fixture** simulating a changed Telebirr HTML layout.
