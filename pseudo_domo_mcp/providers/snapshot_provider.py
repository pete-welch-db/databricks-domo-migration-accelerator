"""SnapshotProvider — replays the latest Domo snapshot from the state store.

Used by the MCP server (and anything else that shouldn't call Domo directly):
every read comes from the snapshot the console's last scan persisted to
Lakebase (see core/snapshot.py). No Domo credentials are needed.

The provider re-checks the snapshot index at most every `refresh_s` seconds,
so a long-running MCP process picks up a new scan without a restart. With no
snapshot stored it returns empty families (tools then report an empty estate
and `snapshot_status` explains why) — it never falls back to sample data.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from .base import DomoProvider


class SnapshotProvider(DomoProvider):
    def __init__(self, refresh_s: float = 30.0):
        self.refresh_s = refresh_s
        self._snap: Dict[str, Any] = {}
        self._snap_id: Optional[str] = None
        self._checked = 0.0

    # -- loading ----------------------------------------------------------- #
    def _current(self) -> Dict[str, Any]:
        now = time.monotonic()
        if self._checked and (now - self._checked) < self.refresh_s:
            return self._snap
        self._checked = now
        from ..core import snapshot
        idx = snapshot.latest_index()
        if not idx:
            self._snap, self._snap_id = {}, None
            return self._snap
        if idx["snapshot_id"] != self._snap_id:
            self._snap = snapshot.load(idx["snapshot_id"]) or {}
            self._snap_id = idx["snapshot_id"] if self._snap else None
        return self._snap

    @property
    def snapshot_id(self) -> Optional[str]:
        self._current()
        return self._snap_id

    # -- DomoProvider ------------------------------------------------------ #
    def list_datasets(self) -> List[Dict[str, Any]]:
        return list(self._current().get("datasets", []))

    def list_dataflows(self) -> List[Dict[str, Any]]:
        return list(self._current().get("dataflows", []))

    def list_cards(self) -> List[Dict[str, Any]]:
        return list(self._current().get("cards", []))

    def list_pages(self) -> List[Dict[str, Any]]:
        return list(self._current().get("pages", []))

    def activity_log(self, hours: int = 720) -> List[Dict[str, Any]]:
        return list(self._current().get("activity", []))

    def dataflow_executions(self, dataflow_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        return list(self._current().get("executions", {}).get(dataflow_id, []))[:limit]

    def get_lineage_triplet(self, lineage_id: str) -> Optional[Dict[str, Any]]:
        trip = self._current().get("triplets", {}).get(lineage_id)
        if trip:
            return trip
        # Manually uploaded flows live in the store too.
        from ..core import uploads
        return uploads.get_triplet(lineage_id)

    def test_connection(self) -> List[Dict[str, Any]]:
        snap = self._current()
        if not snap:
            return [{"plane": "snapshot", "name": "Stored snapshot", "status": "fail",
                     "unlocks": "Everything (replays the last console scan)",
                     "detail": "No snapshot stored yet — run Connect & Scan in the console.",
                     "ms": 0}]
        return [{"plane": "snapshot", "name": "Stored snapshot", "status": "ok",
                 "unlocks": "Everything (replays the last console scan)",
                 "detail": f"{snap['snapshot_id']} taken {snap['taken_at']} from {snap['source']}",
                 "ms": 0}]
