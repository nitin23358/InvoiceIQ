"""Application settings, loaded from environment variables / .env.

Secrets (JWT secret, IMAP/SMTP passwords, ANTHROPIC_API_KEY) are only ever read
from the environment and are never returned by any API endpoint.
"""
from __future__ import annotations

import secrets
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(REPO_DIR / ".env"), str(BACKEND_DIR / ".env")),
        extra="ignore",
    )

    app_env: str = "development"  # development | demo | production
    database_url: str = f"sqlite:///{(BACKEND_DIR / 'data' / 'invoiceiq.db').as_posix()}"
    storage_dir: str = str(BACKEND_DIR / "data" / "storage")
    frontend_dist: str = str(REPO_DIR / "frontend" / "dist")

    # --- security ---
    jwt_secret: str = "dev-only-insecure-secret-change-me"
    jwt_ttl_minutes: int = 480
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    login_rate_per_minute: int = 10
    upload_rate_per_minute: int = 60

    # --- documents ---
    max_upload_mb: int = 15
    max_pages: int = 30
    ocr_dpi: int = 200
    max_image_megapixels: int = 120
    # Small servers (e.g. 512 MB RAM): 0 keeps the OCR engine's own defaults; the Docker image sets both.
    ocr_threads: int = 0
    ocr_det_max_side: int = 0  # text *detection* runs on a page shrunk to this many pixels; reading uses full resolution
    ocr_strips: int = 1  # with ocr_det_max_side: read a page in this many horizontal strips to lower the memory peak
    ocr_preload: bool = False  # load the OCR models at start-up instead of during the first scan

    # --- worker ---
    worker_in_process: bool = True
    worker_threads: int = 2
    job_max_attempts: int = 3
    job_stale_after_s: int = 300
    job_backoff_s: float = 2.0  # retry delay = job_backoff_s * 2^(attempt-1)

    # --- extraction / AI ---
    extraction_mode: str = "auto"  # auto | heuristic | llm
    llm_model: str = "claude-opus-5-5"
    llm_effort: str = "medium"
    llm_timeout_s: float = 90.0
    llm_max_input_chars: int = 60_000

    # --- buyer (our company) identity: excluded when detecting the vendor ---
    company_name: str = "Kestrel Industries Pvt. Ltd."
    company_tax_id: str = "29AAACK1234F1Z5"
    default_currency: str = "INR"

    # --- email ingestion (IMAP) ---
    imap_host: str | None = None
    imap_port: int = 993
    imap_user: str | None = None
    imap_password: str | None = None
    imap_folder: str = "INBOX"
    imap_poll_seconds: int = 60
    imap_enabled: bool = False

    # --- outbound vendor communication (SMTP) ---
    email_mode: str = "sandbox"  # sandbox (record only) | live (send via SMTP)
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_from: str = "ap-automation@kestrel.example"
    email_allowlist: str = ""  # comma separated recipients/domains allowed in live mode

    # --- demo ---
    demo_tools_enabled: bool = True
    admin_email: str | None = None  # production bootstrap admin (no demo users in production)
    # production: password of that admin. Elsewhere: replaces the published demo admin password and hides that account
    # from the sign-in page, so visitors of a public demo cannot reset data or change rules.
    admin_password: str | None = None

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def allowlist(self) -> list[str]:
        return [a.strip().lower() for a in self.email_allowlist.split(",") if a.strip()]

    @property
    def imap_configured(self) -> bool:
        return bool(self.imap_host and self.imap_user and self.imap_password)

    @property
    def smtp_configured(self) -> bool:
        return bool(self.smtp_host and self.smtp_user and self.smtp_password)


def resolve_jwt_secret(s: Settings) -> str:
    """The defaults in this file and .env.example are public: anybody could forge an admin token with them.
    Outside production (which refuses to start) they are replaced by a random secret kept next to the data."""
    if not s.jwt_secret.startswith(("dev-only", "change-me")) and len(s.jwt_secret) >= 16:
        return s.jwt_secret
    path = Path(s.storage_dir).resolve().parent / ".jwt_secret"
    try:
        with path.open("x") as f:
            f.write(secrets.token_urlsafe(48))
        path.chmod(0o600)
    except FileExistsError:
        pass
    return path.read_text().strip()


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    if s.app_env == "production" and (s.jwt_secret.startswith("dev-only") or s.jwt_secret.startswith("change-me") or len(s.jwt_secret) < 32):
        raise RuntimeError("Refusing to start in production with a default/short JWT_SECRET")
    Path(s.storage_dir).mkdir(parents=True, exist_ok=True)
    s.jwt_secret = resolve_jwt_secret(s)
    if s.is_sqlite:
        db_path = s.database_url.replace("sqlite:///", "", 1)
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    return s
