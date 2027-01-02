from __future__ import annotations

from .ebirr import EBIRRBaseConnector


class KaafiConnector(EBIRRBaseConnector):
    provider_id = "kaafi"
    tenant = "kaafimf"
    display_name = "KAAFI"
    display_name_am = "ካፊ (KAAFI)"
    short_label = "KAAFI"
    short_label_am = "ካፊ"
    input_example = "https://receipt.ebirr.com/kaafimf/<token>"
