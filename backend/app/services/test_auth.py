"""Resolution of the synthetic demo identities for test authentication.

Read-only: never creates users, identities or roles. Only the exact identities
created by the ``demo_users_v1`` seed are accepted (same matching rules as the
seed, via ``is_exact_demo_match``); the admin must additionally already hold
``superadmin`` and the user must hold no role.
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from app.auth.demo import DEMO_PROVIDER_USER_IDS
from app.models.external_identity import PROVIDER_GITHUB
from app.models.person import Person
from app.models.platform_role import ROLE_SUPERADMIN
from app.repositories.identity import IdentityRepository
from app.repositories.role import RoleRepository
from app.seeds.demo_users import (
    DEMO_USERS,
    demo_user_for_handle,
    is_exact_demo_match,
)


class DemoIdentityMissingError(Exception):
    """The demo identity does not exist (seed not run)."""


class DemoIdentityInconsistentError(Exception):
    """The demo identity exists but is not exactly what the seed creates."""


def resolve_demo_person(session: Session, handle: str) -> Person:
    demo = demo_user_for_handle(handle)
    identity = IdentityRepository(session).get_by_provider_identifier(PROVIDER_GITHUB, demo.handle)
    if identity is None:
        raise DemoIdentityMissingError
    if not is_exact_demo_match(session, demo, identity):
        raise DemoIdentityInconsistentError
    roles = RoleRepository(session).list_roles(identity.person_id)
    expected = [ROLE_SUPERADMIN] if demo.superadmin else []
    if sorted(roles) != expected:
        raise DemoIdentityInconsistentError
    person = session.get(Person, identity.person_id)
    if person is None:  # pragma: no cover - FK guarantees existence
        raise DemoIdentityInconsistentError
    return person


def is_consistent_demo_person(session: Session, person_id: uuid.UUID) -> bool:
    """True only if ``person_id`` is exactly one of the seeded demo users.

    Read-only. Applies the seed/test-auth rules: exact provider, id, username
    and display name, only that identity, admin holds exactly ``superadmin`` and
    the user holds no role. Used to verify demo-flagged sessions only.
    """
    identities = IdentityRepository(session).list_identities_for_person(person_id)
    for identity in identities:
        if identity.provider != PROVIDER_GITHUB or identity.provider_user_id is None:
            continue
        if identity.provider_user_id not in DEMO_PROVIDER_USER_IDS:
            continue
        demo = next(d for d in DEMO_USERS if d.handle == identity.provider_user_id)
        if not is_exact_demo_match(session, demo, identity):
            return False
        roles = RoleRepository(session).list_roles(person_id)
        return sorted(roles) == ([ROLE_SUPERADMIN] if demo.superadmin else [])
    return False
