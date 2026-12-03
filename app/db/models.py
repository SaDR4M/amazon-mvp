from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('owner', 'admin', 'user')", name="role_values"),
        Index("ix_users_role_active", "role", "active"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    email: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="user", server_default="user")
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    daily_quota: Mapped[int] = mapped_column(Integer, nullable=False, default=1000, server_default="1000")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    tokens: Mapped[list[AuthToken]] = relationship(back_populates="user", cascade="all, delete-orphan")


class AuthToken(Base):
    __tablename__ = "auth_tokens"
    __table_args__ = (
        CheckConstraint("token_type IN ('access', 'refresh')", name="token_type_values"),
        Index("ix_auth_tokens_user_type", "user_id", "token_type"),
        Index("ix_auth_tokens_family", "family_id"),
        Index("ix_auth_tokens_expires", "expires_at"),
    )

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    token_type: Mapped[str] = mapped_column(String(16), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    replaced_by: Mapped[str | None] = mapped_column(String(64))
    family_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_agent: Mapped[str | None] = mapped_column(String(300))
    ip: Mapped[str | None] = mapped_column(String(64))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(back_populates="tokens")


class RevokedAccessToken(Base):
    __tablename__ = "revoked_access_tokens"
    __table_args__ = (Index("ix_revoked_access_expires", "expires_at"),)

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(64))


class ApiClient(Base):
    __tablename__ = "api_clients"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    email: Mapped[str | None] = mapped_column(String(200))
    notes: Mapped[str | None] = mapped_column(String(500))
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    daily_quota: Mapped[int] = mapped_column(Integer, nullable=False, default=1000, server_default="1000")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    keys: Mapped[list[ApiKey]] = relationship(back_populates="client", cascade="all, delete-orphan")


class ApiKey(Base):
    __tablename__ = "api_keys"
    __table_args__ = (Index("ix_api_keys_client_id", "client_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("api_clients.id", ondelete="CASCADE"), nullable=False
    )
    key_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    client: Mapped[ApiClient] = relationship(back_populates="keys")


class ApiEvent(Base):
    __tablename__ = "api_events"
    __table_args__ = (
        Index("ix_api_events_user_ts", "user_id", "ts"),
        Index("ix_api_events_client_ts", "client_id", "ts"),
        Index("ix_api_events_ts", "ts"),
        Index("ix_api_events_user_status_ts", "user_id", "status", "ts"),
        Index("ix_api_events_client_status_ts", "client_id", "status", "ts"),
        Index("ix_api_events_asin", "asin"),
        Index("ix_api_events_marketplace", "marketplace"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    marketplace: Mapped[str | None] = mapped_column(String(16))
    client_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("api_clients.id", ondelete="SET NULL")
    )
    user_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL")
    )
    key_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("api_keys.id", ondelete="SET NULL")
    )
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    method: Mapped[str] = mapped_column(String(10), nullable=False)
    path: Mapped[str] = mapped_column(String(512), nullable=False)
    status: Mapped[int] = mapped_column(Integer, nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    asin: Mapped[str | None] = mapped_column(String(16))
    cache_hit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")


class ApiUsageDaily(Base):
    __tablename__ = "api_usage_daily"
    __table_args__ = (
        CheckConstraint("subject_type IN ('user', 'client')", name="subject_type_values"),
        Index("ix_api_usage_daily_day", "day"),
    )

    subject_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    subject_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    requests: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    successes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    errors: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    cache_hits: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    quota_used: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    quota_reserved: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    last_request_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class QuotaReservation(Base):
    __tablename__ = "quota_reservations"
    __table_args__ = (
        CheckConstraint(
            "status IN ('reserved', 'consumed', 'released')", name="status_values"
        ),
        Index(
            "ix_quota_reservations_subject",
            "subject_type",
            "subject_id",
            "day",
            "status",
        ),
        Index("ix_quota_reservations_expires", "expires_at"),
        Index("ix_quota_reservations_job", "job_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    subject_type: Mapped[str] = mapped_column(String(16), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(64), nullable=False)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    job_id: Mapped[str] = mapped_column(String(64), nullable=False)
    units: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="reserved", server_default="reserved"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JobRecord(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'retrying', 'succeeded', 'failed', 'dead', 'cancelled')",
            name="status_values",
        ),
        Index("ix_jobs_status_created", "status", "created_at"),
        Index("ix_jobs_owner_user_created", "owner_user_id", "created_at"),
        Index("ix_jobs_owner_client_created", "owner_client_id", "created_at"),
        Index("ix_jobs_locked_until", "locked_until"),
        Index("ix_jobs_marketplace_asin_status", "marketplace", "asin", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    marketplace: Mapped[str] = mapped_column(String(32), nullable=False)
    asin: Mapped[str] = mapped_column(String(16), nullable=False)
    refresh: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    enrich_variants: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="queued", server_default="queued"
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3, server_default="3")
    owner_user_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="SET NULL")
    )
    owner_client_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("api_clients.id", ondelete="SET NULL")
    )
    quota_reserved: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    celery_task_id: Mapped[str | None] = mapped_column(String(64))
    enqueued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    locked_by: Mapped[str | None] = mapped_column(String(128))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    attempts_history: Mapped[list[JobAttempt]] = relationship(
        back_populates="job", cascade="all, delete-orphan", lazy="selectin"
    )


class JobAttempt(Base):
    __tablename__ = "job_attempts"
    __table_args__ = (
        UniqueConstraint("job_id", "attempt", name="job_attempt"),
        Index("ix_job_attempts_job", "job_id", "attempt"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    job_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False
    )
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    worker_id: Mapped[str | None] = mapped_column(String(128))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)

    job: Mapped[JobRecord] = relationship(back_populates="attempts_history")


class ExitStateRow(Base):
    __tablename__ = "exit_state"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retired: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    consecutive_blocks: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    last_kind: Mapped[str | None] = mapped_column(String(64))
    last_error: Mapped[str | None] = mapped_column(Text)
    next_allowed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class EgressUsage(Base):
    __tablename__ = "egress_usage"
    __table_args__ = (Index("ix_egress_usage_egress_day", "egress", "day"),)

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    egress: Mapped[str] = mapped_column(String(64), primary_key=True)
    requests: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    successes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    blocks: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    errors: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    last_latency_ms: Mapped[int | None] = mapped_column(Integer)


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        Index("ix_products_fetched_at", "fetched_at"),
        Index("ix_products_parent_asin", "parent_asin"),
        Index("ix_products_marketplace_fetched", "marketplace", "fetched_at"),
    )

    marketplace: Mapped[str] = mapped_column(String(32), primary_key=True)
    asin: Mapped[str] = mapped_column(String(16), primary_key=True)
    parent_asin: Mapped[str | None] = mapped_column(String(16))
    title: Mapped[str | None] = mapped_column(String(512))
    canonical_url: Mapped[str | None] = mapped_column(String(2048))
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    fetch_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class BlockProbeRun(Base):
    __tablename__ = "block_probe_runs"
    __table_args__ = (Index("ix_block_probe_runs_started", "started_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    egress: Mapped[str | None] = mapped_column(String(64))
    proxy_display: Mapped[str | None] = mapped_column(String(256))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    interval_s: Mapped[float | None] = mapped_column(Float)
    max_requests: Mapped[int | None] = mapped_column(Integer)
    urls_json: Mapped[list[str] | None] = mapped_column(JSONB)
    phase: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str | None] = mapped_column(String(32))
    attempts_before_block: Mapped[int | None] = mapped_column(Integer)
    successes_before_block: Mapped[int | None] = mapped_column(Integer)
    first_block_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    block_duration_s: Mapped[float | None] = mapped_column(Float)
    block_reason: Mapped[str | None] = mapped_column(Text)
    last_error: Mapped[str | None] = mapped_column(Text)
    exit_ip_start: Mapped[str | None] = mapped_column(String(64))
    exit_ip_end: Mapped[str | None] = mapped_column(String(64))
    marketplace: Mapped[str | None] = mapped_column(String(16))

    attempts: Mapped[list[BlockProbeAttempt]] = relationship(
        back_populates="run", cascade="all, delete-orphan", lazy="selectin"
    )


class BlockProbeAttempt(Base):
    __tablename__ = "block_probe_attempts"
    __table_args__ = (
        UniqueConstraint("run_id", "seq", name="run_seq"),
        Index("ix_block_probe_attempts_run", "run_id", "seq"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("block_probe_runs.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    phase: Mapped[str] = mapped_column(String(32), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    asin: Mapped[str | None] = mapped_column(String(16))
    url: Mapped[str | None] = mapped_column(String(2048))
    http_status: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    transfer_bytes: Mapped[int | None] = mapped_column(BigInteger)
    body_bytes: Mapped[int | None] = mapped_column(BigInteger)
    classification: Mapped[str | None] = mapped_column(String(32))
    reason: Mapped[str | None] = mapped_column(Text)

    run: Mapped[BlockProbeRun] = relationship(back_populates="attempts")


class LoadProbeRun(Base):
    """A timed load test run (latency sample or sustained throughput)."""

    __tablename__ = "load_probe_runs"
    __table_args__ = (
        Index("ix_load_probe_runs_started", "started_at"),
        Index("ix_load_probe_runs_status_runner", "status", "runner"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_s: Mapped[int | None] = mapped_column(Integer)
    requests_per_minute: Mapped[int | None] = mapped_column(Integer)
    in_flight: Mapped[int | None] = mapped_column(Integer)
    total_requests: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    successes: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    blocks: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    errors: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    not_found: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    avg_latency_ms: Mapped[int | None] = mapped_column(Integer)
    p50_latency_ms: Mapped[int | None] = mapped_column(Integer)
    p95_latency_ms: Mapped[int | None] = mapped_column(Integer)
    min_latency_ms: Mapped[int | None] = mapped_column(Integer)
    max_latency_ms: Mapped[int | None] = mapped_column(Integer)
    projected_daily: Mapped[int | None] = mapped_column(Integer)
    pool_daily_cap: Mapped[int | None] = mapped_column(Integer)
    last_error: Mapped[str | None] = mapped_column(Text)
    # api = runs inside the API process; durable = claimed by the soak runner.
    runner: Mapped[str | None] = mapped_column(String(16))
    stop_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    requested_by: Mapped[str | None] = mapped_column(String(64))
    marketplace: Mapped[str | None] = mapped_column(String(16))
    urls: Mapped[list[str] | None] = mapped_column(JSONB)
    by_marketplace: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    # Attempts are fetched explicitly with a LIMIT; never eager-load the whole run.
    attempts: Mapped[list[LoadProbeAttempt]] = relationship(
        back_populates="run", cascade="all, delete-orphan", lazy="select"
    )


class LoadProbeAttempt(Base):
    __tablename__ = "load_probe_attempts"
    __table_args__ = (
        UniqueConstraint("run_id", "seq", name="load_probe_run_seq"),
        Index("ix_load_probe_attempts_run", "run_id", "seq"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("load_probe_runs.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    asin: Mapped[str | None] = mapped_column(String(16))
    url: Mapped[str | None] = mapped_column(String(2048))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    classification: Mapped[str | None] = mapped_column(String(32))
    reason: Mapped[str | None] = mapped_column(Text)
    marketplace: Mapped[str | None] = mapped_column(String(16))

    run: Mapped[LoadProbeRun] = relationship(back_populates="attempts")
