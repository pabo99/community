"""Ordered registry of all data seeds run during deployment."""

from __future__ import annotations

from app.seeds.demo_users import DEMO_USERS_SEED
from app.seeds.runner import Seed
from app.seeds.standard_catalog import STANDARD_CATALOG_SEED

ALL_SEEDS: list[Seed] = [
    STANDARD_CATALOG_SEED,
]

# Synthetic demo data. Kept apart from ALL_SEEDS: the seed CLI runs these only
# in environments where ``Settings.is_demo_data_allowed`` is true.
DEMO_SEEDS: list[Seed] = [
    DEMO_USERS_SEED,
]
