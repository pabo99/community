"""Environment-restricted test authentication (development/test only).

Mounted by ``create_app`` only when ``TEST_AUTH_ENABLED`` is true in an allowed
environment, and re-checked on every request. Logs in as one of the two
synthetic users created by the ``demo_users_v1`` seed; it never creates users
or changes roles.
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.auth.cookies import set_csrf_cookie, set_session_cookie
from app.auth.demo import TEST_AUTH_SESSION_TTL_SECONDS
from app.auth.request_guards import is_allowed_fetch_site, is_json_content_type
from app.config import Settings, get_settings
from app.db.session import get_db
from app.schemas.auth import ErrorDetail, TestAuthLoginRequest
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


def reject_disallowed_fetch_site(request: Request) -> None:
    """403 if a ``Sec-Fetch-Site`` header is present and not same-origin/none."""
    if not is_allowed_fetch_site(request.headers.getlist("sec-fetch-site")):
        logger.warning("test_auth_login_rejected reason=fetch_site")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")


def require_json_content_type(request: Request) -> None:
    """415 unless ``Content-Type`` is ``application/json`` with valid parameters."""
    values = request.headers.getlist("content-type")
    if len(values) != 1 or not is_json_content_type(values[0]):
        logger.warning("test_auth_login_rejected reason=content_type")
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Content-Type must be application/json",
        )


async def parse_login_body(request: Request) -> TestAuthLoginRequest:
    """Parse the JSON body after the header guards (FastAPI would otherwise parse
    and reject the body before any dependency runs). Errors use the standard 422
    shape but never echo the submitted input."""
    raw = await request.body()
    if not raw:
        raise RequestValidationError(
            [{"type": "missing", "loc": ("body",), "msg": "Field required"}]
        )
    try:
        payload = json.loads(raw)
    except ValueError:  # JSONDecodeError and UnicodeDecodeError
        raise RequestValidationError(
            [{"type": "json_invalid", "loc": ("body",), "msg": "JSON decode error"}]
        ) from None
    try:
        return TestAuthLoginRequest.model_validate(payload)
    except ValidationError as exc:
        errors = exc.errors(include_url=False, include_input=False, include_context=False)
        # Unknown keys are client-chosen text: report them without echoing the key.
        raise RequestValidationError(
            [
                {**e, "loc": ("body", *e["loc"]) if e["loc"] == ("handle",) else ("body",)}
                for e in errors
            ]
        ) from None


# Order matters: gate (404) -> Sec-Fetch-Site (403) -> Content-Type (415) -> body (422).
router = APIRouter(
    prefix="/api/test-auth",
    tags=["test-auth"],
    dependencies=[
        Depends(require_test_auth_enabled),
        Depends(reject_disallowed_fetch_site),
        Depends(require_json_content_type),
    ],
)


@router.post(
    "/login",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Start a demo session (test authentication only)",
    responses={
        204: {"description": "Session started; session and CSRF cookies are set."},
        403: {"model": ErrorDetail, "description": "Cross-site request rejected."},
        404: {
            "model": ErrorDetail,
            "description": "Test authentication is inactive, or demo identities are not seeded.",
        },
        409: {"model": ErrorDetail, "description": "Demo identities are inconsistent."},
        415: {
            "model": ErrorDetail,
            "description": "Content-Type must be application/json.",
        },
        422: {
            "description": "Request body is missing, malformed, or invalid.",
            "content": {
                "application/json": {"schema": {"$ref": "#/components/schemas/HTTPValidationError"}}
            },
        },
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": TestAuthLoginRequest.model_json_schema()}},
        }
    },
)
def test_login(
    body: TestAuthLoginRequest = Depends(parse_login_body),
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
