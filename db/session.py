from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Iterator
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .models import Base, Check, ProviderState, ReceiptCache, Subscription, User, utcnow


class Database:
    """Thin SQLAlchemy 2.0 wrapper over SQLite for users, plans, checks, cache, and provider state."""

    def __init__(self, database_url: str = "sqlite:///./receipt_verifier.db", tz_name: str = "Africa/Addis_Ababa"):
        connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
        self.engine: Engine = create_engine(database_url, connect_args=connect_args, future=True)
        self._session_factory = sessionmaker(bind=self.engine, expire_on_commit=False, class_=Session)
        try:
            self.tz = ZoneInfo(tz_name)
        except ZoneInfoNotFoundError:
            self.tz = timezone(timedelta(hours=3))

    def init(self) -> None:
        Base.metadata.create_all(self.engine)
        self._ensure_sqlite_columns()

    def _ensure_sqlite_columns(self) -> None:
        """Lightweight additive migration for existing SQLite databases."""
        if not self.engine.url.drivername.startswith("sqlite"):
            return
        required_columns = {
            "provider_states": {
                "failure_timestamps_json": "TEXT NOT NULL DEFAULT '[]'",
                "last_error_at": "DATETIME",
                "last_response_time_ms": "FLOAT",
                "last_success_at": "DATETIME",
            }
        }
        with self.engine.begin() as conn:
            for table, cols in required_columns.items():
                existing = {
                    row[1]
                    for row in conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
                }
                for col_name, col_ddl in cols.items():
                    if col_name not in existing:
                        conn.exec_driver_sql(
                            f"ALTER TABLE {table} ADD COLUMN {col_name} {col_ddl}"
                        )

    def dispose(self) -> None:
        self.engine.dispose()

    @contextmanager
    def session(self) -> Iterator[Session]:
        sess = self._session_factory()
        try:
            yield sess
            sess.commit()
        except Exception:
            sess.rollback()
            raise
        finally:
            sess.close()

    # --- Users & settings ---

    def get_or_create_user(self, user_id: int, default_language: str = "am") -> User:
        with self.session() as s:
            user = s.get(User, user_id)
            if user is None:
                user = User(user_id=user_id, language=default_language)
                s.add(user)
                s.flush()
            return user

    def get_user(self, user_id: int) -> User | None:
        with self.session() as s:
            return s.get(User, user_id)

    def set_language(self, user_id: int, language: str) -> User:
        if language not in {"am", "en"}:
            raise ValueError(f"Unsupported language: {language}")
        with self.session() as s:
            user = s.get(User, user_id)
            if user is None:
                user = User(user_id=user_id, language=language)
                s.add(user)
            else:
                user.language = language
                user.updated_at = utcnow()
            s.flush()
            return user

    def set_seller_check(
        self,
        user_id: int,
        *,
        expected_amount: float | None | object = ...,
        expected_receiver: str | None | object = ...,
    ) -> User:
        with self.session() as s:
            user = s.get(User, user_id)
            if user is None:
                user = User(user_id=user_id)
                s.add(user)
            if expected_amount is not ...:
                user.expected_amount = expected_amount  # type: ignore[assignment]
            if expected_receiver is not ...:
                user.expected_receiver = expected_receiver  # type: ignore[assignment]
            user.updated_at = utcnow()
            s.flush()
            return user

    def set_banned(self, user_id: int, banned: bool = True) -> User:
        with self.session() as s:
            user = s.get(User, user_id)
            if user is None:
                user = User(user_id=user_id, is_banned=banned)
                s.add(user)
            else:
                user.is_banned = banned
                user.updated_at = utcnow()
            s.flush()
            return user

    # --- Subscriptions / plan limits ---

    def grant_subscription(self, user_id: int, days: int, granted_by: int | None = None) -> Subscription:
        if days <= 0:
            raise ValueError("days must be positive")
        now = utcnow()
        with self.session() as s:
            user = s.get(User, user_id)
            if user is None:
                user = User(user_id=user_id)
                s.add(user)
                s.flush()

            active = s.scalar(
                select(Subscription)
                .where(Subscription.user_id == user_id, Subscription.expires_at > now)
                .order_by(Subscription.expires_at.desc())
                .limit(1)
            )
            base_time = active.expires_at if active is not None else now
            sub = Subscription(
                user_id=user_id,
                plan="paid",
                expires_at=base_time + timedelta(days=days),
                granted_by=granted_by,
            )
            s.add(sub)
            s.flush()
            return sub

    def get_active_subscription(self, user_id: int, now: datetime | None = None) -> Subscription | None:
        ts = now if now is not None else utcnow()
        with self.session() as s:
            return s.scalar(
                select(Subscription)
                .where(Subscription.user_id == user_id, Subscription.expires_at > ts)
                .order_by(Subscription.expires_at.desc())
                .limit(1)
            )

    def _start_of_today_utc(self, now: datetime | None = None) -> datetime:
        utc_now = (now if now is not None else utcnow()).replace(tzinfo=timezone.utc)
        local_now = utc_now.astimezone(self.tz)
        local_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        return local_start.astimezone(timezone.utc).replace(tzinfo=None)

    def count_user_checks_today(self, user_id: int, now: datetime | None = None) -> int:
        start_utc = self._start_of_today_utc(now)
        with self.session() as s:
            count = s.scalar(
                select(func.count(Check.id)).where(
                    Check.user_id == user_id,
                    Check.created_at >= start_utc,
                    # Do not charge quota for provider outages, errors, or broken pages.
                    Check.result.notin_(["PROVIDER DOWN", "PROVIDER ERROR", "CHANGED PAGE"]),
                )
            )
            return int(count or 0)

    # --- Checks & duplicate detection ---

    def find_previous_confirmed_check(self, provider: str, reference: str) -> Check | None:
        norm_ref = reference.strip().upper()
        with self.session() as s:
            return s.scalar(
                select(Check)
                .where(
                    Check.provider == provider,
                    Check.reference == norm_ref,
                    Check.result.in_(["VALID", "MISMATCH"]),
                )
                .order_by(Check.created_at.asc())
                .limit(1)
            )

    def record_check(
        self,
        user_id: int,
        reference: str,
        provider: str,
        result: str,
        created_at: datetime | None = None,
    ) -> Check:
        with self.session() as s:
            user = s.get(User, user_id)
            if user is None:
                user = User(user_id=user_id)
                s.add(user)
                s.flush()
            chk = Check(
                user_id=user_id,
                reference=reference.strip().upper(),
                provider=provider,
                result=result,
                created_at=created_at if created_at is not None else utcnow(),
            )
            s.add(chk)
            s.flush()
            return chk

    def get_user_history(self, user_id: int, limit: int = 10) -> list[Check]:
        with self.session() as s:
            return list(
                s.scalars(
                    select(Check)
                    .where(Check.user_id == user_id)
                    .order_by(Check.created_at.desc())
                    .limit(limit)
                ).all()
            )

    # --- 24h Cache ---

    def get_cached_receipt(
        self, provider: str, reference: str, now: datetime | None = None
    ) -> ReceiptCache | None:
        ts = now if now is not None else utcnow()
        norm_ref = reference.strip().upper()
        with self.session() as s:
            row = s.scalar(
                select(ReceiptCache).where(
                    ReceiptCache.provider == provider,
                    ReceiptCache.reference == norm_ref,
                    ReceiptCache.expires_at > ts,
                )
            )
            # Guard: never serve a poisoned 0.00 ETB VALID cache entry.
            if row is not None and row.status == "VALID" and (row.amount is None or row.amount <= 0):
                return None
            return row

    def upsert_cached_receipt(
        self,
        *,
        provider: str,
        reference: str,
        status: str,
        ttl_hours: int = 24,
        amount: float | None = None,
        currency: str | None = None,
        sender_name: str | None = None,
        sender_account_masked: str | None = None,
        receiver_name: str | None = None,
        receiver_account_masked: str | None = None,
        transaction_date: str | None = None,
        raw_status: str | None = None,
        message: str | None = None,
        now: datetime | None = None,
    ) -> ReceiptCache:
        ts = now if now is not None else utcnow()
        expires = ts + timedelta(hours=ttl_hours)
        norm_ref = reference.strip().upper()
        with self.session() as s:
            row = s.scalar(
                select(ReceiptCache).where(
                    ReceiptCache.provider == provider,
                    ReceiptCache.reference == norm_ref,
                )
            )
            if row is None:
                row = ReceiptCache(provider=provider, reference=norm_ref, status=status, expires_at=expires)
                s.add(row)
            row.status = status
            row.amount = amount
            row.currency = currency
            row.sender_name = sender_name
            row.sender_account_masked = sender_account_masked
            row.receiver_name = receiver_name
            row.receiver_account_masked = receiver_account_masked
            row.transaction_date = transaction_date
            row.raw_status = raw_status
            row.message = message
            row.cached_at = ts
            row.expires_at = expires
            s.flush()
            return row

    # --- Provider health state ---

    def get_provider_state(self, provider: str) -> ProviderState:
        with self.session() as s:
            st = s.get(ProviderState, provider)
            if st is None:
                st = ProviderState(provider=provider, is_down=False, consecutive_failures=0)
                s.add(st)
                s.flush()
            return st

    def save_provider_state(
        self,
        provider: str,
        *,
        is_down: bool,
        consecutive_failures: int,
        failure_timestamps_json: str | None = None,
        last_error: str | None | object = ...,
        last_error_at: datetime | None | object = ...,
        last_response_time_ms: float | None | object = ...,
        last_success_at: datetime | None | object = ...,
        down_since: datetime | None = None,
    ) -> ProviderState:
        with self.session() as s:
            st = s.get(ProviderState, provider)
            if st is None:
                st = ProviderState(provider=provider)
                s.add(st)
            st.is_down = is_down
            st.consecutive_failures = consecutive_failures
            if failure_timestamps_json is not None:
                st.failure_timestamps_json = failure_timestamps_json
            if last_error is not ...:
                err_val = last_error  # type: ignore[assignment]
                st.last_error = err_val[:256] if err_val else None
            if last_error_at is not ...:
                st.last_error_at = last_error_at  # type: ignore[assignment]
            if last_response_time_ms is not ...:
                st.last_response_time_ms = last_response_time_ms  # type: ignore[assignment]
            if last_success_at is not ...:
                st.last_success_at = last_success_at  # type: ignore[assignment]
            st.down_since = down_since
            st.updated_at = utcnow()
            s.flush()
            return st

    def list_provider_states(self) -> list[ProviderState]:
        with self.session() as s:
            return list(s.scalars(select(ProviderState).order_by(ProviderState.provider)).all())

    # --- Stats ---

    def get_stats(self, now: datetime | None = None) -> dict[str, int]:
        ts = now if now is not None else utcnow()
        start_today = self._start_of_today_utc(ts)
        with self.session() as s:
            total_users = int(s.scalar(select(func.count(User.user_id))) or 0)
            banned_users = int(
                s.scalar(select(func.count(User.user_id)).where(User.is_banned.is_(True))) or 0
            )
            active_paid = int(
                s.scalar(
                    select(func.count(func.distinct(Subscription.user_id))).where(
                        Subscription.expires_at > ts
                    )
                )
                or 0
            )
            total_checks = int(s.scalar(select(func.count(Check.id))) or 0)
            checks_today = int(
                s.scalar(select(func.count(Check.id)).where(Check.created_at >= start_today)) or 0
            )
            valid_checks = int(
                s.scalar(select(func.count(Check.id)).where(Check.result == "VALID")) or 0
            )
            mismatch_checks = int(
                s.scalar(select(func.count(Check.id)).where(Check.result == "MISMATCH")) or 0
            )
            not_found_checks = int(
                s.scalar(select(func.count(Check.id)).where(Check.result == "NOT FOUND")) or 0
            )
        return {
            "total_users": total_users,
            "banned_users": banned_users,
            "active_paid": active_paid,
            "total_checks": total_checks,
            "checks_today": checks_today,
            "valid_checks": valid_checks,
            "mismatch_checks": mismatch_checks,
            "not_found_checks": not_found_checks,
        }
