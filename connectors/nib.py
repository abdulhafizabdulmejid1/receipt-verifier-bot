from __future__ import annotations

from .ebirr import EBIRRBaseConnector


class NibConnector(EBIRRBaseConnector):
    provider_id = "nib"
    tenant = "nib"
    display_name = "Nib Bank"
    display_name_am = "ንብ ባንክ (Nib)"
    short_label = "Nib"
    short_label_am = "ንብ"
    input_example = "https://receipt.ebirr.com/nib/<token>"
