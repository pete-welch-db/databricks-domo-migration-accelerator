"""MCP tools over the stored migration record (snapshot + decisions).

These are what make the accelerator useful from Genie Code: instead of
re-calling Domo, an agent reads the snapshot the console's last scan saved to
Lakebase, plus every human decision recorded against it (dispositions, column
mappings, build/deploy status, generated bundles).
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

from ..core import snapshot as snapcore
from ..core import store
from ..core.domo_client import get_provider, provider_mode

__all__ = ["snapshot_status", "snapshot_refresh", "migration_record"]


def snapshot_status() -> Dict[str, Any]:
    """Which Domo snapshot the tools are reading, and how fresh it is.

    Returns the latest stored snapshot's id, capture time, source provider
    (live / fixture), per-family counts and status (complete | partial), plus
    the active provider mode. Call this first in a Genie Code session to
    confirm you're looking at the customer's real estate, not sample data."""
    st = snapcore.status()
    st["provider_mode"] = provider_mode()
    return st


def snapshot_refresh() -> Dict[str, Any]:
    """Capture a fresh snapshot from the active provider and save it.

    Only works when this process reads Domo directly (provider live or
    fixture). In snapshot mode (the default for the MCP app) there's nothing
    to read from, so refresh by running Connect & Scan in the console."""
    mode = provider_mode()
    if mode == "snapshot":
        return {"refreshed": False,
                "reason": "This server replays the stored snapshot and has no Domo "
                          "credentials. Re-scan from the console to refresh it.",
                "latest": snapcore.latest_index()}
    idx = snapcore.capture_and_save(get_provider(), source=mode,
                                    instance=os.environ.get("DOMO_INSTANCE", ""))
    return {"refreshed": True, "latest": idx}


def migration_record(asset_id: str = "") -> Dict[str, Any]:
    """The decisions and progress recorded against the Domo estate.

    Args:
        asset_id: a Domo object id (dataflow / dataset / card) or triplet
            lineage id. Empty = an estate-wide rollup.

    For one asset: its disposition + target surface + wave, accepted
    industry-model column mapping, build/deploy status, and generated bundles.
    For the rollup: counts by disposition, wave and status, and assets that
    have been built or deployed — e.g. to answer "what's left in wave 2?"."""
    s = store.get_store()
    rats = {r.get("asset_id"): r for r in s.list("rationalizations")}
    maps = {m.get("lineage_id"): m for m in s.list("mappings")}
    stat = {a.get("lineage_id"): a for a in s.list("asset_status")}
    bundles = s.list("bundles")

    if asset_id:
        return {
            "asset_id": asset_id,
            "rationalization": rats.get(asset_id),
            "mapping": maps.get(asset_id),
            "status": (stat.get(asset_id) or {}).get("status", "not started"),
            "bundles": [b for b in bundles if b.get("lineage_id") == asset_id],
            "snapshot": snapcore.latest_index(),
        }

    def _count(rows, key):
        out: Dict[str, int] = {}
        for r in rows:
            k = str(r.get(key) or "unassigned")
            out[k] = out.get(k, 0) + 1
        return out

    return {
        "snapshot": snapcore.latest_index(),
        "decided": len(rats),
        "by_disposition": _count(rats.values(), "disposition"),
        "by_wave": _count(rats.values(), "assigned_wave"),
        "by_status": _count(stat.values(), "status"),
        "built_or_deployed": sorted(stat.keys()),
        "mapped": sorted(k for k in maps.keys() if k),
        "bundles": len(bundles),
    }
