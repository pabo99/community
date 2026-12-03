"""Shared constants for demo (test-authentication) sessions.

Side-effect free: importable by the login service and the session dependency
without cycles. The demo identities are NOT duplicated here; they come from the
seed module that defines them.
"""

from __future__ import annotations

from typing import Final

from app.seeds.demo_users import DEMO_ADMIN, DEMO_USER

# Lifetime of newly issued demo sessions (also the effective cap, measured from
# ``user_sessions.created_at``, applied to demo sessions issued earlier).
TEST_AUTH_SESSION_TTL_SECONDS: Final = 8 * 60 * 60

# provider_user_id values (provider ``github``) that identify demo principals.
DEMO_PROVIDER_USER_IDS: Final = frozenset({DEMO_ADMIN.handle, DEMO_USER.handle})
