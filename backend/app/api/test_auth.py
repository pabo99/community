"""Environment-restricted test authentication (development/test only).

Mounted by ``create_app`` only when ``TEST_AUTH_ENABLED`` is true in an allowed
environment, and re-checked on every request. Logs in as one of the two
synthetic users created by the ``demo_users_v1`` seed; it never creates users
or changes roles.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.auth.cookies import set_csrf_cookie, set_session_cookie
from app.auth.demo import TEST_AUTH_SESSION_TTL_SECONDS
from app.config import Settings, get_settings
from app.db.session import get_db
from app.schemas.auth import TestAuthLoginRequest
from app.services.auth import AuthService
from app.services.test_auth import (
    DemoIdentityInconsistentError,
    DemoIdentityMissingError,
    resolve_demo_person,
)

logger = logging.getLogger("app.auth.test_auth")


def require_test_auth_enabled(settings: Settings = Depends(get_settings)) -> None:
    """Request-time enforcement: 404 unless enabled AND in an allowed environment."""
    if not settings.is_test_auth_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")


router = APIRouter(
    prefix="/api/test-auth",
    tags=["test-auth"],
    dependencies=[Depends(require_test_auth_enabled)],
)


@router.post(
    "/login",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def test_login(
    body: TestAuthLoginRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Start a session as the demo admin or demo user."""
    try:
        person = resolve_demo_person(db, body.handle)
    except DemoIdentityMissingError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Demo identities are not seeded.",
        ) from None
    except DemoIdentityInconsistentError:
        # 409: the data conflicts with the expected synthetic identities.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Demo identities are inconsistent.",
        ) from None
    issued = AuthService(db, settings).login_existing_person(
        person, ttl_seconds=TEST_AUTH_SESSION_TTL_SECONDS
    )
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    set_session_cookie(response, settings, issued.token, max_age=TEST_AUTH_SESSION_TTL_SECONDS)
    set_csrf_cookie(response, settings, issued.csrf_token, max_age=TEST_AUTH_SESSION_TTL_SECONDS)
    logger.info("test_auth_login handle=%s", body.handle)
    return response
