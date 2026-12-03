"""Public authentication schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class AuthConfigResponse(BaseModel):
    """Public, unauthenticated capability flags. Intentionally minimal."""

    test_auth_enabled: bool


class TestAuthLoginRequest(BaseModel):
    """Test login request: only the predefined handles are accepted."""

    __test__ = False  # not a pytest class

    model_config = ConfigDict(extra="forbid")

    handle: Literal["admin", "user"]


class ErrorDetail(BaseModel):
    """Documentation-only shape of ``HTTPException`` error bodies (``{"detail": "..."}``)."""

    detail: str
