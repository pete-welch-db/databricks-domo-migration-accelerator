"""domo_client — selects the active DomoProvider.

Env-driven so the same server binary runs offline (fixtures) in dev and, once
credentials land, against the live tenant with no code change:

    PSEUDO_DOMO_PROVIDER = "fixture" (default) | "live" | "snapshot"
                           snapshot = replay the last scan stored in the state
                           store (Lakebase in an App); no Domo creds needed.
    PSEUDO_DOMO_FIXTURES = path to fixtures/ (default: repo fixtures/)
    DOMO_CLIENT_ID / DOMO_CLIENT_SECRET = live credentials (live mode only)
"""

from __future__ import annotations

import os
from functools import lru_cache

from ..providers.base import DomoProvider
from ..providers.fixture_provider import FixtureProvider


# Placeholders the deploy bundle uses when a value isn't supplied (Apps env vars
# can't be empty, and secrets get "not-set" in demo mode) — treat as unset.
_UNSET = {"", "none", "not-set"}


def _env(name: str) -> str:
    v = os.environ.get(name, "").strip()
    return "" if v.lower() in _UNSET else v


def provider_mode() -> str:
    return os.environ.get("PSEUDO_DOMO_PROVIDER", "fixture").strip().lower()


@lru_cache(maxsize=1)
def get_provider() -> DomoProvider:
    mode = provider_mode()
    if mode == "snapshot":
        from ..providers.snapshot_provider import SnapshotProvider
        return SnapshotProvider()
    if mode == "live":
        from ..providers.live_provider import LiveProvider
        return LiveProvider(
            client_id=os.environ["DOMO_CLIENT_ID"],
            client_secret=os.environ["DOMO_CLIENT_SECRET"],
            # Instance plane (dataflow internals + Beast Mode export) — optional
            # until you need the transform triplet; census works without it.
            instance=_env("DOMO_INSTANCE"),
            developer_token=_env("DOMO_DEVELOPER_TOKEN"),
        )
    fixtures = os.environ.get("PSEUDO_DOMO_FIXTURES")
    return FixtureProvider(fixtures) if fixtures else FixtureProvider()
