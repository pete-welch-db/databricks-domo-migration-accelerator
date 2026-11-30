"""Projects (page + dependency closure), intake docs, and one-token Domo auth."""

import json
import os

import pytest
from fastapi.testclient import TestClient

from pseudo_domo_mcp.core import domo_auth, intake, projects
from pseudo_domo_mcp.providers.demo_provider import DemoProvider
from pseudo_domo_mcp.providers.fixture_provider import FixtureProvider


def test_every_page_becomes_a_project_with_its_closure():
    fp = FixtureProvider()
    res = projects.build_projects(fp)
    assert res["counts"]["projects"] == len(fp.list_pages())
    p = next(x for x in res["projects"] if x["name"] == "Aftermarket Executive")
    assert p["counts"]["cards"] == 2 and p["counts"]["flows"] == 1
    roles = {d["role"] for d in p["datasets"]}
    assert {"card", "source"} <= roles
    assert "Salesforce" in p["connectors"]
    # edges run source -> flow -> dataset -> card
    kinds = {(e["from"].split(":")[0], e["to"].split(":")[0]) for e in p["edges"]}
    assert ("dataset", "flow") in kinds and ("flow", "dataset") in kinds and ("dataset", "card") in kinds


def test_shared_assets_and_build_order_on_demo_tenant():
    res = projects.build_projects(DemoProvider())
    assert res["counts"]["projects"] >= 30
    assert any(p["shared_datasets"] for p in res["projects"])
    deep = max(res["projects"], key=lambda p: p["counts"]["flows"])
    order = [f["id"] for f in deep["flows"]]
    produced_by = {o: f["id"] for f in deep["flows"] for o in f["outputs"]}
    for i, f in enumerate(deep["flows"]):       # every upstream flow comes first
        for inp in f["inputs"]:
            up = produced_by.get(inp)
            if up and up != f["id"]:
                assert order.index(up) < i


def test_plan_validation_and_roundtrip():
    pid = projects.build_projects(FixtureProvider())["projects"][0]["project_id"]
    assert projects.get_plan(pid)["status"] == "not started"
    projects.save_plan(pid, catalog="c", schema="s", build_mode="ui", wave="Wave 2")
    assert projects.get_plan(pid)["build_mode"] == "ui"
    with pytest.raises(ValueError):
        projects.save_plan(pid, build_mode="nope")


def test_intake_package_contents(tmp_path):
    fp = FixtureProvider()
    pid = next(p["project_id"] for p in projects.build_projects(fp)["projects"]
               if p["name"] == "Aftermarket Executive")
    projects.save_plan(pid, catalog="mfg", schema="aftermarket")
    r = intake.generate(fp, pid, publish=False, local_root=str(tmp_path))
    assert {"REQUIREMENTS.md", "DESIGN.md", "GENIE_CODE_PROMPT.md", "project.json",
            "extract/domo_extract.py", "extract/bronze_domo.sql", "extract/domo_extract.job.yml",
            "extract/databricks.yml", "extract/reconcile.sql", "extract/README.md",
            "extract/datasets.json"} == set(r["files"])
    req = open(os.path.join(tmp_path, pid, "REQUIREMENTS.md")).read()
    des = open(os.path.join(tmp_path, pid, "DESIGN.md")).read()
    assert "## 6. Acceptance criteria" in req and "Claim Rate" in req
    assert "mfg.aftermarket.customer_360_aftermarket" in req
    assert "```mermaid" in des and "CREATE OR REPLACE" in des and "**PASS**" in des
    pj = json.load(open(os.path.join(tmp_path, pid, "project.json")))
    assert pj["plan"]["catalog"] == "mfg" and pj["project"]["project_id"] == pid
    assert projects.get_plan(pid)["status"] == "intake ready"


def test_intake_flags_missing_target(tmp_path):
    fp = FixtureProvider()
    pid = projects.build_projects(fp)["projects"][0]["project_id"]
    intake.generate(fp, pid, publish=False, local_root=str(tmp_path))
    des = open(os.path.join(tmp_path, pid, "DESIGN.md")).read()
    assert "Target catalog/schema not set" in des


def test_domo_auth_normalize_and_local_connect(monkeypatch):
    assert domo_auth.normalize_instance("https://Acme.domo.com/page/1") == "acme"
    assert domo_auth.normalize_instance("acme.domo.com") == "acme"
    with pytest.raises(ValueError):
        domo_auth.normalize_instance("not a host!")
    for k in ("DOMO_INSTANCE", "DOMO_DEVELOPER_TOKEN", "PSEUDO_DOMO_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    r = domo_auth.connect("acme", "tok-123", test=False)
    assert r["provider"] == "live" and r["instance"] == "acme" and r["token_present"]
    assert r["secret"]["stored"] is False          # local run: env only, never config
    assert "tok-123" not in json.dumps(domo_auth.status())
    domo_auth.use_source("demo")
    assert os.environ["PSEUDO_DOMO_PROVIDER"] == "demo"


def test_project_api_endpoints(monkeypatch, tmp_path):
    monkeypatch.setenv("PSEUDO_DOMO_PROVIDER", "fixture")
    from pseudo_domo_mcp.core.domo_client import get_provider
    get_provider.cache_clear()
    from pseudo_domo_mcp.webapp.app import app
    c = TestClient(app)
    lst = c.get("/api/projects").json()
    pid = lst["projects"][0]["project_id"]
    assert c.post(f"/api/projects/{pid}/plan", json={"catalog": "x", "schema": "y"}).json()["catalog"] == "x"
    prev = c.get(f"/api/projects/{pid}/intake/preview").json()
    assert {"REQUIREMENTS.md", "DESIGN.md", "GENIE_CODE_PROMPT.md"} <= set(prev["files"])
    assert c.post("/api/domo/connect", json={"instance": "bad host", "token": "t"}).status_code == 400
    get_provider.cache_clear()


def test_scan_never_calls_the_llm(monkeypatch):
    """Connect/scan must stay fast in an App with a serving endpoint attached."""
    from pseudo_domo_mcp.core import llm
    from pseudo_domo_mcp.tools import assessment
    monkeypatch.setattr(llm, "enabled", lambda: True)

    def boom(*a, **k):
        raise AssertionError("LLM called during the scan")
    monkeypatch.setattr(llm, "_chat", boom)
    res = assessment.domo_assess("dataflows")
    assert res["assessments"] and all(a["governance_rationale"] for a in res["assessments"])
