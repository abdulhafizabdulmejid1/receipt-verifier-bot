from __future__ import annotations

from .ebirr import EBIRRBaseConnector


class CoopayConnector(EBIRRBaseConnector):
    provider_id = "coopay"
    tenant = "coopay"
    display_name = "COOPay (Coopbank)"
    display_name_am = "ኩፔይ / ኮኦፕ (COOPay)"
    short_label = "COOPay"
    short_label_am = "ኩፔይ"
    input_example = "https://receipt.ebirr.com/coopay/<token>"
