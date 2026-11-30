"""Snapshot persistence: the Domo scan output lands in the store and the
SnapshotProvider (what the MCP app runs on) replays it faithfully."""

import os
import shutil

import pytest

from pseudo_domo_mcp.core import assets, snapshot, store, uploads
from pseudo_domo_mcp.providers.fixture_provider import FixtureProvider
from pseudo_domo_mcp.providers.snapshot_provider import SnapshotProvider


@pytest.fixture
def tmp_store(tmp_path, monkeypatch):
    ls = store.LocalStore(str(tmp_path / "state.json"))
    monkeypatch.setattr(store, "get_store", lambda: ls)
    monkeypatch.setattr(uploads, "_UPLOAD_ROOT", str(tmp_path / "_uploads"))
    return ls


def test_store_get_and_delete(tmp_store):
    tmp_store.put("uploads", "k1", {"a": 1})
    assert tmp_store.get("uploads", "k1") == {"a": 1}
    assert tmp_store.get("uploads", "missing") is None
    assert tmp_store.delete("uploads", "k1") is True
    assert tmp_store.delete("uploads", "k1") is False


def test_capture_covers_every_family(tmp_store):
    fp = FixtureProvider()
    snap = snapshot.capture(fp, source="fixture")
    assert snap["counts"]["dataflows"] == len(fp.list_dataflows())
    assert snap["counts"]["datasets"] == len(fp.list_datasets())
    with_triplet = {d["_triplet_lineage_id"] for d in fp.list_dataflows()
                    if d.get("_triplet_lineage_id")}
    assert with_triplet and with_triplet <= set(snap["triplets"])
    assert set(snap["executions"]) == {d["id"] for d in fp.list_dataflows()}


def test_snapshot_provider_replays_same_inventory(tmp_store):
    fp = FixtureProvider()
    idx = snapshot.capture_and_save(fp, source="fixture")
    assert snapshot.latest_index()["snapshot_id"] == idx["snapshot_id"]

    sp = SnapshotProvider(refresh_s=0)
    live_inv = assets.build_inventory(fp)
    replay_inv = assets.build_inventory(sp)
    assert replay_inv["counts_by_type"] == live_inv["counts_by_type"]
    lid = next(iter(snapshot.load()["triplets"]))
    assert sp.get_lineage_triplet(lid) == fp.get_lineage_triplet(lid)
    # The transpiler path (temp-dir materialization) works from the snapshot.
    assert sp.triplet_dir(lid) is not None


def test_snapshot_provider_empty_without_snapshot(tmp_store):
    sp = SnapshotProvider(refresh_s=0)
    assert sp.list_dataflows() == [] and sp.list_datasets() == []
    assert sp.test_connection()[0]["status"] == "fail"
    assert snapshot.status()["hint"]


def test_snapshot_provider_picks_up_new_scan(tmp_store):
    sp = SnapshotProvider(refresh_s=0)
    assert sp.snapshot_id is None
    idx = snapshot.capture_and_save(FixtureProvider(), source="fixture")
    assert sp.snapshot_id == idx["snapshot_id"]


def test_capture_records_partial_failures(tmp_store):
    class Flaky(FixtureProvider):
        def list_cards(self):
            raise RuntimeError("403 from Domo")

    snap = snapshot.capture(Flaky(), source="live")
    assert snap["cards"] == [] and "cards" in snap["errors"]
    assert snapshot.save(snap)["status"] == "partial"


def test_uploads_survive_lost_disk(tmp_store):
    lid = sorted(d["_triplet_lineage_id"] for d in FixtureProvider().list_dataflows()
                 if d.get("_triplet_lineage_id"))[0]
    trip = FixtureProvider().get_lineage_triplet(lid)
    meta = uploads.register_upload(dict(trip["dataflow"]), schema=trip["schema"],
                                   card=trip["card"])
    up = meta["triplet_lineage_id"]
    shutil.rmtree(uploads._UPLOAD_ROOT)          # an App restart wipes local disk
    assert uploads.get_upload(up)["triplet_lineage_id"] == up
    assert any(m["triplet_lineage_id"] == up for m in uploads.list_uploads())
    d = uploads.triplet_dir(up)                  # re-materialized from the store
    assert d and os.path.isdir(d)
    assert SnapshotProvider(refresh_s=0).get_lineage_triplet(up)["schema"] == trip["schema"]
    assert uploads.delete_upload(up) is True
    assert uploads.get_upload(up) is None


def test_migration_record_tool(tmp_store, monkeypatch):
    from pseudo_domo_mcp.tools import snapshot as snaptools
    snapshot.capture_and_save(FixtureProvider(), source="fixture")
    tmp_store.put("rationalizations", "df1", {"asset_id": "df1", "disposition": "Retire",
                                              "assigned_wave": "Wave 2"})
    tmp_store.put("asset_status", "df1", {"lineage_id": "df1", "status": "built"})
    roll = snaptools.migration_record()
    assert roll["by_disposition"] == {"Retire": 1} and roll["by_wave"] == {"Wave 2": 1}
    one = snaptools.migration_record("df1")
    assert one["status"] == "built" and one["rationalization"]["disposition"] == "Retire"
    monkeypatch.setenv("PSEUDO_DOMO_PROVIDER", "snapshot")
    assert snaptools.snapshot_refresh()["refreshed"] is False
    assert snaptools.snapshot_status()["provider_mode"] == "snapshot"


def test_console_scan_saves_snapshot(tmp_store):
    import time
    from fastapi.testclient import TestClient
    from pseudo_domo_mcp.webapp.app import app
    client = TestClient(app)
    assert client.get("/api/snapshot").json()["latest"] is None
    assert client.get("/api/inventory").status_code == 200   # a full scan
    for _ in range(100):
        if not snapshot.is_capturing() and snapshot.latest_index():
            break
        time.sleep(0.05)
    latest = client.get("/api/snapshot").json()["latest"]
    assert latest and latest["source"] == "fixture" and latest["counts"]["triplets"] > 0
    # A filtered browse is not a scan and doesn't re-capture.
    client.get("/api/inventory?asset_type=card")
    assert snapshot.latest_index()["snapshot_id"] == latest["snapshot_id"]
