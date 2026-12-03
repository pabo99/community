"""Application configuration.

Deployment configuration is provided through environment variables
(technical-design.md §10). The production ``Settings`` model intentionally
contains only configuration that the backend needs at this milestone.
"""

from __future__ import annotations

import os
import socket
from functools import lru_cache
from typing import Final

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_MAX_WORKER_ID_LENGTH: Final = 128
# Single source of truth for environments that may hold synthetic demo data and
# expose test authentication. Positive allow-list: anything else is denied.
_DEMO_DATA_ENVIRONMENTS: Final = frozenset({"development", "test"})
_LOG_LEVELS: Final = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


def _default_worker_id() -> str:
    """Generated worker id ``host:pid`` bounded to the ``jobs.locked_by`` width."""
    return f"{socket.gethostname()}:{os.getpid()}"[:_MAX_WORKER_ID_LENGTH]


class Settings(BaseSettings):
    """Backend runtime settings loaded from the environment.

    Most fields have safe development defaults. ``database_url`` is required
    (no default): the backend genuinely cannot run its persistence paths
    without it, and we do not ship a production database default
    (technical-design.md §10).
    """

    model_config = SettingsConfigDict(
        env_file=None,
        env_prefix="",
        case_sensitive=False,
        extra="ignore",
        # Validation errors must never echo input values (they can carry
        # DATABASE_URL credentials).
        hide_input_in_errors=True,
    )

    environment: str = "development"
    api_title: str = "Community Platform API"
    api_version: str = "0.1.0"

    # Required: the SQLAlchemy/psycopg connection URL, e.g.
    # postgresql+psycopg://user:pass@db:5432/community. No default is provided.
    database_url: str

    # --- GitHub OAuth / sessions -------------------------------------------
    # These are OPTIONAL for normal startup (health, non-auth routes work
    # without them). Authentication fails closed with a clear, sanitized error
    # when attempted without the required credentials (see auth config check).
    github_oauth_client_id: str | None = None
    github_oauth_client_secret: str | None = None
    # Backend callback URL registered with the GitHub OAuth App.
    github_oauth_redirect_uri: str = "http://localhost:5173/api/auth/github/callback"
    # Minimal scope: read the authenticated user's public profile.
    github_oauth_scope: str = "read:user"

    # Trusted destination the browser is sent to after login/logout. Never
    # taken from a request parameter.
    frontend_post_login_url: str = "/"

    # Opaque session cookie configuration.
    session_cookie_name: str = "community_session"
    # Absolute session lifetime in seconds (default 14 days).
    session_ttl_seconds: int = 14 * 24 * 60 * 60
    # Short-lived OAuth state lifetime in seconds.
    oauth_state_ttl_seconds: int = 10 * 60
    # CSRF cookie (double-submit) name; readable by JS so the SPA can echo it.
    csrf_cookie_name: str = "community_csrf"
    csrf_header_name: str = "X-CSRF-Token"

    # --- Authorization bootstrap -------------------------------------------
    # Comma-separated IMMUTABLE GitHub numeric user IDs to grant the platform
    # superadmin role via `make bootstrap-admins`. Never usernames. Optional:
    # empty means the bootstrap command grants nothing.
    superadmin_github_ids: str = ""

    # --- Test authentication (M1-13b) ----------------------------------------
    # Development/test only. Shared Settings: enabling it in any other
    # environment fails startup of the API, worker, scheduler and CLIs.
    test_auth_enabled: bool = False

    @model_validator(mode="after")
    def _validate_test_auth_environment(self) -> Settings:
        if self.test_auth_enabled and not self.is_test_auth_allowed:
            raise ValueError(
                "TEST_AUTH_ENABLED is only allowed when ENVIRONMENT is development or test"
            )
        return self

    # --- Worker (M1-11c) -----------------------------------------------------
    # Settings are shared with the API, so an invalid WORKER_* value also fails
    # API startup with a clear validation error.
    worker_id: str = Field(default_factory=_default_worker_id)
    worker_poll_interval_seconds: float = Field(default=2.0, gt=0)
    worker_recovery_interval_seconds: float = Field(default=60.0, gt=0)
    worker_db_backoff_base_seconds: float = Field(default=1.0, gt=0)
    worker_db_backoff_cap_seconds: float = Field(default=30.0, gt=0)
    worker_log_level: str = "INFO"

    @field_validator("worker_id")
    @classmethod
    def _validate_worker_id(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("WORKER_ID must not be empty")
        if len(stripped) > _MAX_WORKER_ID_LENGTH:
            raise ValueError(f"WORKER_ID must be at most {_MAX_WORKER_ID_LENGTH} characters")
        return stripped

    @field_validator("worker_log_level")
    @classmethod
    def _validate_worker_log_level(cls, value: str) -> str:
        level = value.strip().upper()
        if level not in _LOG_LEVELS:
            raise ValueError("WORKER_LOG_LEVEL must be one of " + ", ".join(sorted(_LOG_LEVELS)))
        return level

    @model_validator(mode="after")
    def _validate_backoff_bounds(self) -> Settings:
        if self.worker_db_backoff_cap_seconds < self.worker_db_backoff_base_seconds:
            raise ValueError(
                "WORKER_DB_BACKOFF_CAP_SECONDS must be >= WORKER_DB_BACKOFF_BASE_SECONDS"
            )
        return self

    # --- Scheduler (M1-12b) --------------------------------------------------
    # Shared with the API: an invalid SCHEDULER_* value also fails API startup.
    scheduler_demo_enabled: bool = False
    scheduler_demo_interval_seconds: int = Field(default=60, ge=10, le=86400)
    scheduler_shutdown_timeout_seconds: float = Field(default=10.0, gt=0)
    scheduler_enqueue_max_attempts: int = Field(default=5, ge=1, le=10)
    scheduler_db_retry_base_seconds: float = Field(default=1.0, gt=0)
    scheduler_db_retry_cap_seconds: float = Field(default=10.0, gt=0)
    scheduler_log_level: str = "INFO"

    @field_validator("scheduler_log_level")
    @classmethod
    def _validate_scheduler_log_level(cls, value: str) -> str:
        level = value.strip().upper()
        if level not in _LOG_LEVELS:
            raise ValueError("SCHEDULER_LOG_LEVEL must be one of " + ", ".join(sorted(_LOG_LEVELS)))
        return level

    @model_validator(mode="after")
    def _validate_scheduler_retry_bounds(self) -> Settings:
        if self.scheduler_db_retry_cap_seconds < self.scheduler_db_retry_base_seconds:
            raise ValueError(
                "SCHEDULER_DB_RETRY_CAP_SECONDS must be >= SCHEDULER_DB_RETRY_BASE_SECONDS"
            )
        return self

    @property
    def superadmin_github_id_list(self) -> list[str]:
        """Parsed, trimmed list of configured superadmin GitHub numeric ids."""
        return [part.strip() for part in self.superadmin_github_ids.split(",") if part.strip()]

    @property
    def is_development(self) -> bool:
        return self.environment.lower() == "development"

    @property
    def is_production(self) -> bool:
        return self.environment.lower() == "production"

    @property
    def is_demo_data_allowed(self) -> bool:
        """Synthetic demo data may only be seeded in development and test.

        A positive allow-list: staging, production, empty or unknown values
        are NOT allowed. Read-only; there is deliberately no environment
        variable to override it.
        """
        return self.environment.lower() in _DEMO_DATA_ENVIRONMENTS

    @property
    def is_test_auth_allowed(self) -> bool:
        """Test authentication may only exist in development and test.

        Shares the allow-list with ``is_demo_data_allowed``.
        """
        return self.is_demo_data_allowed

    @property
    def is_test_auth_active(self) -> bool:
        """The single test-authentication gate: enabled AND environment allowed.

        Used for mounting the router, ``GET /api/auth/config``, the request-time
        check on the test-auth router and demo session authorization.
        """
        return self.test_auth_enabled and self.is_test_auth_allowed

    @property
    def docs_enabled(self) -> bool:
        """OpenAPI docs are served outside production."""
        return self.environment.lower() != "production"

    @property
    def cookie_secure(self) -> bool:
        """Cookies are Secure in production; relaxed for local HTTP dev."""
        return self.is_production

    @property
    def github_oauth_configured(self) -> bool:
        return bool(self.github_oauth_client_id and self.github_oauth_client_secret)


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    # Required fields (e.g. database_url) are populated from the environment.
    return Settings()  # type: ignore[call-arg]
