"""Getting data out of Domo: classification, landing runner, generated artifacts."""

import importlib.machinery
import importlib.util
import io
import json
import os

import pytest
import yaml

from pseudo_domo_mcp.core import extract, projects
from pseudo_domo_mcp.providers.demo_provider import DemoProvider
from pseudo_domo_mcp.providers.fixture_provider import FixtureProvider

RUNNER = os.path.join(os.path.dirname(extract.__file__), "generators", "templates",
                      "domo_extract_runner.py.tmpl")


def _runner():
    loader = importlib.machinery.SourceFileLoader("domo_extract_runner", RUNNER)
    spec = importlib.util.spec_from_loader("domo_extract_runner", loader)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _project(provider, name=None):
    ps = projects.build_projects(provider)["projects"]
    return next(p for p in ps if name is None or p["name"] == name)


def test_classification_rules():
    p = _project(FixtureProvider(), "Supplier Quality")
    by = {d["name"]: d for d in extract.classify(p)}
    excel = next(d for d in by.values() if "Excel" in d["source_system"])
    assert excel["strategy"] == "extract"
    wms = next(d for d in by.values() if "WMS" in d["source_system"])
    assert wms["strategy"] == "reingest"
    assert any(d["strategy"] == "baseline" for d in by.values())
    # overrides win
    over = extract.classify(p, {wms["id"]: "extract"})
    assert next(d for d in over if d["id"] == wms["id"])["strategy"] == "extract"


def test_demo_tenant_has_domo_only_data_to_extract():
    dp = DemoProvider()
    totals = {k: 0 for k in extract.STRATEGIES}
    for p in projects.build_projects(dp)["projects"]:
        for k, v in extract.summary(extract.classify(p)).items():
            totals[k] += v
    assert totals["extract"] > 0 and totals["reingest"] > 0 and totals["baseline"] > 0


def test_artifacts_are_valid_and_typed():
    dp = DemoProvider()
    p = max(projects.build_projects(dp)["projects"], key=lambda x: extract.summary(extract.classify(x))["extract"])
    xp = extract.build_plan(dp, p, {"catalog": "mfg", "schema": "proj", "landing": "volume"}, instance="acme")
    files = extract.render(xp)
    job = yaml.safe_load(files["extract/domo_extract.job.yml"])
    jk = next(iter(job["resources"]["jobs"]))
    assert [t["task_key"] for t in job["resources"]["jobs"][jk]["tasks"]] == ["land", "bronze"]
    assert yaml.safe_load(files["extract/databricks.yml"])["include"] == ["domo_extract.job.yml"]
    sql = files["extract/bronze_domo.sql"]
    assert "read_files('/Volumes/mfg/proj/domo_landing/extract/" in sql and "CAST(" in sql
    assert "brz_domo_" in sql and "baseline_domo_" in sql and "pathGlobFilter => 'part-*.json'" in sql
    assert "_rescued_data" in sql
    assert "row_match" in files["extract/reconcile.sql"]
    plan = json.loads(files["extract/datasets.json"])
    assert plan["instance"] == "acme" and any(d.get("columns") for d in plan["datasets"])


def _fake_domo(pages):
    calls = []

    class R(io.BytesIO):
        headers = type("H", (), {"get_content_type": staticmethod(lambda: "application/json")})()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def urlopen(req, timeout=0):
        body = json.loads(req.data.decode()) if req.data else None
        calls.append((req.get_method(), req.full_url, body))
        if "/api/query/v1/execute/export/" in req.full_url:
            off = int(body["sql"].split("OFFSET")[1])
            return R(json.dumps(pages.get(off, {"columns": ["a", "b"], "rows": []})).encode())
        if "/api/query/v1/export/" in req.full_url:
            if req.get_method() == "POST":
                return R(json.dumps({"exportStatus": "exporting"}).encode())
            return R(json.dumps([{"exportStatus": "success", "urlRowCountMap": {"s3://b/p/x.csv": 3}}]).encode())
        raise AssertionError(req.full_url)
    return urlopen, calls


def test_runner_volume_pages_and_manifest(monkeypatch, tmp_path):
    rn = _runner()
    urlopen, calls = _fake_domo({0: {"columns": ["a", "b"], "rows": [[1, "x"], [2, "y"]]},
                                 2: {"columns": ["a", "b"], "rows": [[3, "z"]]}})
    monkeypatch.setattr(rn.urllib.request, "urlopen", urlopen)
    plan = {"instance": "acme", "datasets": [
        {"id": "ds1", "name": "Uploads", "slug": "uploads", "strategy": "extract", "rows": 3, "columns": []},
        {"id": "ds2", "name": "SAP", "slug": "sap", "strategy": "reingest", "rows": 9}]}
    out = rn.run(plan, "tok", landing="volume", volume_root=str(tmp_path), chunk_rows=2)
    assert out["ok"] and len(out["results"]) == 1          # reingest is skipped
    r = out["results"][0]
    assert r["rows_landed"] == 3 and r["row_match"] and len(r["files"]) == 2
    first = open(r["files"][0]).read().splitlines()
    assert json.loads(first[0]) == {"a": 1, "b": "x"}
    assert not any(n.startswith("_") for n in os.listdir(r["path"]))   # data folder holds only parts
    assert os.path.isdir(os.path.join(str(tmp_path), "_manifests", "extract", "uploads"))
    assert all(c[1].startswith("https://acme.domo.com/api/query/v1/execute/export/ds1") for c in calls)


def test_runner_s3_export_uses_vended_credentials(monkeypatch):
    rn = _runner()
    urlopen, calls = _fake_domo({})
    monkeypatch.setattr(rn.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(rn.time, "sleep", lambda s: None)
    vended = []
    def vend(url):
        vended.append(url)
        return {"access_key_id": "AK", "secret_access_key": "SK", "session_token": "ST"}
    plan = {"instance": "acme", "datasets": [
        {"id": "ds1", "name": "Uploads", "slug": "uploads", "strategy": "extract", "rows": 3,
         "columns": [{"name": "a", "type": "LONG"}]}]}
    out = rn.run(plan, "tok", landing="s3_export", s3_root="s3://land/domo", region="us-east-1", vend=vend)
    r = out["results"][0]
    assert out["ok"] and r["export_status"] == "success" and r["rows_landed"] == 3
    assert vended[0].startswith("s3://land/domo/uploads/run=")
    post = next(c for c in calls if c[0] == "POST")
    assert post[2]["bucket"] == "land" and post[2]["path"].startswith("domo/uploads/run=")
    assert post[2]["awsSessionToken"] == "ST" and post[2]["region"] == "us-east-1"


def test_runner_records_errors_without_stopping(monkeypatch, tmp_path):
    rn = _runner()
    import urllib.error

    def urlopen(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 403, "forbidden", {}, io.BytesIO(b""))
    monkeypatch.setattr(rn.urllib.request, "urlopen", urlopen)
    plan = {"instance": "acme", "datasets": [
        {"id": "a", "name": "A", "slug": "a", "strategy": "extract"},
        {"id": "b", "name": "B", "slug": "b", "strategy": "baseline"}]}
    out = rn.run(plan, "tok", volume_root=str(tmp_path))
    assert not out["ok"] and [r["status"] for r in out["results"]] == ["error", "error"]
    assert "403" in out["results"][0]["error"]


def test_plan_validation_for_landing():
    pid = _project(FixtureProvider())["project_id"]
    projects.save_plan(pid, landing="s3_export")
    assert projects.get_plan(pid)["landing"] == "s3_export"
    with pytest.raises(ValueError):
        projects.save_plan(pid, landing="ftp")


def test_card_bound_upload_is_extracted_not_baselined():
    p = {"project_id": "x", "name": "x", "flows": [], "datasets": [
        {"id": "u", "name": "Budget Upload", "role": "card", "source_system": "Excel/Workbench",
         "rows": 10, "produced_by": []},
        {"id": "g", "name": "Gold", "role": "card", "source_system": "Domo (derived)",
         "rows": 5, "produced_by": ["f1"]}]}
    by = {d["id"]: d["strategy"] for d in extract.classify(p)}
    assert by == {"u": "extract", "g": "baseline"}
