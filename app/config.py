from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "amazon-ae-mvp"
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"

    database_url: str = (
        "postgresql+psycopg://amazon_ae:amazon_ae@127.0.0.1:55432/amazon_ae"
    )
    db_echo: bool = False
    db_auto_create: bool = True
    db_pool_size: int = 5
    db_max_overflow: int = 10
    redis_url: str = "redis://127.0.0.1:6379/0"
    redis_enabled: bool = True
    redis_key_prefix: str = "amz:dev"
    redis_socket_timeout: float = 1.0
    idempotency_ttl_seconds: int = 86400
    cache_ttl_seconds: int = 600

    job_backend: str = "celery"  # celery | inline
    celery_broker_url: str = "redis://127.0.0.1:6379/1"
    celery_visibility_timeout: int = 3600
    celery_task_max_retries: int = 2  # total attempts = 1 + retries
    job_max_attempts: int = 3
    job_lease_seconds: int = 300
    job_sweep_interval_seconds: int = 60
    job_task_soft_time_limit: int = 180
    job_task_time_limit: int = 240
    save_raw_html: bool = False
    raw_html_dir: Path = Path("data/raw")

    fetch_backend: str = "curl"  # curl | mock
    egress_config_path: Path = Path("config/egresses.yaml")
    allow_remote_proxy: bool = False
    request_timeout_seconds: float = 45.0
    min_request_gap_seconds: float = 120.0
    gap_jitter: float = 0.3
    daily_budget_per_egress: int = 300
    daily_budget_per_ip: int = 150
    block_retire_after: int = 4
    allow_unverified_exits: bool = False
    warmup_enabled: bool = False
    referer: str = "https://www.amazon.ae/"
    exit_discovery_url: str = "https://ifconfig.me/ip"
    egress_cooldown_seconds: int = 1800
    max_fetch_attempts: int = 3
    prefer_geo: str = "AE"
    curl_binary: str = "curl"

    wait_ms_default: int = 25000
    wait_ms_max: int = 55000
    api_key: str | None = None
    api_require_key: bool = True
    api_cors_origins: str = "*"
    legacy_api_keys_enabled: bool = True

    jwt_secret: str = "dev-only-change-me"
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "amazon-ae-api"
    jwt_audience: str = "amazon-ae-clients"
    access_token_minutes: int = 15
    refresh_token_days: int = 7
    auth_cookie_name: str = "amazon_ae_refresh"
    auth_cookie_secure: bool = False
    auth_cookie_samesite: str = "lax"
    bootstrap_admin_email: str | None = None
    bootstrap_admin_password: str | None = None

    admin_token: str | None = None
    admin_test_url: str = "https://www.amazon.ae/dp/B0CNT61VMZ"

    user_agent: str = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
    )
    accept_language: str = "en-AE,en;q=0.9,ar;q=0.8"

    job_retention_seconds: int = 3600
