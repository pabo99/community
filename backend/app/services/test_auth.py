"""Resolution of the synthetic demo identities for test authentication.

Read-only: never creates users, identities or roles. Only the exact identities
created by the ``demo_users_v1`` seed are accepted (same matching rules as the
seed, via ``is_exact_demo_match``); the admin must additionally already hold
``superadmin`` and the user must hold no role.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.external_identity import PROVIDER_GITHUB
from app.models.person import Person
from app.models.platform_role import ROLE_SUPERADMIN
from app.repositories.identity import IdentityRepository
from app.repositories.role import RoleRepository
from app.seeds.demo_users import demo_user_for_handle, is_exact_demo_match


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
