from __future__ import annotations

from pathlib import Path
from urllib.parse import quote_plus

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "amazon-ae-mvp"
    app_env: str = "dev"
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"

    # PostgreSQL — credentials and database name are intentionally required.
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432
    postgres_db: str = ""
    postgres_user: str = ""
    postgres_password: str = ""
    db_echo: bool = False
    db_auto_create: bool = True
    db_pool_size: int = 5
    db_max_overflow: int = 10

    # Redis — password is optional because local Redis may use trust/local auth.
    redis_host: str = "127.0.0.1"
    redis_port: int = 6379
    redis_db: int = 0
    redis_username: str = ""
    redis_password: str = ""
    redis_ssl: bool = False
    redis_enabled: bool = True
    redis_key_prefix: str = "amz:dev"
    redis_socket_timeout: float = 1.0
    idempotency_ttl_seconds: int = 86400
    cache_ttl_seconds: int = 600

    # Persistent jobs
    job_backend: str = "celery"  # celery | inline
    celery_broker_db: int = 1
    celery_visibility_timeout: int = 3600
    celery_task_max_retries: int = 2  # total attempts = 1 + retries
    job_max_attempts: int = 3
    job_lease_seconds: int = 300
    job_sweep_interval_seconds: int = 60
    job_task_soft_time_limit: int = 180
    job_task_time_limit: int = 240

    # Storage / paths
    data_dir: Path = Path("data")
    raw_html_dir: Path = Path("data/raw")
    tmp_dir: Path = Path("data/tmp")
    cookie_dir: Path = Path("data/cookies")
    block_probe_out_dir: Path = Path("data/block_probe")
    load_probe_latency_seconds: int = 300
    load_probe_throughput_seconds: int = 3600
    load_probe_max_rpm: int = 30
    load_probe_max_in_flight: int = 10
    variant_enrichment_max: int = 10
    variant_enrichment_concurrency: int = 3
    hourly_sweep_out_dir: Path = Path("data/hourly_sweep")
    vless_output_dir: Path = Path("config/xray")
    celery_beat_schedule: Path = Path("data/celerybeat-schedule")
    egress_config_path: Path = Path("config/egresses.yaml")
    mock_fixture_path: Path = Path("tests/fixtures/amazon_ae_product.html.gz")
    singbox_config_path: Path = Path("config/singbox/sadra.json")
    singbox_log_path: Path = Path("data/singbox-sadra.log")
    singbox_profile_path: Path | None = None
    singbox_start_port: int = 10001
    singbox_bin: str = "sing-box"
    singbox_local_proxy: str = "socks5h://127.0.0.1:10808"
    local_proxy_host: str = "127.0.0.1"
    save_raw_html: bool = False

    # Fetch behaviour
    fetch_backend: str = "curl"  # curl | mock
    allow_remote_proxy: bool = False
    request_timeout_seconds: float = 45.0
    min_request_gap_seconds: float = 120.0
    gap_jitter: float = 0.3
    daily_budget_per_egress: int = 300
    daily_budget_per_ip: int = 150
    block_retire_after: int = 4
    allow_unverified_exits: bool = False
    warmup_enabled: bool = False
    amazon_marketplaces: str = "ae,com"
    amazon_ae_hosts: str = "amazon.ae,www.amazon.ae,m.amazon.ae"
    amazon_ae_currency: str = "AED"
    amazon_ae_domain: str = "www.amazon.ae"
    amazon_ae_homepage: str = "https://www.amazon.ae/"
    amazon_ae_prefer_geo: str = "AE"
    amazon_ae_accept_language: str = "en-AE,en;q=0.9,ar;q=0.8"
    amazon_com_hosts: str = "amazon.com,www.amazon.com,m.amazon.com"
    amazon_com_currency: str = "USD"
    amazon_com_domain: str = "www.amazon.com"
    amazon_com_homepage: str = "https://www.amazon.com/"
    amazon_com_prefer_geo: str = "US"
    amazon_com_accept_language: str = "en-US,en;q=0.9"
    exit_discovery_url: str = "https://ifconfig.me/ip"
    egress_cooldown_seconds: int = 1800
    max_fetch_attempts: int = 3
    curl_binary: str = "curl"

    wait_ms_default: int = 25000
    wait_ms_max: int = 55000
    api_key: str | None = None
    api_require_key: bool = True
    api_cors_origins: str = "*"
    legacy_api_keys_enabled: bool = True
    public_api_url: str = "http://127.0.0.1:8000"
    admin_ui_url: str = "http://127.0.0.1:3000"

    jwt_secret: str = ""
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
    block_probe_urls: str = (
        "https://www.amazon.ae/dp/B0CNT61VMZ,"
        "https://www.amazon.ae/dp/B0CNT2JSDH,"
        "https://www.amazon.ae/dp/B0CW96HFFY,"
        "https://www.amazon.ae/dp/B0D3F76LMK,"
        "https://www.amazon.ae/dp/B0CNVMG91X,"
        "https://www.amazon.ae/dp/B0CW8QXZ19,"
        "https://www.amazon.ae/dp/B0D3F69XSP,"
        "https://www.amazon.ae/dp/B0D3F7CDZX"
    )
    # Per-marketplace probe pools. AE falls back to BLOCK_PROBE_URLS when empty.
    block_probe_urls_ae: str = ""
    block_probe_urls_com: str = (
        "https://www.amazon.com/dp/B0FQFB8FMG,"
        "https://www.amazon.com/dp/B0BZYCJK89,"
        "https://www.amazon.com/dp/B08H75RTZ8,"
        "https://www.amazon.com/dp/B0CD1JTBSC,"
        "https://www.amazon.com/dp/B00FLYWNYQ,"
        "https://www.amazon.com/dp/B0882ZJ48W,"
        "https://www.amazon.com/dp/B00FZPRUTY,"
        "https://www.amazon.com/dp/B0F3GWXLTS,"
        "https://www.amazon.com/dp/B079VP6DH5,"
        "https://www.amazon.com/dp/B0798DVT68"
    )
    hourly_sweep_urls: str = (
        "https://www.amazon.ae/dp/B0CNT61VMZ,"
        "https://www.amazon.ae/dp/B0CNT2JSDH,"
        "https://www.amazon.ae/dp/B0CW96HFFY,"
        "https://www.amazon.ae/dp/B0D3F76LMK,"
        "https://www.amazon.ae/dp/B0CNVMG91X,"
        "https://www.amazon.ae/dp/B0CW8QXZ19,"
        "https://www.amazon.ae/dp/B0D3F69XSP,"
        "https://www.amazon.ae/dp/B0D3F7CDZX"
    )

    user_agent: str = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
    )
    job_retention_seconds: int = 3600

    @property
    def sqlalchemy_url(self) -> str:
        if not self.postgres_db:
            raise ValueError("POSTGRES_DB must be set")
        if not self.postgres_user:
            raise ValueError("POSTGRES_USER must be set")
        if not self.postgres_password:
            raise ValueError("POSTGRES_PASSWORD must be set")
        password = quote_plus(self.postgres_password)
        user = quote_plus(self.postgres_user)
        database = quote_plus(self.postgres_db)
        return (
            f"postgresql+psycopg://{user}:{password}"
            f"@{self.postgres_host}:{self.postgres_port}/{database}"
        )

    def _redis_base(self) -> str:
        scheme = "rediss" if self.redis_ssl else "redis"
        auth = ""
        if self.redis_username and self.redis_password:
            auth = f"{quote_plus(self.redis_username)}:{quote_plus(self.redis_password)}@"
        elif self.redis_password:
            auth = f":{quote_plus(self.redis_password)}@"
        return f"{scheme}://{auth}{self.redis_host}:{self.redis_port}"

    @property
    def redis_url(self) -> str:
        return f"{self._redis_base()}/{self.redis_db}"

    @property
    def celery_broker_url(self) -> str:
        return f"{self._redis_base()}/{self.celery_broker_db}"
