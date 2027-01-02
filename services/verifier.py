from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import Awaitable, Callable

from connectors.base import ReceiptConnector, VerificationResult, VerificationStatus
from connectors.registry import ConnectorRegistry
from db.models import User, utcnow
from db.session import Database
from services.cheki_fallback import ChekiFallbackClient
from services.circuit_breaker import CircuitBreaker
from services.config import Settings
from services.masking import mask_account, redact_accounts_in_text
from services.rate_limit import SlidingWindowRateLimiter

logger = logging.getLogger(__name__)

AdminAlertCallback = Callable[[str, str], Awaitable[None]]


@dataclass
class VerifyOutcome:
    """Envelope returned by VerificationService describing either a result or a gate block."""

    result: VerificationResult | None = None
    blocked_reason: str | None = None  # "banned" | "user_rate_limit" | "provider_rate_limit" | "quota_exceeded" | "invalid_format" | "unknown_provider"
    retry_after: float = 0.0
    used_today: int = 0
    daily_limit: int = 0
    is_paid: bool = False


def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().lower()


def _receiver_matches(expected: str, receiver_name: str | None, receiver_account_masked: str | None) -> bool:
    exp_clean = _normalize_text(expected)
    if not exp_clean:
        return True

    # 1. Name comparison (case-insensitive substring in either direction if meaningful length)
    if receiver_name:
        actual_name = _normalize_text(receiver_name)
        if exp_clean == actual_name or exp_clean in actual_name:
            return True

    # 2. Account / phone comparison (handles masked accounts like 1000****1234)
    exp_digits = re.sub(r"[^\d]", "", expected)
    if receiver_account_masked and len(exp_digits) >= 4:
        acct_digits = re.sub(r"[^\d]", "", receiver_account_masked)
        if acct_digits and (
            exp_digits.endswith(acct_digits[-4:])
            or (len(exp_digits) <= len(acct_digits) and acct_digits.endswith(exp_digits))
        ):
            # If provider gave full unmasked prefix+suffix, also verify prefix when expected is full length
            if "*" in receiver_account_masked:
                prefix, suffix = receiver_account_masked.split("*", 1)[0], receiver_account_masked.rsplit("*", 1)[-1]
                prefix_digits = re.sub(r"[^\d]", "", prefix)
                suffix_digits = re.sub(r"[^\d]", "", suffix)
                if len(exp_digits) >= len(prefix_digits) + len(suffix_digits) and prefix_digits:
                    if exp_digits.startswith(prefix_digits) and exp_digits.endswith(suffix_digits):
                        return True
                elif suffix_digits and exp_digits.endswith(suffix_digits):
                    return True
            else:
                if exp_digits == acct_digits or acct_digits.endswith(exp_digits):
                    return True

    return False


def apply_seller_check(result: VerificationResult, user: User) -> VerificationResult:
    """Compare a VALID receipt against the seller's expected amount and receiver."""
    if result.status != VerificationStatus.VALID:
        return result

    mismatches: list[tuple[str, str, str]] = []
    currency = result.currency or "ETB"

    if user.expected_amount is not None:
        if result.amount is None or abs(result.amount - user.expected_amount) > 0.01:
            expected_str = f"{user.expected_amount:,.2f} {currency}"
            actual_str = f"{result.amount:,.2f} {currency}" if result.amount is not None else "—"
            mismatches.append(("amount", expected_str, actual_str))

    if user.expected_receiver:
        if not _receiver_matches(user.expected_receiver, result.receiver_name, result.receiver_account):
            expected_rec = user.expected_receiver.strip()
            # Mask if the seller entered an account/phone number
            if re.fullmatch(r"[\d\s+-]{8,}", expected_rec):
                expected_rec = mask_account(expected_rec)
            actual_parts = [p for p in (result.receiver_name, result.receiver_account) if p]
            actual_rec = " / ".join(actual_parts) if actual_parts else "—"
            mismatches.append(("receiver", expected_rec, actual_rec))

    if mismatches:
        result.status = VerificationStatus.MISMATCH
        result.mismatches = mismatches
    return result


class VerificationService:
    """Orchestrates rate limits, plan limits, caching, circuit breaker, duplicates, and seller check."""

    def __init__(
        self,
        *,
        db: Database,
        registry: ConnectorRegistry,
        settings: Settings,
        user_limiter: SlidingWindowRateLimiter | None = None,
        provider_limiter: SlidingWindowRateLimiter | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        on_provider_down: AdminAlertCallback | None = None,
        cheki_fallback: ChekiFallbackClient | None = None,
    ):
        self.db = db
        self.registry = registry
        self.settings = settings
        self.cheki_fallback = cheki_fallback or (
            ChekiFallbackClient(base_url=settings.cheki_base_url)
            if settings.cheki_fallback_enabled
            else None
        )
        self.user_limiter = user_limiter or SlidingWindowRateLimiter(
            max_calls=settings.rate_limit_user_per_min, window_seconds=60.0
        )
        self.provider_limiter = provider_limiter or SlidingWindowRateLimiter(
            max_calls=settings.rate_limit_provider_per_min, window_seconds=60.0
        )
        self.circuit_breaker = circuit_breaker or CircuitBreaker(
            db,
            threshold=settings.circuit_breaker_threshold,
            window_seconds=settings.circuit_breaker_window_seconds,
            cooldown_seconds=settings.circuit_breaker_cooldown_seconds,
        )
        self.on_provider_down = on_provider_down

    def _result_from_cache(self, cached) -> VerificationResult:
        return VerificationResult(
            status=cached.status,
            provider=cached.provider,
            reference=cached.reference,
            amount=cached.amount,
            currency=cached.currency or "ETB",
            sender_name=cached.sender_name,
            sender_account=cached.sender_account_masked,
            receiver_name=cached.receiver_name,
            receiver_account=cached.receiver_account_masked,
            transaction_date=cached.transaction_date,
            raw_status=cached.raw_status,
            message=cached.message,
            from_cache=True,
        ).with_masked_accounts()

    async def verify_for_user(
        self,
        *,
        user_id: int,
        provider_id: str,
        reference: str,
        extra: dict[str, str] | None = None,
    ) -> VerifyOutcome:
        user = self.db.get_or_create_user(user_id, default_language=self.settings.default_language)
        if user.is_banned:
            return VerifyOutcome(blocked_reason="banned")

        connector: ReceiptConnector | None = self.registry.get(provider_id)
        if connector is None:
            return VerifyOutcome(blocked_reason="unknown_provider")

        # Validate reference format BEFORE any rate-limit consumption or HTTP call.
        norm_ref = reference.strip()
        if not connector.validate_reference(norm_ref):
            return VerifyOutcome(blocked_reason="invalid_format")

        # Per-user rate limit (10 checks / minute by default)
        allowed, retry_after = self.user_limiter.allow(str(user_id))
        if not allowed:
            return VerifyOutcome(blocked_reason="user_rate_limit", retry_after=retry_after)

        # Checks are completely free & unlimited when free_daily_limit <= 0.
        active_sub = self.db.get_active_subscription(user_id)
        is_paid = active_sub is not None
        used_today = self.db.count_user_checks_today(user_id)
        if self.settings.free_daily_limit > 0 and not is_paid and used_today >= self.settings.free_daily_limit:
            return VerifyOutcome(
                blocked_reason="quota_exceeded",
                used_today=used_today,
                daily_limit=self.settings.free_daily_limit,
                is_paid=False,
            )

        # Check 24h SQLite cache first
        cache_key_ref = norm_ref.upper()
        cached = self.db.get_cached_receipt(provider_id, cache_key_ref)
        if cached is not None:
            result = self._result_from_cache(cached)
            logger.info("Cache hit for provider=%s ref=%s user=%s", provider_id, cache_key_ref, user_id)
        else:
            # Circuit breaker check
            if self.circuit_breaker.is_open(provider_id):
                result = VerificationResult(
                    status=VerificationStatus.PROVIDER_DOWN,
                    provider=provider_id,
                    reference=cache_key_ref,
                    message="Provider is temporarily marked DOWN after repeated failures.",
                )
                self.db.record_check(user_id, cache_key_ref, provider_id, result.status)
                return VerifyOutcome(
                    result=result,
                    used_today=used_today,
                    daily_limit=self.settings.free_daily_limit,
                    is_paid=is_paid,
                )

            # Global per-provider rate limit
            p_allowed, p_retry = self.provider_limiter.allow(provider_id)
            if not p_allowed:
                return VerifyOutcome(blocked_reason="provider_rate_limit", retry_after=p_retry)

            # Execute HTTP verification via connector with a HARD total timeout (default 20s).
            t0 = time.perf_counter()
            hard_timeout = max(1.0, float(self.settings.verify_hard_timeout_seconds))
            try:
                result = await asyncio.wait_for(
                    connector.verify(norm_ref, extra=extra),
                    timeout=hard_timeout,
                )
            except asyncio.TimeoutError:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                logger.warning(
                    "Hard timeout (%.1fs) exceeded for provider=%s ref=%s",
                    hard_timeout,
                    provider_id,
                    cache_key_ref,
                )
                result = VerificationResult(
                    status=VerificationStatus.PROVIDER_ERROR,
                    provider=provider_id,
                    reference=cache_key_ref,
                    error_code="timeout",
                    response_time_ms=elapsed_ms,
                    suggest_receipt_link=(provider_id == "cbe" and cache_key_ref.startswith("FT")),
                    message=f"Verification timed out after {hard_timeout:.0f}s.",
                    counts_as_provider_failure=True,
                )
            if result.response_time_ms is None:
                result.response_time_ms = (time.perf_counter() - t0) * 1000.0
            result.with_masked_accounts()

            # Optional opt-in cheki.et fallback (ONLY when direct check hits CHANGED PAGE / PROVIDER ERROR).
            if (
                self.cheki_fallback is not None
                and self.cheki_fallback.supports(provider_id)
                and result.status in {VerificationStatus.CHANGED_PAGE, VerificationStatus.PROVIDER_ERROR}
            ):
                fb_res = await self.cheki_fallback.verify(provider_id, norm_ref)
                if fb_res is not None and fb_res.status == VerificationStatus.VALID:
                    result = fb_res.with_masked_accounts()

            if result.counts_as_provider_failure:
                safe_err = redact_accounts_in_text(result.message or result.status)
                _, transitioned = self.circuit_breaker.record_failure(
                    provider_id,
                    safe_err,
                    response_time_ms=result.response_time_ms,
                )
                logger.warning(
                    "Provider failure provider=%s ref=%s err=%s elapsed=%.0fms transitioned_down=%s",
                    provider_id,
                    cache_key_ref,
                    safe_err,
                    result.response_time_ms or 0.0,
                    transitioned,
                )
                if transitioned and self.on_provider_down is not None:
                    try:
                        await self.on_provider_down(provider_id, safe_err)
                    except Exception:
                        logger.exception("Failed to send admin DOWN alert for %s", provider_id)
            elif result.status in {VerificationStatus.VALID, VerificationStatus.NOT_FOUND}:
                self.circuit_breaker.record_success(
                    provider_id,
                    response_time_ms=result.response_time_ms,
                )
                # Cache only VALID receipts for 24h; never lock a real receipt as NOT FOUND.
                if result.status == VerificationStatus.VALID:
                    self.db.upsert_cached_receipt(
                        provider=provider_id,
                        reference=cache_key_ref,
                        status=result.status,
                        ttl_hours=self.settings.cache_ttl_hours,
                        amount=result.amount,
                        currency=result.currency,
                        sender_name=result.sender_name,
                        sender_account_masked=result.sender_account,
                        receiver_name=result.receiver_name,
                        receiver_account_masked=result.receiver_account,
                        transaction_date=result.transaction_date,
                        raw_status=result.raw_status,
                        message=result.message,
                    )
            elif result.status == VerificationStatus.CHANGED_PAGE:
                # Record timing and last error for /debug without marking provider DOWN.
                safe_err = redact_accounts_in_text(result.message or result.status)
                st = self.db.get_provider_state(provider_id)
                self.db.save_provider_state(
                    provider_id,
                    is_down=st.is_down,
                    consecutive_failures=st.consecutive_failures,
                    last_error=safe_err,
                    last_error_at=utcnow(),
                    last_response_time_ms=result.response_time_ms,
                    down_since=st.down_since,
                )

        # Duplicate check (before recording this new check!)
        if result.status == VerificationStatus.VALID:
            prev = self.db.find_previous_confirmed_check(provider_id, cache_key_ref)
            if prev is not None:
                result.is_duplicate = True
                result.duplicate_first_seen = prev.created_at.strftime("%Y-%m-%d %H:%M UTC")

            # Apply seller's expected amount & receiver check
            result = apply_seller_check(result, user)

        # Store minimal check log: user_id, reference, provider, result, time
        self.db.record_check(user_id, cache_key_ref, provider_id, result.status)
        no_quota_statuses = {
            VerificationStatus.PROVIDER_DOWN,
            VerificationStatus.PROVIDER_ERROR,
            VerificationStatus.CHANGED_PAGE,
        }
        no_quota_errors = {"token_required", "invalid_format"}
        new_used = (
            used_today
            if (result.status in no_quota_statuses or result.error_code in no_quota_errors)
            else used_today + 1
        )
        return VerifyOutcome(
            result=result,
            used_today=new_used,
            daily_limit=self.settings.free_daily_limit,
            is_paid=is_paid,
        )
