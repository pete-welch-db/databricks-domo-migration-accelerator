"""DemoProvider — serves the generated demo tenant from memory.

A realistic, seeded synthetic Domo estate (see `pseudo_domo_mcp.demo`) with the
same read surface as SnapshotProvider. The tenant is generated once per
process and cached; no network, no store, no Domo credentials.
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional

from .base import DomoProvider

_CACHE: Dict[int, Dict[str, Any]] = {}
_LOCK = threading.Lock()


def demo_tenant(seed: int = 7) -> Dict[str, Any]:
    """The generated tenant for `seed`, built once per process."""
    with _LOCK:
        if seed not in _CACHE:
            from ..demo.tenant_gen import generate_tenant
            _CACHE[seed] = generate_tenant(seed)
        return _CACHE[seed]


class DemoProvider(DomoProvider):
    def __init__(self, seed: int = 7):
        self.seed = seed

    @property
    def _t(self) -> Dict[str, Any]:
        return demo_tenant(self.seed)

    def list_datasets(self) -> List[Dict[str, Any]]:
        return list(self._t["datasets"])

    def list_dataflows(self) -> List[Dict[str, Any]]:
        return list(self._t["dataflows"])

    def list_cards(self) -> List[Dict[str, Any]]:
        return list(self._t["cards"])

    def list_pages(self) -> List[Dict[str, Any]]:
        return list(self._t["pages"])

    def activity_log(self, hours: int = 720) -> List[Dict[str, Any]]:
        return list(self._t["activity"])

    def dataflow_executions(self, dataflow_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        return list(self._t["executions"].get(dataflow_id, []))[:limit]

    def get_lineage_triplet(self, lineage_id: str) -> Optional[Dict[str, Any]]:
        return self._t["triplets"].get(lineage_id)

    def test_connection(self) -> List[Dict[str, Any]]:
        c = self._t["counts"]
        return [{"plane": "demo", "name": "Demo tenant (Northwind Manufacturing)", "status": "ok",
                 "unlocks": "Everything (generated sample estate, no Domo calls)",
                 "detail": (f"{c['pages']} pages, {c['cards']} cards, {c['dataflows']} DataFlows, "
                            f"{c['datasets']} DataSets, {c['activity_events']} usage events "
                            f"(seed {self.seed})"),
                 "ms": 0}]
