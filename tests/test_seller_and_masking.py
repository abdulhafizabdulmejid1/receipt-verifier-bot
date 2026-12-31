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


def test_registry_auto_discovers_and_detects_providers():
    reg = build_default_registry()
    assert set(reg.ids()) >= {"telebirr", "cbe"}

    # Telebirr URL & ref
    conn, ref, extra = reg.auto_detect("https://transactioninfo.ethiotelecom.et/receipt/AID1OR3NN1")
    assert conn.provider_id == "telebirr"
    assert ref == "AID1OR3NN1"

    conn2, ref2, _ = reg.auto_detect("AID1OR3NN1")
    assert conn2.provider_id == "telebirr"
    assert ref2 == "AID1OR3NN1"

    # CBE URL, FT ref, and combined FT+last8
    c3, r3, _ = reg.auto_detect("https://mbreciept.cbe.com.et/AbCdEf987654")
    assert c3.provider_id == "cbe"
    assert r3 == "AbCdEf987654"

    c4, r4, e4 = reg.auto_detect("FT26012ABCDE")
    assert c4.provider_id == "cbe"
    assert r4 == "FT26012ABCDE"
    assert e4 == {}

    c5, r5, e5 = reg.auto_detect("FT26012ABCDE-12345678")
    assert c5.provider_id == "cbe"
    assert r5 == "FT26012ABCDE"
    assert e5 == {"account_last8": "12345678"}


def test_seller_check_mismatch_amount_and_receiver():
    res = VerificationResult(
        status=VerificationStatus.VALID,
        provider="cbe",
        reference="FT26012ABCDE",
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
        provider="cbe",
        reference="FT26012ABCDE",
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
    assert "VALID" in t("en", "status_valid")
