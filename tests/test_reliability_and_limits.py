from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from connectors.base import ReceiptConnector, VerificationResult, VerificationStatus
from connectors.registry import ConnectorRegistry
from db.models import utcnow
from db.session import Database
from services.circuit_breaker import CircuitBreaker
from services.config import Settings
from services.rate_limit import SlidingWindowRateLimiter
from services.verifier import VerificationService


class FakeConnector(ReceiptConnector):
    provider_id = "fake"
    display_name = "FakePay"

    def __init__(self, responses: list[VerificationResult]):
        super().__init__()
        self.responses = list(responses)
        self.calls = 0

    def extract_reference(self, text: str) -> tuple[str, dict[str, str]] | None:
        return text.strip().upper(), {}

    def validate_reference(self, reference: str) -> bool:
        return len(reference) >= 6 and reference.isalnum()

    def matches_input(self, text: str) -> bool:
        return text.upper().startswith("FK")

    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        self.calls += 1
        idx = min(self.calls - 1, len(self.responses) - 1)
        return self.responses[idx]


def _make_db(tmp_path) -> Database:
    db = Database(f"sqlite:///{tmp_path / 'test.db'}")
    db.init()
    return db


@pytest.mark.asyncio
async def test_cache_and_duplicate_flag(tmp_path):
    db = _make_db(tmp_path)
    fake = FakeConnector(
        [
            VerificationResult(
                status=VerificationStatus.VALID,
                provider="fake",
                reference="FK123456",
                amount=500.0,
                currency="ETB",
                sender_name="Alice",
                sender_account="10001111222233",
                receiver_name="Bob Shop",
                receiver_account="10009999888877",
                transaction_date="2026-12-31",
            )
        ]
    )
    service = VerificationService(
        db=db,
        registry=ConnectorRegistry([fake]),
        settings=Settings(free_daily_limit=10, rate_limit_user_per_min=20),
    )

    first = await service.verify_for_user(user_id=1, provider_id="fake", reference="FK123456")
    assert first.result is not None
    assert first.result.status == VerificationStatus.VALID
    assert first.result.from_cache is False
    assert first.result.is_duplicate is False
    assert first.result.sender_account == "1000****2233"
    assert fake.calls == 1

    # Second seller checks same reference -> hits 24h cache AND flags duplicate!
    second = await service.verify_for_user(user_id=2, provider_id="fake", reference="FK123456")
    assert second.result is not None
    assert second.result.status == VerificationStatus.VALID
    assert second.result.from_cache is True
    assert second.result.is_duplicate is True
    assert second.result.duplicate_first_seen is not None
    assert fake.calls == 1  # served from SQLite cache!
    db.dispose()


@pytest.mark.asyncio
async def test_user_and_provider_rate_limits(tmp_path):
    db = _make_db(tmp_path)
    now = [100.0]
    fake = FakeConnector(
        [
            VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider="fake",
                reference="FK000001",
            )
        ]
    )
    user_limiter = SlidingWindowRateLimiter(max_calls=10, window_seconds=60.0, clock=lambda: now[0])
    provider_limiter = SlidingWindowRateLimiter(max_calls=12, window_seconds=60.0, clock=lambda: now[0])
    service = VerificationService(
        db=db,
        registry=ConnectorRegistry([fake]),
        settings=Settings(free_daily_limit=100),
        user_limiter=user_limiter,
        provider_limiter=provider_limiter,
    )

    # First 10 checks succeed for user 1
    for i in range(10):
        out = await service.verify_for_user(user_id=1, provider_id="fake", reference=f"FK{i:06d}")
        assert out.blocked_reason is None

    # 11th check in same minute is blocked!
    blocked = await service.verify_for_user(user_id=1, provider_id="fake", reference="FK000099")
    assert blocked.blocked_reason == "user_rate_limit"
    assert blocked.retry_after > 0

    # User 2 hits global provider cap after 2 more uncached checks (10 + 2 = 12)
    out1 = await service.verify_for_user(user_id=2, provider_id="fake", reference="FK000201")
    out2 = await service.verify_for_user(user_id=2, provider_id="fake", reference="FK000202")
    out3 = await service.verify_for_user(user_id=2, provider_id="fake", reference="FK000203")
    assert out1.blocked_reason is None
    assert out2.blocked_reason is None
    assert out3.blocked_reason == "provider_rate_limit"

    # After 60 seconds, user 1 is allowed again.
    now[0] += 61.0
    after = await service.verify_for_user(user_id=1, provider_id="fake", reference="FK000300")
    assert after.blocked_reason is None
    db.dispose()


@pytest.mark.asyncio
async def test_free_and_paid_plan_limits_and_ban(tmp_path):
    db = _make_db(tmp_path)
    fake = FakeConnector(
        [
            VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider="fake",
                reference="FK111111",
            )
        ]
    )
    service = VerificationService(
        db=db,
        registry=ConnectorRegistry([fake]),
        settings=Settings(free_daily_limit=5, rate_limit_user_per_min=50),
    )

    for i in range(5):
        out = await service.verify_for_user(user_id=10, provider_id="fake", reference=f"FK10000{i}")
        assert out.blocked_reason is None

    # 6th check on free plan is blocked
    blocked = await service.verify_for_user(user_id=10, provider_id="fake", reference="FK100009")
    assert blocked.blocked_reason == "quota_exceeded"
    assert blocked.used_today == 5
    assert blocked.daily_limit == 5

    # Grant paid plan (30 days) -> unlimited checks!
    db.grant_subscription(10, days=30, granted_by=999)
    paid_out = await service.verify_for_user(user_id=10, provider_id="fake", reference="FK100010")
    assert paid_out.blocked_reason is None
    assert paid_out.is_paid is True

    # Ban user -> blocked immediately
    db.set_banned(10, True)
    banned_out = await service.verify_for_user(user_id=10, provider_id="fake", reference="FK100011")
    assert banned_out.blocked_reason == "banned"
    db.dispose()


@pytest.mark.asyncio
async def test_circuit_breaker_window_3_in_5m_and_autoclose_2m(tmp_path):
    db = _make_db(tmp_path)
    alerts: list[tuple[str, str]] = []
    clock_now = [datetime(2026, 12, 31, 12, 0, 0)]

    async def on_down(provider: str, err: str) -> None:
        alerts.append((provider, err))

    fake = FakeConnector(
        [
            VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider="fake",
                reference="FK999999",
                error_code="timeout",
                message="Timeout",
                counts_as_provider_failure=True,
            )
        ]
    )
    cb = CircuitBreaker(
        db,
        threshold=3,
        window_seconds=300,
        cooldown_seconds=120,
        clock=lambda: clock_now[0],
    )
    service = VerificationService(
        db=db,
        registry=ConnectorRegistry([fake]),
        settings=Settings(free_daily_limit=20, rate_limit_user_per_min=50),
        circuit_breaker=cb,
        on_provider_down=on_down,
    )

    # 2 failures at t=0 -> STILL UP (not DOWN)
    out1 = await service.verify_for_user(user_id=7, provider_id="fake", reference="FK900001")
    out2 = await service.verify_for_user(user_id=7, provider_id="fake", reference="FK900002")
    assert out1.result.status == VerificationStatus.PROVIDER_ERROR
    assert out2.result.status == VerificationStatus.PROVIDER_ERROR
    assert cb.is_open("fake") is False
    assert len(alerts) == 0

    # Advance 6 minutes (> 5m window) -> old failures expire, so 1 new failure does NOT open breaker!
    clock_now[0] += timedelta(minutes=6)
    out3 = await service.verify_for_user(user_id=7, provider_id="fake", reference="FK900003")
    assert out3.result.status == VerificationStatus.PROVIDER_ERROR
    assert cb.is_open("fake") is False
    assert len(alerts) == 0

    # 2 more failures within 5 minutes -> total 3 in 5m -> breaker OPENS and alerts admin!
    clock_now[0] += timedelta(seconds=30)
    await service.verify_for_user(user_id=7, provider_id="fake", reference="FK900004")
    assert cb.is_open("fake") is False
    clock_now[0] += timedelta(seconds=30)
    await service.verify_for_user(user_id=7, provider_id="fake", reference="FK900005")
    assert cb.is_open("fake") is True
    assert len(alerts) == 1
    assert alerts[0][0] == "fake"

    calls_before_short = fake.calls
    # While DOWN (within 2m cooldown), short-circuits to PROVIDER DOWN without hitting provider
    short = await service.verify_for_user(user_id=7, provider_id="fake", reference="FK900009")
    assert short.result.status == VerificationStatus.PROVIDER_DOWN
    assert fake.calls == calls_before_short

    # Outages/errors do NOT consume user's daily quota
    assert db.count_user_checks_today(7) == 0

    # After 2 minutes (121s), breaker auto-closes back to UP!
    clock_now[0] += timedelta(seconds=121)
    assert cb.is_open("fake") is False
    st = db.get_provider_state("fake")
    assert st.is_down is False
    assert st.last_error == "Timeout"
    assert st.last_error_at is not None
    assert st.last_response_time_ms is not None
    db.dispose()


@pytest.mark.asyncio
async def test_hard_timeout_never_hangs(tmp_path):
    import asyncio

    class SlowConnector(FakeConnector):
        provider_id = "slow"

        async def verify(self, reference: str, extra=None):
            await asyncio.sleep(5.0)
            return VerificationResult(status=VerificationStatus.VALID, provider="slow", reference=reference)

    db = _make_db(tmp_path)
    service = VerificationService(
        db=db,
        registry=ConnectorRegistry([SlowConnector([])]),
        settings=Settings(verify_hard_timeout_seconds=1.0, free_daily_limit=10),
    )
    out = await service.verify_for_user(user_id=9, provider_id="slow", reference="FK123456")
    assert out.result is not None
    assert out.result.status == VerificationStatus.PROVIDER_ERROR
    assert out.result.error_code == "timeout"
    assert out.result.counts_as_provider_failure is True
    db.dispose()


@pytest.mark.asyncio
async def test_changed_page_records_fresh_last_error_at(tmp_path):
    db = _make_db(tmp_path)
    fake = FakeConnector(
        [
            VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider="fake",
                reference="FK123456",
                error_code="schema_changed",
                message="Layout mismatch",
                counts_as_provider_failure=False,
            )
        ]
    )
    service = VerificationService(
        db=db,
        registry=ConnectorRegistry([fake]),
        settings=Settings(free_daily_limit=10),
    )
    before = utcnow() - timedelta(seconds=1)
    out = await service.verify_for_user(user_id=11, provider_id="fake", reference="FK123456")
    assert out.result is not None
    assert out.result.status == VerificationStatus.CHANGED_PAGE
    st = db.get_provider_state("fake")
    assert st.last_error == "Layout mismatch"
    assert st.last_error_at is not None
    assert st.last_error_at >= before
    assert st.is_down is False
    assert db.count_user_checks_today(11) == 0
    db.dispose()
