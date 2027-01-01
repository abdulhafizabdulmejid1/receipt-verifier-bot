from __future__ import annotations

from connectors.base import VerificationResult, VerificationStatus
from connectors.registry import build_default_registry
from db.models import User
from locales import all_keys, t
from services.masking import mask_account, redact_accounts_in_text
from services.verifier import apply_seller_check


def test_mask_account_variants():
    assert mask_account("10001234561234") == "1000****1234"
    assert mask_account("251911223344") == "2519****3344"
    assert mask_account("1****6171") == "1****6171"
    assert mask_account("123456") == "**3456"
    assert mask_account(None) == ""


def test_redact_accounts_in_log_text():
    line = "Error for account 10001234561234 and phone 251911223344"
    redacted = redact_accounts_in_text(line)
    assert "10001234561234" not in redacted
    assert "1000****1234" in redacted
    assert "2519****3344" in redacted


def test_registry_auto_discovers_telebirr_and_cbe():
    reg = build_default_registry()
    assert reg.ids()[:2] == ["telebirr", "cbe"]
    assert len(reg.ids()) == 13
    assert reg.get("cbe").input_mode == "link_only"
    assert reg.get("awash").input_mode == "link_only"
    assert reg.get("telebirr").input_mode == "link_or_id"
    assert reg.get("cbe").has_receipt_url("https://mbreciept.cbe.com.et/AbCdEf123456") is True
    assert reg.get("cbe").has_receipt_url("FT26350FQCGM") is False

    # Telebirr URL & ref
    conn, ref, _ = reg.auto_detect("https://transactioninfo.ethiotelecom.et/receipt/DLQ86J2P4M")
    assert conn.provider_id == "telebirr"
    assert ref == "DLQ86J2P4M"

    conn2, ref2, _ = reg.auto_detect("DLQ86J2P4M")
    assert conn2.provider_id == "telebirr"
    assert ref2 == "DLQ86J2P4M"

    # CBE URLs & FT ref
    cbe_conn, cbe_ref, _ = reg.auto_detect("https://mbreciept.cbe.com.et/FT26350FQCGM")
    assert cbe_conn.provider_id == "cbe"
    assert cbe_ref == "FT26350FQCGM"

    cbe_conn2, cbe_ref2, _ = reg.auto_detect("FT26350FQCGM")
    assert cbe_conn2.provider_id == "cbe"
    assert cbe_ref2 == "FT26350FQCGM"

    cbe_conn3, cbe_ref3, cbe_extra = reg.auto_detect("https://apps.cbe.com.et:100/?id=FT26350FQCGM12345678")
    assert cbe_conn3.provider_id == "cbe"
    assert cbe_ref3 == "FT26350FQCGM"
    assert cbe_extra == {"account_last8": "12345678"}


def test_seller_check_mismatch_amount_and_receiver():
    res = VerificationResult(
        status=VerificationStatus.VALID,
        provider="telebirr",
        reference="DLQ86J2P4M",
        amount=900.0,
        currency="ETB",
        receiver_name="Wrong Person",
        receiver_account="1000****9999",
    )
    user = User(
        user_id=1,
        expected_amount=1500.0,
        expected_receiver="Hamza Shop",
    )
    checked = apply_seller_check(res, user)
    assert checked.status == VerificationStatus.MISMATCH
    assert len(checked.mismatches) == 2
    fields = {m[0]: (m[1], m[2]) for m in checked.mismatches}
    assert fields["amount"] == ("1,500.00 ETB", "900.00 ETB")
    assert fields["receiver"] == ("Hamza Shop", "Wrong Person / 1000****9999")


def test_seller_check_matches_masked_account_suffix():
    res = VerificationResult(
        status=VerificationStatus.VALID,
        provider="telebirr",
        reference="DLQ86J2P4M",
        amount=1500.0,
        currency="ETB",
        receiver_name="Hamza Shop",
        receiver_account="1000****1234",
    )
    user = User(
        user_id=1,
        expected_amount=1500.0,
        expected_receiver="10009876541234",
    )
    checked = apply_seller_check(res, user)
    assert checked.status == VerificationStatus.VALID
    assert checked.mismatches == []


def test_locale_key_parity_am_and_en():
    am_keys = all_keys("am")
    en_keys = all_keys("en")
    assert am_keys == en_keys
    assert "ትክክለኛ" in t("am", "status_valid")
    assert "valid" in t("en", "status_valid").lower()
