"""snapshot — persist the raw Domo API output of a scan to the state store.

A scan already reads everything the assessment needs from the tenant (census,
activity log, run history). This module captures those responses — plus each
dataflow's transform triplet (Magic ETL / SQL body + output schema + Beast
Modes) — into one *snapshot* record, so the result outlives the process and
other consumers can read it without calling Domo again:

  * the MCP server (Genie Code, Claude Code, Cursor) runs on the snapshot
    (`PSEUDO_DOMO_PROVIDER=snapshot`) instead of holding its own Domo creds;
  * the console keeps working live, and every full scan refreshes the snapshot.

Store layout (works on both backends; Lakebase tables are prefixed
`pseudo_domo_`):

  snapshots[<snapshot_id>]   = {snapshot_id, taken_at, source, instance,
                                counts, datasets, dataflows, cards, pages,
                                activity, executions{df_id: [...]},
                                triplets{lineage_id: {dataflow, schema, card}},
                                triplet_errors{lineage_id: msg}}
  snapshot_index["latest"]   = {snapshot_id, taken_at, source, counts, status}

Snapshots are written whole (one JSONB row). That is fine for the estates seen
so far; a very large tenant may need the payload split per family later.
"""

from __future__ import annotations

import datetime
import os
import threading
import uuid
from typing import Any, Dict, List, Optional

from . import store

_INDEX_KEY = "latest"
_lock = threading.Lock()
_running: Dict[str, Any] = {}   # snapshot_id -> True while a capture runs


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _include_triplets() -> bool:
    return os.environ.get("PSEUDO_DOMO_SNAPSHOT_TRIPLETS", "1").strip().lower() \
        not in ("0", "false", "no", "off")


def capture(provider, source: str, instance: str = "",
            include_triplets: Optional[bool] = None) -> Dict[str, Any]:
    """Read every family from `provider` and return a snapshot dict.

    Per-call failures are recorded, never raised: a partial snapshot (e.g. no
    instance token, so no triplets) is still useful for census + usage."""
    if include_triplets is None:
        include_triplets = _include_triplets()
    errors: Dict[str, str] = {}

    def _safe(name, fn, default):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 — record and continue
            errors[name] = f"{type(e).__name__}: {e}"
            return default

    datasets = _safe("datasets", provider.list_datasets, [])
    dataflows = _safe("dataflows", provider.list_dataflows, [])
    cards = _safe("cards", provider.list_cards, [])
    pages = _safe("pages", provider.list_pages, [])
    activity = _safe("activity", provider.activity_log, [])
    executions = {}
    for df in dataflows:
        executions[df["id"]] = _safe(f"executions:{df['id']}",
                                     lambda i=df["id"]: provider.dataflow_executions(i), [])

    triplets: Dict[str, Any] = {}
    triplet_errors: Dict[str, str] = {}
    if include_triplets:
        for df in dataflows:
            lid = df.get("_triplet_lineage_id")
            if not lid or lid in triplets:
                continue
            try:
                trip = provider.get_lineage_triplet(lid)
                if trip:
                    triplets[lid] = trip
            except Exception as e:  # noqa: BLE001
                triplet_errors[lid] = f"{type(e).__name__}: {e}"

    return {
        "snapshot_id": f"snap_{datetime.datetime.now(datetime.timezone.utc):%Y%m%dT%H%M%SZ}_{uuid.uuid4().hex[:6]}",
        "taken_at": _now(),
        "source": source,
        "instance": instance,
        "counts": {"datasets": len(datasets), "dataflows": len(dataflows),
                   "cards": len(cards), "pages": len(pages),
                   "activity_events": len(activity), "triplets": len(triplets)},
        "datasets": datasets, "dataflows": dataflows,
        "cards": cards, "pages": pages,
        "activity": activity, "executions": executions,
        "triplets": triplets, "triplet_errors": triplet_errors,
        "errors": errors,
    }


def save(snap: Dict[str, Any]) -> Dict[str, Any]:
    """Persist a snapshot and point the index at it. Returns the index row."""
    s = store.get_store()
    s.put("snapshots", snap["snapshot_id"], snap)
    idx = {"snapshot_id": snap["snapshot_id"], "taken_at": snap["taken_at"],
           "source": snap["source"], "instance": snap.get("instance", ""),
           "counts": snap["counts"],
           "status": "partial" if (snap.get("errors") or snap.get("triplet_errors")) else "complete"}
    s.put("snapshot_index", _INDEX_KEY, idx)
    return idx


def latest_index() -> Optional[Dict[str, Any]]:
    try:
        return store.get_store().get("snapshot_index", _INDEX_KEY)
    except Exception:  # noqa: BLE001 — a store hiccup reads as "no snapshot"
        return None


def load(snapshot_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Load a snapshot by id, or the latest when no id is given."""
    if snapshot_id is None:
        idx = latest_index()
        if not idx:
            return None
        snapshot_id = idx["snapshot_id"]
    return store.get_store().get("snapshots", snapshot_id)


def capture_and_save(provider, source: str, instance: str = "") -> Dict[str, Any]:
    return save(capture(provider, source=source, instance=instance))


def capture_in_background(provider, source: str, instance: str = "") -> bool:
    """Start a capture on a daemon thread so a scan never waits on the
    per-flow triplet reads. Returns False if one is already running."""
    with _lock:
        if _running:
            return False
        _running["active"] = _now()

    def _run():
        try:
            capture_and_save(provider, source=source, instance=instance)
        except Exception:  # noqa: BLE001 — persistence must never break a scan
            pass
        finally:
            with _lock:
                _running.clear()

    if os.environ.get("PSEUDO_DOMO_SNAPSHOT_ASYNC", "1").strip().lower() in ("0", "false", "no"):
        _run()          # synchronous (tests; one-shot scripts)
        return True
    threading.Thread(target=_run, name="domo-snapshot", daemon=True).start()
    return True


def is_capturing() -> bool:
    with _lock:
        return bool(_running)


def status() -> Dict[str, Any]:
    """What a consumer (console, MCP, Genie Code) needs to know about the
    stored record: the latest snapshot's metadata and whether one is running."""
    idx = latest_index()
    return {
        "backend": store.get_store().backend(),
        "capturing": is_capturing(),
        "latest": idx,
        "hint": None if idx else (
            "No snapshot yet. Run Connect & Scan in the console (or call "
            "snapshot_refresh with a live/fixture provider) to capture one."),
    }
