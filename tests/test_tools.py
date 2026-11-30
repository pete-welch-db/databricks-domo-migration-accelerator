"""End-to-end tests for the Pseudo-Domo MCP tools (against synthetic fixtures).

These exercise the plain sync tool functions directly (no MCP client needed),
which is exactly what the server wraps. Running `pytest` proves the whole
discovery -> assess -> map -> feasibility -> transpile -> plan flow works
offline and that the transpile reconcile gate goes green.
"""

from __future__ import annotations

from pseudo_domo_mcp.tools import (
    discovery, assessment, mapping, feasibility, transpile, plan,
)


def test_discover_summary():
    s = discovery.domo_discover("summary")
    assert s["counts"]["datasets"] == 9
    assert s["counts"]["dataflows"] == 7
    assert s["dataflow_types"]["MAGIC"] == 6  # 4 + 2 duplicate "copy" flows
    assert s["dataflow_types"]["SQL"] == 1
    # governed vs shadow split present
    assert s["governance_split"]["dataflows"]["governed"] >= 1
    assert s["governance_split"]["dataflows"]["shadow"] >= 1


def test_discover_scopes():
    assert len(discovery.domo_discover("datasets")["datasets"]) == 9
    assert len(discovery.domo_discover("cards")["cards"]) == 6
    assert len(discovery.domo_discover("pages")["pages"]) == 5
    assert "Oracle ERP" in discovery.domo_discover("sources")["source_systems"]


def test_assess_dataflows_classify_and_score():
    out = assessment.domo_assess("dataflows")["assessments"]
    by_name = {a["name"]: a for a in out}
    c360 = by_name["Customer 360 - Aftermarket Master"]
    assert c360["data_domain"] in ("customer", "aftersales")
    assert c360["governance"] == "governed"
    assert c360["has_triplet"] is True
    # SQL dataflow scores higher complexity than a plain magic flow
    sqlflow = by_name["Plant OEE Rollup (SQL DataFlow)"]
    assert sqlflow["database_type"] == "SQL"
    assert sqlflow["complexity"]["score"] >= 40
    # writeback flow flagged as high complexity
    capex = by_name["CapEx Tracker Aggregation (+writeback)"]
    assert any("WRITEBACK" in d for d in capex["complexity"]["drivers"])


def test_assess_summary_quick_wins():
    s = assessment.domo_assess("summary")["portfolio"]
    assert "by_domain" in s and "by_governance" in s


def test_list_and_map_industry_model():
    models = mapping.list_industry_models()["industries"]
    assert "automotive" in models and "transport_shipping" in models
    auto = mapping.list_industry_models("automotive")
    assert auto["table_count"] > 50
    assert "customer" in auto["domains"]


def test_industry_model_map_customer360():
    res = mapping.industry_model_map("ds-customer360-out-9999", industry="automotive")
    assert res["target_table"] is not None
    assert res["mapped_count"] >= 3
    # identity columns should map into the customer domain
    targets = [m["target"] for m in res["mappings"]]
    assert any(t.startswith("customer.") for t in targets)


def test_lakeflow_feasibility_ranks_and_flags_writeback():
    out = feasibility.lakeflow_feasibility()
    ratings = {r["source_system"]: r["rating"] for r in out["feasibility"]}
    assert ratings.get("Salesforce") == "GREEN"
    assert ratings.get("SQL Server (MES)") == "GREEN"
    # writeback source must be RED (re-platform, not ingest)
    assert ratings.get("Domo App/Form (writeback)") == "RED"
    # ranked GREEN-first
    order = [r["rating"] for r in out["feasibility"]]
    assert order == sorted(order, key=lambda r: {"GREEN": 0, "AMBER": 1, "RED": 2}[r])


def test_transpile_lineage_gate_passes():
    res = transpile.transpile_lineage("customer360")
    assert res["reconciliation"]["gate"] == "PASS"
    assert res["counts"]["gold_columns"] == 14
    assert res["counts"]["beast_modes_translated"] == res["counts"]["beast_modes_total"] == 5
    # emitted SQL is present and real
    assert "CREATE OR REPLACE VIEW" in res["sql"]["gold"]
    assert "semantic_metrics" in res["sql"]["gold_semantic_metrics"].lower() or \
           "Beast Mode" in res["sql"]["gold_semantic_metrics"]


def test_migration_plan_end_to_end():
    p = plan.migration_plan()
    assert p["recommended_pilot"] is not None
    assert len(p["waves"]) == 3
    # Wave 1 is always populated when governed assets exist (rank-into-thirds).
    assert len(p["waves"][0]["items"]) >= 1
    # wave 3 is the shadow-IT re-platform bucket
    assert "Lakebase" in p["waves"][2]["theme"]
    assert "source_feasibility" in p


def test_governance_is_inferred_not_pretagged():
    from pseudo_domo_mcp.core import governance
    # a managed connector + team owner + regular schedule -> governed
    df = {"owner": {"name": "Data Platform Team"}, "runCadence": "4x/day"}
    inp = [{"_source_system": "Salesforce"}, {"_source_system": "SQL Server"}]
    g = governance.infer(df, inp)
    assert g["governance"] == "governed" and g["confidence"] > 0.5
    assert any("managed" in s for s in g["signals"])
    # a writeback app -> shadow, with an explanatory signal
    df2 = {"owner": {"name": "Finance Ops"}, "runCadence": "on-submit", "_has_writeback": True}
    g2 = governance.infer(df2, [{"_source_system": "Domo App/Form (writeback)"}])
    assert g2["governance"] == "shadow"
    assert any("writeback" in s.lower() for s in g2["signals"])


def test_assess_exposes_governance_signals():
    out = assessment.domo_assess("dataflows")["assessments"]
    for a in out:
        assert "governance_signals" in a and isinstance(a["governance_signals"], list)
        assert 0.0 <= a["governance_confidence"] <= 1.0


def test_sdp_renders_real_lakeflow_sql_and_python():
    from pseudo_domo_mcp.transpiler import pipeline
    from pseudo_domo_mcp.core.domo_client import get_provider
    from pseudo_domo_mcp.core import sdp
    import tempfile, os
    p = get_provider()
    d = tempfile.mkdtemp()
    r = pipeline.run("customer360", p.lineages_dir_path(),
                     os.path.join(d, "o"), os.path.join(d, "s"))
    sql = sdp.render(r, "sql")
    assert "STREAMING TABLE" in sql and "MATERIALIZED VIEW" in sql
    assert "EXPECT" in sql                       # gold expectations
    assert "WITH METRICS" in sql                 # metric view for Beast Modes
    py = sdp.render(r, "python")
    assert "@dlt.table" in py and "expect_all_or_drop" in py
    assert "METRIC VIEW" in py                   # recommends metric view


def test_live_provider_normalizes_and_degrades():
    """LiveProvider maps the two Domo planes to the internal shape and skips
    the transform triplet when the instance token isn't configured."""
    from pseudo_domo_mcp.providers.live_provider import LiveProvider
    p = LiveProvider(client_id="x", client_secret="y")
    # no instance token -> instance-plane reads are empty / triplet is None
    assert p.list_dataflows() == []
    assert p.get_lineage_triplet("anything") is None
    assert p.triplet_dir("anything") is None
    # public-plane reads are normalized from mocked raw Domo responses
    p._bearer = lambda: "tok"
    p._public_get = lambda path: (
        [{"id": "d1", "name": "DS", "rows": 5, "columns": 2,
          "owner": {"id": "u", "name": "T"}}] if "/v1/datasets" in path
        else [] if "/v1/streams" in path else [])
    p._paginate = lambda path, limit=50: p._public_get(path)
    ds = p.list_datasets()
    assert ds[0]["id"] == "d1" and ds[0]["_source_system"] == "Domo (derived)"
    assert set(ds[0]) >= {"name", "rows", "columns", "owner", "_source_system"}


# ----- Assess enhancements: effort + usage scoring (Profiler/Analyzer) ----- #

def test_inventory_carries_effort_and_usage_bounded():
    from pseudo_domo_mcp.tools import discovery
    dfs = [a for a in discovery.domo_inventory()["assets"]
           if a["asset_type"] in ("magic_etl", "sql_dataflow")]
    assert dfs
    for a in dfs:
        assert 1 <= a["effort"]["effort_1_5"] <= 5
        assert a["effort"]["band"] in ("LOW", "MEDIUM", "HIGH")
        assert 0 <= a["usage"]["usage_score"] <= 100
        # fixtures ship an activity log + run history → usage is MEASURED
        assert a["usage"]["is_proxy"] is False
    assert any(a["effort"]["band"] == "HIGH" for a in dfs)  # writeback/SQL flow


# ----- Discovery filters ---------------------------------------------------- #

def test_apply_filter_narrows_and_facets():
    from pseudo_domo_mcp.core import filters
    from pseudo_domo_mcp.tools import discovery
    assets = discovery.domo_inventory()["assets"]
    got = filters.apply_filter(
        {"governance": "governed", "asset_type": ["magic_etl", "sql_dataflow"]}, assets)
    assert got and all(a["governance"] == "governed" for a in got)
    assert all(a["asset_type"] in ("magic_etl", "sql_dataflow") for a in got)
    assert len(got) < len(assets)
    f = filters.facets(assets)
    assert "governed" in f["governance"] and f["data_domain"]


# ----- Rationalization suggestions ----------------------------------------- #

def test_suggest_disposition_is_sane():
    from pseudo_domo_mcp.core import rationalize
    from pseudo_domo_mcp.tools import discovery
    by_name = {a["name"]: a for a in discovery.domo_inventory()["assets"]}
    cust = next(a for n, a in by_name.items() if "Customer 360" in n)
    assert rationalize.suggest_disposition(cust)["disposition"] == "Elevate"
    # A *used* writeback transform must route to Rebuild → apps_lakebase
    # (deterministic — not just "in DISPOSITIONS"). Detection is non-circular:
    # it reads the surfaced has_writeback flag, not only driver text.
    wb = {"asset_type": "magic_etl", "has_writeback": True, "governance": "shadow",
          "value": {"band": "MEDIUM"}, "usage": {"band": "MEDIUM", "usage_score": 45}}
    s = rationalize.suggest_disposition(wb)
    assert s["disposition"] == "Rebuild" and s["target_surface"] == "apps_lakebase"


# ----- Future-state estimation --------------------------------------------- #

def test_estimate_rolls_up_effort():
    from pseudo_domo_mcp.tools import estimate
    e = estimate.estimate_migration(1_200_000)
    assert e["active_assets"] >= 1
    assert e["migration_effort"]["est_fte_weeks"] > 0
    assert e["target_consumption"]["band"] in ("SMALL", "MEDIUM", "LARGE")
    assert e["savings"]["domo_annual_spend"] == 1_200_000


# ----- Orchestration (schedules + dependency graph → Workflows) ------------ #

def test_generators_emit_valid_artifacts():
    import json as _json
    import yaml as _yaml
    from pseudo_domo_mcp.core.generators import dashboard, genie, workflow, ingestion
    cols = [{"name": "region", "domo_type": "STRING"}, {"name": "revenue", "domo_type": "DOUBLE"}]
    dj = _json.loads(dashboard.render("cat.gold.sales", cols, "Sales"))
    assert dj["datasets"][0]["queryLines"] == ["SELECT * FROM cat.gold.sales"]
    gy = _yaml.safe_load(genie.render("cat.gold.sales", cols, "Sales", ["cat.gold.mv_sales"]))
    assert gy["table_identifiers"] == ["cat.gold.mv_sales", "cat.gold.sales"]  # sorted
    from pseudo_domo_mcp.tools import orchestration as _orch
    wy = _yaml.safe_load(workflow.render(_orch.orchestration_plan()))
    assert "jobs" in wy["resources"]
    files = ingestion.render_connector(
        {"name": "Salesforce", "databricks_remap": {"rating": "GREEN",
         "connector": "Lakeflow Connect — Salesforce (managed)", "pattern": "Managed connector"}},
        "cat", "sch")
    assert any("lakeflow_connect" in f for f in files) and any("connection.sql" in f for f in files)


def test_duplicate_detection_and_measured_usage():
    from pseudo_domo_mcp.tools import discovery
    inv = discovery.domo_inventory()
    # the three Customer 360 flows (identical inputs) form one cluster
    clusters = inv["duplicate_clusters"]
    assert clusters and any(len(c["member_ids"]) == 3 for c in clusters)
    by_name = {a["name"]: a for a in inv["assets"]}
    canon = by_name["Customer 360 - Aftermarket Master"]
    copy = by_name["Customer 360 - Aftermarket Master (copy)"]
    assert canon["dedup"]["is_duplicate"] is False
    assert copy["dedup"]["is_duplicate"] is True and copy["dedup"]["canonical_id"] == canon["id"]
    # usage is measured (fixtures ship activity + runs), and the used canonical
    # scores far above the unused copy → higher migration priority.
    assert canon["usage"]["is_proxy"] is False
    assert canon["priority"]["score"] > copy["priority"]["score"]


def test_dedup_and_unused_drive_retire_consolidate():
    from pseudo_domo_mcp.core import rationalize
    from pseudo_domo_mcp.tools import discovery
    by_name = {a["name"]: a for a in discovery.domo_inventory()["assets"]}
    # unused duplicate copy → Retire
    assert rationalize.suggest_disposition(
        by_name["Customer 360 - Aftermarket Master (copy)"])["disposition"] == "Retire"
    # a used duplicate would Consolidate (synthetic: dup + real usage)
    used_dup = {"asset_type": "magic_etl", "usage": {"band": "HIGH", "usage_score": 80},
                "value": {"band": "MEDIUM"}, "dedup": {"is_duplicate": True}}
    s = rationalize.suggest_disposition(used_dup)
    assert s["disposition"] == "Consolidate"


def test_assess_usage_matches_inventory():
    # domo_assess must score run-history usage identically to build_inventory
    # (regression: the assess synthetic dict once dropped the id, zeroing runs).
    from pseudo_domo_mcp.tools import assessment, discovery
    inv = {a["name"]: a for a in discovery.domo_inventory()["assets"]}
    for a in assessment.domo_assess("dataflows")["assessments"]:
        assert a["usage"]["usage_score"] == inv[a["name"]]["usage"]["usage_score"]


def test_workflow_task_keys_unique_for_same_name():
    import yaml as _yaml
    from pseudo_domo_mcp.core.generators import workflow
    orch = {"schedules": [{"dataflow_id": "df-a", "name": "Sales Load"},
                          {"dataflow_id": "df-b", "name": "Sales Load"}],
            "dependencies": [], "summary": {"by_cadence": {"manual": 2}}}
    tasks = list(_yaml.safe_load(workflow.render(orch))["resources"]["jobs"].values())[0]["tasks"]
    keys = [t["task_key"] for t in tasks]
    assert len(keys) == len(set(keys)) == 2


def test_filter_dup_and_retire_toggles():
    from pseudo_domo_mcp.core import filters
    from pseudo_domo_mcp.tools import discovery
    assets = discovery.domo_inventory()["assets"]
    dups = filters.apply_filter({"dupOnly": True}, assets)
    assert dups and all((a.get("dedup") or {}).get("is_duplicate") for a in dups)
    retire = filters.apply_filter({"retireOnly": True}, assets)
    assert len(retire) >= len(dups)  # retire pile includes dups + low usage/priority


def test_bulk_apply_preserves_suggested_surface():
    import json as _json
    from pseudo_domo_mcp.tools import rationalize
    from pseudo_domo_mcp.core import store
    rationalize.rationalize_bulk({"asset_type": ["magic_etl", "sql_dataflow"]}, "Rebuild")
    surfaces = {r["target_surface"] for r in store.get_store().list("rationalizations")}
    assert surfaces - {"none", ""}  # not blanked — suggested surfaces carried through
    try:  # cleanup
        d = _json.load(open(store._LOCAL_PATH)); d["rationalizations"] = {}
        _json.dump(d, open(store._LOCAL_PATH, "w"), indent=2)
    except Exception:
        pass


def test_list_build_targets():
    from pseudo_domo_mcp.tools import generate
    bt = generate.list_build_targets()
    keys = {t["key"] for t in bt["build_targets"]}
    assert {"etl_pipeline", "ai_bi_dashboard", "genie_space", "uc_ingestion"} <= keys


def test_orchestration_graph_and_mapping():
    from pseudo_domo_mcp.tools import orchestration
    o = orchestration.orchestration_plan()
    assert o["summary"]["dataflows"] >= 1
    assert "by_cadence" in o["summary"]
    # every dependency edge references real dataflows via a dataset
    for e in o["dependencies"]:
        assert e["from"] and e["to"] and e["via_dataset"]
    assert "Workflows" in o["databricks_mapping"]["target"]


# ----- Test connection (per-endpoint probes) ------------------------------- #

def _fake_urlopen(routes):
    """urlopen stand-in: routes = {url-substring: payload | HTTP status int}."""
    import io, json, urllib.error

    class _Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake(req, timeout=30):
        url = req.full_url
        for key, val in routes.items():
            if key in url:
                if isinstance(val, int):
                    raise urllib.error.HTTPError(url, val, "err", {}, io.BytesIO(b'{"error":"x"}'))
                return _Resp(json.dumps(val).encode())
        raise urllib.error.HTTPError(url, 404, "nf", {}, io.BytesIO(b""))
    return fake


def _by_name(rows):
    return {r["name"]: r for r in rows}


_TOKEN_ROUTES = {
    "/api/search/v1/query": {"totalResultCount": 3, "searchObjects": [{"databaseId": "d1"}]},
    "/api/data/v3/datasources/d1": {"name": "Orders", "rowCount": 5, "displayType": "Salesforce"},
    "/schema/indexed": {"tables": [{"columns": [{"name": "a", "type": "STRING"}]}]},
    "/api/content/v1/datasources/d1/cards": [{"id": "c"}],
    "/api/content/v1/pages/d1/cards": [{"id": "c"}],
    "/api/query/v1/functions/search": {"totalHits": 2, "results": [], "hasMore": False},
    "/api/audit/v1/user-audits": [{"objectId": "d1"}],
    "/dataflows/f1/executions": [{"state": "SUCCESS"}],
    "/dataflows/f1": {"id": "f1", "name": "Flow", "actions": [{}, {}],
                      "outputs": [{"dataSourceId": "d1"}]},
    "/api/dataprocessing/v1/dataflows": [{"id": "f1"}],
}


def test_connection_all_green(monkeypatch):
    """Token mode: instance + ONE access token covers every family."""
    import urllib.request
    from pseudo_domo_mcp.providers.live_provider import LiveProvider
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen(dict(_TOKEN_ROUTES)))
    rows = LiveProvider("", "", instance="acme", developer_token="tok").test_connection()
    assert all(r["status"] == "ok" for r in rows), [(r["name"], r["detail"]) for r in rows]
    by = _by_name(rows)
    assert {"Search: DataSets", "Cards on a Page", "Cards on a DataSet", "Beast Modes",
            "Activity log", "DataFlow detail", "Run history"} <= set(by)
    assert "OAuth token" not in by            # no OAuth client needed
    assert "2 actions" in by["DataFlow detail"]["detail"]
    assert "tok" not in str(by["DataFlow detail"])


def test_connection_oauth_only_all_green(monkeypatch):
    """Legacy path: OAuth client, no instance token."""
    import urllib.request
    from pseudo_domo_mcp.providers.live_provider import LiveProvider
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen({
        "/oauth/token": {"access_token": "t", "expires_in": 3600},
        "/v1/datasets": [{"id": "d1"}], "/v1/streams": [], "/v1/pages": [{"id": "p"}],
        "/v1/cards": [{"id": "c"}], "/v1/audit": [{"objectId": "d1"}]}))
    by = _by_name(LiveProvider("id", "secret").test_connection())
    assert all(by[n]["status"] == "ok" for n in ("OAuth token", "DataSets", "Pages", "Audit log"))
    assert by["DataFlow detail"]["status"] == "skipped"
    assert "secret" not in str(by)


def test_token_mode_census_and_triplet(monkeypatch):
    import urllib.request
    from pseudo_domo_mcp.providers.live_provider import LiveProvider
    routes = dict(_TOKEN_ROUTES)
    routes["/api/query/v1/functions/search"] = {"hasMore": False, "results": [
        {"id": 9, "name": "Total", "links": [{"resource": {"type": "CARD", "id": "c"}},
                                             {"resource": {"type": "DATA_SOURCE", "id": "d1"}}]}]}
    routes["/api/query/v1/functions/template/9"] = {"expression": "SUM(`a`)"}
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen(routes))
    lp = LiveProvider("", "", instance="acme", developer_token="tok")
    assert lp.list_datasets()[0]["_source_system"] == "Salesforce"
    assert lp.list_pages()[0]["cardIds"] == ["c"]
    card = next(c for c in lp.list_cards() if c["id"] == "c")
    assert card["boundDatasetIds"] == ["d1"] and card["beastModeCount"] == 1
    trip = lp.get_lineage_triplet("f1")
    assert trip["schema"]["schema"]["columns"][0]["name"] == "a"
    assert trip["card"]["beastModes"] == [{"name": "Total", "expression": "SUM(`a`)"}]


def test_connection_bad_secret_and_no_instance(monkeypatch):
    import urllib.request
    from pseudo_domo_mcp.providers.live_provider import LiveProvider
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen({"/oauth/token": 401}))
    by = _by_name(LiveProvider("id", "bad").test_connection())
    assert by["OAuth token"]["status"] == "fail" and "401" in by["OAuth token"]["detail"]
    assert by["DataSets"]["status"] == "skipped"
    # no instance/developer token -> instance probes skipped with the reason
    assert by["DataFlow detail"]["status"] == "skipped"
    assert "DOMO_INSTANCE" in by["DataFlow detail"]["detail"]


def test_connection_instance_404_is_reported(monkeypatch):
    import urllib.request
    from pseudo_domo_mcp.providers.live_provider import LiveProvider
    routes = {"/api/dataprocessing/v1/dataflows": 403}   # before the catch-alls
    routes.update(_TOKEN_ROUTES)
    routes["/api/dataprocessing/v1/dataflows"] = 403
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen(routes))
    by = _by_name(LiveProvider("", "", instance="acme", developer_token="t").test_connection())
    assert by["Search: DataSets"]["status"] == "ok"
    assert by["DataFlows (list)"]["status"] == "fail" and "403" in by["DataFlows (list)"]["detail"]
    assert by["Run history"]["status"] == "skipped"


def test_connect_test_endpoint_fixture():
    from fastapi.testclient import TestClient
    from pseudo_domo_mcp.webapp.app import app
    r = TestClient(app).post("/api/connect/test").json()
    assert r["ok"] is True and r["probes"][0]["plane"] == "fixture"
