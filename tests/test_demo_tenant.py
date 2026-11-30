"""The generated demo tenant: deterministic, realistic in scale, referentially
intact, and every triplet goes through the real transpiler."""

import contextlib
import datetime
import io
import os

import pytest

from pseudo_domo_mcp.core import assets, dedup, snapshot, store
from pseudo_domo_mcp.demo.tenant_gen import generate_tenant
from pseudo_domo_mcp.providers.demo_provider import DemoProvider, demo_tenant
from pseudo_domo_mcp.transpiler import pipeline

AS_OF = datetime.datetime(2026, 11, 30, tzinfo=datetime.timezone.utc)


@pytest.fixture(scope="module")
def tenant():
    return generate_tenant(7, as_of=AS_OF)


def test_deterministic(tenant):
    assert generate_tenant(7, as_of=AS_OF) == tenant
    assert generate_tenant(8, as_of=AS_OF)["datasets"] != tenant["datasets"]


def test_snapshot_shape(tenant):
    for k in ("snapshot_id", "taken_at", "source", "instance", "counts", "datasets", "dataflows",
              "cards", "pages", "activity", "executions", "triplets", "triplet_errors", "errors"):
        assert k in tenant
    assert tenant["source"] == "demo" and tenant["instance"] == "northwind-demo"
    c = tenant["counts"]
    assert c["datasets"] == len(tenant["datasets"]) and c["triplets"] == len(tenant["triplets"])


def test_scale(tenant):
    c = tenant["counts"]
    assert 35 <= c["pages"] <= 45
    assert 130 <= c["cards"] <= 170
    assert 70 <= c["dataflows"] <= 90
    assert 180 <= c["datasets"] <= 220
    magic = sum(d["databaseType"] == "MAGIC" for d in tenant["dataflows"])
    sql = sum(d["databaseType"] == "SQL" for d in tenant["dataflows"])
    assert magic >= 60 and 8 <= sql <= 12
    sources = {d["_source_system"] for d in tenant["datasets"]}
    assert 20 <= len(sources) <= 30
    assert 5_000 <= c["activity_events"] <= 20_000


def test_referential_integrity(tenant):
    ds = {d["id"] for d in tenant["datasets"]}
    cards = {c["id"] for c in tenant["cards"]}
    pages = {p["id"] for p in tenant["pages"]}
    for df in tenant["dataflows"]:
        assert set(df["inputDatasetIds"]) <= ds and set(df["outputDatasetIds"]) <= ds
        assert df["_triplet_lineage_id"] in tenant["triplets"]
        assert df["id"] in tenant["executions"]
    for c in tenant["cards"]:
        assert set(c["boundDatasetIds"]) <= ds
        assert c["beastModeCount"] == len(c["_beastModes"])
        assert c["pageId"] in pages or c["pageId"] == ""
    for p in tenant["pages"]:
        assert set(p["cardIds"]) <= cards and p["cardIds"]
    objs = ds | cards | pages
    assert all(e["objectId"] in objs for e in tenant["activity"])
    for d in tenant["datasets"]:
        names = [c["name"] for c in d["schema"]["columns"]]
        assert len(names) == len(set(names)) == d["columns"]


def test_realism_features(tenant):
    flows = tenant["dataflows"]
    assert sum(1 for d in flows if d.get("_has_writeback")) >= 2
    assert any(d["_governance"] == "shadow" for d in flows)
    assert any(c["pageId"] == "" for c in tenant["cards"])            # orphan cards
    viewed = {e["objectId"] for e in tenant["activity"]}
    assert any(p["id"] not in viewed for p in tenant["pages"])       # dormant pages
    consumers = {}
    for c in tenant["cards"]:
        consumers.setdefault(c["boundDatasetIds"][0], set()).add(c["pageId"])
    assert any(len(v - {""}) > 1 for v in consumers.values())        # shared across pages
    assert any(any(f["status"] == "FAILED" for f in v) for v in tenant["executions"].values())


def test_duplicates_detected(tenant):
    clusters = dedup.detect_duplicates(tenant["dataflows"])["clusters"]
    assert len(clusters) >= 2 and max(len(c["member_ids"]) for c in clusters) >= 3


def test_multi_level_chains(tenant):
    producers = {o: d for d in tenant["dataflows"] for o in d["outputDatasetIds"]}

    def depth(df, seen=()):
        ups = [producers[i] for i in df["inputDatasetIds"] if i in producers]
        return 1 + max((depth(u, seen + (df["id"],)) for u in ups if u["id"] not in seen), default=0)

    deep = [d for d in tenant["dataflows"] if depth(d) >= 2]
    assert len(deep) >= 5
    assert any(depth(d) >= 3 for d in tenant["dataflows"])


def test_every_triplet_transpiles(tenant, tmp_path):
    p = DemoProvider()
    for df in tenant["dataflows"]:
        lid = df["_triplet_lineage_id"]
        tdir = p.triplet_dir(lid)
        out = tmp_path / lid
        with contextlib.redirect_stdout(io.StringIO()):
            r = pipeline.run(lid, tdir, str(out / "o"), str(out / "s"))
        want = "PASS" if df["databaseType"] == "MAGIC" else "NEEDS_REVIEW"
        assert r["reconciliation"]["gate"] == want, (df["name"], r["reconciliation"])


def test_inventory_on_demo_provider():
    inv = assets.build_inventory(DemoProvider())
    t = demo_tenant()
    assert inv["counts_by_type"]["magic_etl"] + inv["counts_by_type"]["sql_dataflow"] == len(t["dataflows"])
    assert inv["counts_by_type"]["page"] == len(t["pages"])
    assert DemoProvider().test_connection()[0]["status"] == "ok"


def test_seed_writes_snapshot(tmp_path, monkeypatch):
    from pseudo_domo_mcp.demo import seed
    ls = store.LocalStore(str(tmp_path / "state.json"))
    monkeypatch.setattr(store, "get_store", lambda: ls)
    idx = seed.seed_demo_snapshot()
    assert idx["source"] == "demo" and snapshot.latest_index()["snapshot_id"] == idx["snapshot_id"]
    assert snapshot.load()["counts"]["dataflows"] == idx["counts"]["dataflows"]
    # Not overwritten without force; overwritten with it.
    ls.put("snapshot_index", "latest", dict(idx, snapshot_id="other"))
    assert seed.seed_demo_snapshot()["snapshot_id"] == "other"
    assert seed.seed_demo_snapshot(force=True)["snapshot_id"] == idx["snapshot_id"]
