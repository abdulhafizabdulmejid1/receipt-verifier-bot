from __future__ import annotations

from .ebirr import EBIRRBaseConnector


class AhaduConnector(EBIRRBaseConnector):
    provider_id = "ahadu"
    tenant = "ahadu"
    display_name = "Ahadu Bank"
    display_name_am = "አሐዱ ባንክ (Ahadu)"
    short_label = "Ahadu"
    short_label_am = "አሐዱ"
    input_example = "https://receipt.ebirr.com/ahadu/<token>"
