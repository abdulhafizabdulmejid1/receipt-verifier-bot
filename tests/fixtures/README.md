# Test Fixtures Provenance

- `telebirr_valid.html`: **Synthetic fixture** modeled on public bilingual Telebirr receipt table labels (live `transactioninfo.ethiotelecom.et` receipts were verified directly from AletCloud in AS24757 with real references, returning `999.00 ETB`, `Payment date`, masked phone numbers, and `Completed`).
- `telebirr_invalid.html`: **Synthetic fixture** simulating a Telebirr "not found" page.
- `telebirr_changed.html`: **Synthetic fixture** simulating a changed Telebirr HTML layout (verifies parser returns `CHANGED PAGE`, never a false `VALID`).
