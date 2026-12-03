"""Environment-restricted demo users seed (``demo_users_v1``).

Creates two synthetic people for development/test use only:

- ``Demo Admin``: identity ``demo-admin`` with the platform ``superadmin`` role.
- ``Demo User``: identity ``demo-user`` with no roles.

Identity isolation: the identity CHECK constraint only allows the providers
``github``, ``omegaup`` and ``discord``, and a dedicated provider would need a
migration. The demo identities therefore use provider ``github`` with the
NON-NUMERIC ``provider_user_id`` values ``demo-admin`` / ``demo-user``. GitHub
user ids are always numeric and real OAuth login looks identities up by that
numeric id, so a real GitHub account can never match or collide with them.
They are recognizable by the ``demo-`` prefix, the fixed usernames and the
display names above. ``SUPERADMIN_GITHUB_IDS`` holds numeric ids, so
``bootstrap-admins`` never matches them either.

The seed is insert-only and never updates or deletes rows. If a row already
exists for either demo id it is adopted only when it is exactly the expected
demo identity; any other state raises ``DemoSeedConflictError`` before anything
is written, so no role is ever granted to an unrelated person. Seeding creates
no sessions and enables no login mechanism.

Determinism: person and identity ids are ``uuid5`` values derived from a fixed
namespace and the demo handle, and ``verified_at`` is a fixed timestamp.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.external_identity import PROVIDER_GITHUB, ExternalIdentity
from app.models.person import Person
from app.models.platform_role import ROLE_SUPERADMIN, PlatformRole
from app.repositories.identity import IdentityRepository
from app.repositories.role import RoleRepository
from app.seeds.runner import Seed

DEMO_USERS_SEED_ID: Final = "demo_users_v1"

_NAMESPACE: Final = uuid.UUID("6f1d5a52-3c1e-4d0a-9a53-0d3e5b6a7c10")
DEMO_VERIFIED_AT: Final = datetime(2026, 1, 1, tzinfo=UTC)


class DemoSeedNotAllowedError(RuntimeError):
    """Raised when the demo seed runs in a non-allowed environment."""

    def __init__(self) -> None:
        super().__init__("Demo seed is not allowed in this environment.")


class DemoSeedConflictError(RuntimeError):
    """Raised when existing data conflicts with the demo identities."""

    def __init__(self) -> None:
        super().__init__(
            "Demo seed conflict: existing data collides with demo identities "
            "'demo-admin'/'demo-user'. Nothing was written."
        )


@dataclass(frozen=True)
class DemoUser:
    handle: str  # provider_user_id and username
    display_name: str
    superadmin: bool

    @property
    def person_id(self) -> uuid.UUID:
        return uuid.uuid5(_NAMESPACE, f"person:{self.handle}")

    @property
    def identity_id(self) -> uuid.UUID:
        return uuid.uuid5(_NAMESPACE, f"identity:{self.handle}")


DEMO_ADMIN: Final = DemoUser("demo-admin", "Demo Admin", superadmin=True)
DEMO_USER: Final = DemoUser("demo-user", "Demo User", superadmin=False)
DEMO_USERS: Final = (DEMO_ADMIN, DEMO_USER)


def demo_user_for_handle(handle: str) -> DemoUser:
    """Return the fixed demo user for ``"admin"`` or ``"user"``."""
    return {"admin": DEMO_ADMIN, "user": DEMO_USER}[handle]


def is_exact_demo_match(session: Session, demo: DemoUser, identity: ExternalIdentity) -> bool:
    """True only if ``identity`` is exactly the expected demo identity."""
    if (
        identity.provider != PROVIDER_GITHUB
        or identity.provider_user_id != demo.handle
        or identity.username != demo.handle
    ):
        return False
    person = session.get(Person, identity.person_id)
    if person is None or person.display_name != demo.display_name:
        return False
    if len(IdentityRepository(session).list_identities_for_person(person.id)) != 1:
        return False
    roles = RoleRepository(session).list_roles(person.id)
    allowed = [ROLE_SUPERADMIN] if demo.superadmin else []
    return all(role in allowed for role in roles)


def seed_demo_users(session: Session) -> None:
    """Create the demo users (no commit here). See module docstring."""
    if not get_settings().is_demo_data_allowed:
        raise DemoSeedNotAllowedError

    identities = IdentityRepository(session)
    roles = RoleRepository(session)

    # Validate everything first so a conflict aborts before any write.
    existing: dict[str, ExternalIdentity] = {}
    for demo in DEMO_USERS:
        found = identities.get_by_provider_identifier(PROVIDER_GITHUB, demo.handle)
        if found is not None:
            if not is_exact_demo_match(session, demo, found):
                raise DemoSeedConflictError
            existing[demo.handle] = found
            continue
        # No identity under the demo id: the demo username must be unused too,
        # and the deterministic ids must be free.
        username_taken = session.scalars(
            select(ExternalIdentity.id).where(
                ExternalIdentity.provider == PROVIDER_GITHUB,
                ExternalIdentity.username == demo.handle,
            )
        ).first()
        if (
            username_taken is not None
            or session.get(Person, demo.person_id) is not None
            or session.get(ExternalIdentity, demo.identity_id) is not None
        ):
            raise DemoSeedConflictError

    for demo in DEMO_USERS:
        found = existing.get(demo.handle)
        if found is None:
            person = Person(id=demo.person_id, display_name=demo.display_name)
            session.add(person)
            session.add(
                ExternalIdentity(
                    id=demo.identity_id,
                    person=person,
                    provider=PROVIDER_GITHUB,
                    provider_user_id=demo.handle,
                    username=demo.handle,
                    verified_at=DEMO_VERIFIED_AT,
                )
            )
            person_id = person.id
        else:
            person_id = found.person_id
        if demo.superadmin and not roles.has_role(person_id, ROLE_SUPERADMIN):
            session.flush()
            session.add(PlatformRole(person_id=person_id, role=ROLE_SUPERADMIN))
    session.flush()


DEMO_USERS_SEED: Final = Seed(seed_id=DEMO_USERS_SEED_ID, run=seed_demo_users)
