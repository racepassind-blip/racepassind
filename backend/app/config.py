from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv


_LOCAL_ENV_FILE = Path(__file__).resolve().parents[1] / ".env.local"
if os.getenv("ENVIRONMENT", "development").strip().lower() != "production":
    load_dotenv(_LOCAL_ENV_FILE, override=False)


_DEFAULT_FRONTEND_ORIGINS = (
    "http://localhost:8080",
    "http://127.0.0.1:8080",
    "http://localhost:8081",
    "http://127.0.0.1:8081",
)


def _as_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _required_database_url() -> str:
    value = os.getenv("DATABASE_URL", "").strip()
    if not value:
        raise RuntimeError("DATABASE_URL must be set; the local SQLite fallback is disabled")
    if any("pytest" in arg for arg in sys.argv) and not os.getenv("RACEPASS_ALLOW_REMOTE_TEST_DB"):
        lowered = value.lower()
        if not lowered.startswith(("sqlite:", "postgresql://localhost", "postgresql+psycopg://localhost", "postgresql://127.0.0.1", "postgresql+psycopg://127.0.0.1")):
            raise RuntimeError("Tests require an explicit isolated DATABASE_URL (SQLite or localhost PostgreSQL)")
    return value


def _origins(value: str | None) -> tuple[str, ...]:
    if not value:
        return _DEFAULT_FRONTEND_ORIGINS
    parsed = tuple(origin.strip().rstrip("/") for origin in value.split(",") if origin.strip())
    if not parsed:
        raise ValueError("FRONTEND_ORIGINS must contain at least one origin")
    return parsed


def _trusted_proxy_cidrs(value: str | None) -> tuple[str, ...]:
    """Return normalized proxy networks; invalid entries fail startup."""
    if not value:
        return ()
    import ipaddress

    networks: list[str] = []
    for item in value.split(","):
        candidate = item.strip()
        if not candidate:
            continue
        try:
            networks.append(str(ipaddress.ip_network(candidate, strict=False)))
        except ValueError as exc:
            raise ValueError(f"TRUSTED_PROXY_CIDRS contains an invalid network: {candidate}") from exc
    return tuple(networks)


@dataclass(frozen=True)
class Settings:
    environment: str = "development"
    deployment_version: str = ""
    database_url: str = field(default="", repr=False)
    auto_migrate: bool = True
    allow_startup_migrations: bool = False
    frontend_origins: tuple[str, ...] = _DEFAULT_FRONTEND_ORIGINS
    frontend_origins_configured: bool = True
    trusted_proxy_cidrs: tuple[str, ...] = ()
    session_secret: str | None = field(default=None, repr=False)
    csrf_secret: str | None = field(default=None, repr=False)
    google_client_id: str | None = field(default=None, repr=False)
    google_client_secret: str | None = field(default=None, repr=False)
    google_redirect_uri: str | None = None
    gmail_oauth_client_id: str | None = field(default=None, repr=False)
    gmail_oauth_client_secret: str | None = field(default=None, repr=False)
    gmail_oauth_refresh_token: str | None = field(default=None, repr=False)
    resend_api_key: str | None = field(default=None, repr=False)
    resend_from_email: str | None = None
    ticket_signing_secret: str | None = field(default=None, repr=False)
    storage_mode: str = "s3"
    storage_endpoint: str | None = field(default=None, repr=False)
    storage_bucket: str | None = None
    storage_region: str = "auto"
    storage_access_key: str | None = field(default=None, repr=False)
    storage_secret_key: str | None = field(default=None, repr=False)
    storage_local_root: str = ".storage"
    storage_public_base_url: str = "http://localhost:8010"
    storage_signed_url_ttl_seconds: int = 900
    storage_max_upload_bytes: int = 2_000_000
    storage_max_dimension: int = 4096
    # Communication encryption key (for encrypting sensitive credentials like app passwords)
    # Generate with: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    communication_encryption_key: str | None = field(default=None, repr=False)
    # MFA remains available but is opt-in until the rollout is complete.
    admin_mfa_enabled: bool = False
    cashfree_environment: str = "sandbox"
    cashfree_client_id: str | None = field(default=None, repr=False)
    cashfree_client_secret: str | None = field(default=None, repr=False)
    cashfree_enabled: bool = False
    cashfree_allow_sandbox_in_production: bool = False
    cashfree_webhook_url: str | None = None
    whatsapp_webhook_verify_token: str | None = field(default=None, repr=False)
    whatsapp_app_secret: str | None = field(default=None, repr=False)
    whatsapp_access_token: str | None = field(default=None, repr=False)
    whatsapp_phone_number_id: str | None = None
    whatsapp_graph_api_version: str = "v23.0"
    whatsapp_default_country_code: str = "91"
    whatsapp_ticket_template_name: str | None = None
    whatsapp_ticket_template_language: str = "en_US"
    whatsapp_ticket_template_variable_name: str = "registration_reference"
    whatsapp_test_template_name: str | None = None
    vapid_public_key: str | None = None
    vapid_private_key: str | None = field(default=None, repr=False)
    vapid_subject: str = "mailto:hello@sportpassindia.com"

    @classmethod
    def from_environment(cls) -> "Settings":
        raw_origins = os.getenv("FRONTEND_ORIGINS")
        raw_environment = os.getenv("ENVIRONMENT")
        if not raw_environment:
            raise RuntimeError("ENVIRONMENT must be explicitly set to development, test, or production")
        return cls(
            environment=raw_environment.strip().lower(),
            deployment_version=os.getenv("RENDER_GIT_COMMIT", os.getenv("APP_VERSION", "")),
            database_url=_required_database_url(),
            auto_migrate=_as_bool(os.getenv("AUTO_MIGRATE"), default=True),
            allow_startup_migrations=_as_bool(os.getenv("ALLOW_STARTUP_MIGRATIONS"), default=False),
            frontend_origins=_origins(raw_origins),
            frontend_origins_configured=bool(raw_origins and _origins(raw_origins)),
            trusted_proxy_cidrs=_trusted_proxy_cidrs(os.getenv("TRUSTED_PROXY_CIDRS")),
            session_secret=os.getenv("SESSION_SECRET"),
            csrf_secret=os.getenv("CSRF_SECRET"),
            google_client_id=os.getenv("GOOGLE_CLIENT_ID"),
            google_client_secret=os.getenv("GOOGLE_CLIENT_SECRET"),
            google_redirect_uri=os.getenv("GOOGLE_REDIRECT_URI"),
            gmail_oauth_client_id=os.getenv("GMAIL_OAUTH_CLIENT_ID"),
            gmail_oauth_client_secret=os.getenv("GMAIL_OAUTH_CLIENT_SECRET"),
            gmail_oauth_refresh_token=os.getenv("GMAIL_OAUTH_REFRESH_TOKEN"),
            resend_api_key=os.getenv("RESEND_API_KEY"),
            resend_from_email=os.getenv("RESEND_FROM_EMAIL"),
            ticket_signing_secret=os.getenv("TICKET_SIGNING_SECRET"),
            storage_mode=os.getenv("STORAGE_MODE", "s3").strip().lower(),
            storage_endpoint=os.getenv("STORAGE_ENDPOINT"),
            storage_bucket=os.getenv("STORAGE_BUCKET"),
            storage_region=os.getenv("STORAGE_REGION", "auto").strip(),
            storage_access_key=os.getenv("STORAGE_ACCESS_KEY"),
            storage_secret_key=os.getenv("STORAGE_SECRET_KEY"),
            storage_local_root=os.getenv("STORAGE_LOCAL_ROOT", ".storage"),
            storage_public_base_url=os.getenv("STORAGE_PUBLIC_BASE_URL", "http://localhost:8010").rstrip("/"),
            storage_signed_url_ttl_seconds=int(os.getenv("STORAGE_SIGNED_URL_TTL_SECONDS", "900")),
            storage_max_upload_bytes=int(os.getenv("STORAGE_MAX_UPLOAD_BYTES", "2000000")),
            storage_max_dimension=int(os.getenv("STORAGE_MAX_DIMENSION", "4096")),
            communication_encryption_key=os.getenv("COMMUNICATION_ENCRYPTION_KEY"),
            admin_mfa_enabled=_as_bool(os.getenv("ADMIN_MFA_ENABLED"), default=False),
            cashfree_environment=os.getenv("CASHFREE_ENVIRONMENT", "sandbox").strip().lower(),
            cashfree_client_id=os.getenv("CASHFREE_CLIENT_ID"),
            cashfree_client_secret=os.getenv("CASHFREE_CLIENT_SECRET"),
            cashfree_enabled=_as_bool(os.getenv("CASHFREE_ENABLED"), default=False),
            cashfree_allow_sandbox_in_production=_as_bool(os.getenv("CASHFREE_ALLOW_SANDBOX_IN_PRODUCTION"), default=False),
            cashfree_webhook_url=os.getenv("CASHFREE_WEBHOOK_URL"),
            whatsapp_webhook_verify_token=os.getenv("WHATSAPP_WEBHOOK_VERIFY_TOKEN"),
            whatsapp_app_secret=os.getenv("WHATSAPP_APP_SECRET"),
            whatsapp_access_token=os.getenv("WHATSAPP_ACCESS_TOKEN"),
            whatsapp_phone_number_id=os.getenv("WHATSAPP_PHONE_NUMBER_ID"),
            whatsapp_graph_api_version=os.getenv("WHATSAPP_GRAPH_API_VERSION", "v23.0").strip(),
            whatsapp_default_country_code=os.getenv("WHATSAPP_DEFAULT_COUNTRY_CODE", "91").strip(),
            whatsapp_ticket_template_name=os.getenv("WHATSAPP_TICKET_TEMPLATE_NAME") or None,
            whatsapp_ticket_template_language=os.getenv("WHATSAPP_TICKET_TEMPLATE_LANGUAGE", "en_US").strip(),
            whatsapp_ticket_template_variable_name=os.getenv("WHATSAPP_TICKET_TEMPLATE_VARIABLE_NAME", "registration_reference").strip(),
            whatsapp_test_template_name=os.getenv("WHATSAPP_TEST_TEMPLATE_NAME") or None,
            vapid_public_key=os.getenv("VAPID_PUBLIC_KEY"),
            vapid_private_key=os.getenv("VAPID_PRIVATE_KEY"),
            vapid_subject=os.getenv("VAPID_SUBJECT", "mailto:hello@sportpassindia.com"),
        )

    @property
    def cashfree_ready(self) -> bool:
        return bool(self.cashfree_enabled and self.cashfree_client_id and self.cashfree_client_secret
                    and self.cashfree_webhook_url and self.cashfree_webhook_url.startswith("https://")
                    and self.cashfree_webhook_url.endswith("/api/v1/webhooks/cashfree"))

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def push_ready(self) -> bool:
        return bool(self.vapid_public_key and self.vapid_private_key and self.vapid_subject)

    def validate_runtime(self) -> None:
        """Fail closed for production-only configuration mistakes."""
        if self.environment not in {"development", "test", "production"}:
            raise RuntimeError("ENVIRONMENT must be development, test, or production")
        if self.cashfree_enabled and self.cashfree_environment not in {"sandbox", "production"}:
            raise RuntimeError("CASHFREE_ENVIRONMENT must be sandbox or production")
        if self.cashfree_enabled and not self.cashfree_ready:
            raise RuntimeError("Cashfree requires credentials and an HTTPS CASHFREE_WEBHOOK_URL")
        if (self.cashfree_enabled and self.is_production and self.cashfree_environment != "production"
                and not self.cashfree_allow_sandbox_in_production):
            raise RuntimeError("Production application requires production Cashfree configuration unless the explicit sandbox-testing override is enabled")
        if self.storage_mode not in {"local", "s3"}:
            raise RuntimeError("STORAGE_MODE must be either local or s3")
        if self.storage_signed_url_ttl_seconds < 60 or self.storage_signed_url_ttl_seconds > 86400:
            raise RuntimeError("STORAGE_SIGNED_URL_TTL_SECONDS must be between 60 and 86400")
        if self.storage_max_upload_bytes <= 0 or self.storage_max_dimension < 32:
            raise RuntimeError("Storage upload limits are invalid")

        if self.storage_mode == "s3":
            missing_storage = [
                name
                for name, value in (
                    ("STORAGE_ENDPOINT", self.storage_endpoint),
                    ("STORAGE_BUCKET", self.storage_bucket),
                    ("STORAGE_REGION", self.storage_region),
                    ("STORAGE_ACCESS_KEY", self.storage_access_key),
                    ("STORAGE_SECRET_KEY", self.storage_secret_key),
                )
                if not value
            ]
            if missing_storage:
                raise RuntimeError(f"Missing required S3 storage configuration: {', '.join(missing_storage)}")

        if not self.is_production:
            return

        missing = [
            name
            for name, value in (
                ("DATABASE_URL", self.database_url),
                ("SESSION_SECRET", self.session_secret),
                ("CSRF_SECRET", self.csrf_secret),
                ("TICKET_SIGNING_SECRET", self.ticket_signing_secret),
                ("FRONTEND_ORIGINS", self.frontend_origins_configured),
                ("STORAGE_ENDPOINT", self.storage_endpoint),
                ("STORAGE_BUCKET", self.storage_bucket),
                ("STORAGE_REGION", self.storage_region),
                ("STORAGE_ACCESS_KEY", self.storage_access_key),
                ("STORAGE_SECRET_KEY", self.storage_secret_key),
            )
            if not value
        ]
        if missing:
            raise RuntimeError(f"Missing required production configuration: {', '.join(missing)}")
        if self.database_url.startswith("sqlite"):
            raise RuntimeError("Production must use PostgreSQL; SQLite is development-only")
        if self.storage_mode != "s3":
            raise RuntimeError("Production must use S3-compatible object storage")
        if not all(origin.startswith("https://") and origin != "*" for origin in self.frontend_origins):
            raise RuntimeError("Production FRONTEND_ORIGINS must contain only exact HTTPS origins")
        if self.storage_endpoint and not self.storage_endpoint.startswith("https://"):
            raise RuntimeError("Production STORAGE_ENDPOINT must use HTTPS")
        lowered_database_url = self.database_url.lower()
        if "sslmode=disable" in lowered_database_url or not any(
            marker in lowered_database_url for marker in ("sslmode=require", "sslmode=verify-ca", "sslmode=verify-full")
        ):
            raise RuntimeError("Production DATABASE_URL must require TLS with sslmode=require or stronger")
        if self.auto_migrate and not self.allow_startup_migrations:
            raise RuntimeError("Production migrations must run as an explicit release command")

        if not self.is_production:
            return

        # Production requires communication encryption key for credential security
        if not self.communication_encryption_key:
            raise RuntimeError("COMMUNICATION_ENCRYPTION_KEY must be set in production")
        try:
            from cryptography.fernet import Fernet
            Fernet(self.communication_encryption_key.encode("ascii"))
        except (ValueError, TypeError, UnicodeEncodeError) as exc:
            raise RuntimeError("COMMUNICATION_ENCRYPTION_KEY must be a valid Fernet key") from exc

        for name, value in (
            ("SESSION_SECRET", self.session_secret),
            ("CSRF_SECRET", self.csrf_secret),
            ("TICKET_SIGNING_SECRET", self.ticket_signing_secret),
        ):
            normalized = (value or "").strip().lower()
            if len(normalized) < 32 or any(
                marker in normalized
                for marker in ("replace-with", "placeholder", "changeme", "example", "default")
            ):
                raise RuntimeError(f"{name} must be a long, randomly generated production secret")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings.from_environment()
    settings.validate_runtime()
    return settings
