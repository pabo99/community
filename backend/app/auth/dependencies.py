"""Request-scoped authentication and CSRF dependencies.

``get_current_person`` resolves the server-side session from the opaque cookie
and returns the authenticated Person, or raises 401. ``require_csrf`` enforces
the double-submit CSRF pattern for authenticated mutations (reusable beyond
logout).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import NoReturn

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.auth.demo import DEMO_PROVIDER_USER_IDS, TEST_AUTH_SESSION_TTL_SECONDS
from app.auth.tokens import hash_token, tokens_equal
from app.config import Settings, get_settings
from app.db.session import get_db
from app.models.person import Person
from app.models.session import UserSession
from app.repositories.session import SessionRepository
from app.services.test_auth import is_consistent_demo_person

logger = logging.getLogger("app.auth")


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Cookie"},
    )


def get_current_session(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> UserSession:
    """Return the valid, unexpired UserSession for the request, or 401."""
    token = request.cookies.get(settings.session_cookie_name)
    if not token:
        raise _unauthorized()

    repo = SessionRepository(db)
    found = repo.get_with_demo_flag(hash_token(token), DEMO_PROVIDER_USER_IDS)
    if found is None:
        raise _unauthorized()
    user_session, is_demo = found
    now = datetime.now(UTC)
    if is_demo and not settings.is_test_auth_active:
        # Fail closed before any other check; the rejection path performs no writes.
        _reject_demo("test_auth_inactive")
    if user_session.expires_at <= now:
        # Expired: clean up and treat as anonymous.
        repo.delete_session(user_session)
        raise _unauthorized()
    if is_demo:
        # Effective cap for demo sessions, also covering sessions issued before
        # the eight-hour TTL. created_at is database time (server default now()),
        # expires_at is application time; both are timezone-aware.
        if now > user_session.created_at + timedelta(seconds=TEST_AUTH_SESSION_TTL_SECONDS):
            _reject_demo("demo_session_expired")
        if not is_consistent_demo_person(db, user_session.person_id):
            _reject_demo("demo_identity_inconsistent")
    return user_session


def _reject_demo(reason: str) -> NoReturn:
    """Log the fixed rejection event (no identifiers) and raise the anonymous 401."""
    logger.warning("demo_session_rejected reason=%s", reason)
    raise _unauthorized()


def get_current_person(
    user_session: UserSession = Depends(get_current_session),
    db: Session = Depends(get_db),
) -> Person:
    """Return the authenticated Person, or 401 if anonymous/invalid."""
    person = db.get(Person, user_session.person_id)
    if person is None:
        raise _unauthorized()
    return person


def require_csrf(
    request: Request,
    user_session: UserSession = Depends(get_current_session),
    settings: Settings = Depends(get_settings),
) -> None:
    """Enforce double-submit CSRF for authenticated mutations.

    The client must send the CSRF token (from the readable CSRF cookie) in the
    configured header; it must match the token bound to the session. This does
    not rely on SameSite alone.
    """
    header_token = request.headers.get(settings.csrf_header_name)
    if not header_token or not tokens_equal(header_token, user_session.csrf_token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF validation failed",
        )
