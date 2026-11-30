"""intake — per-project REQUIREMENTS.md / DESIGN.md / project.json for Genie Code.

For one migration project (a Domo page + all of its dependencies, see
core/projects.py) this writes the intake package an engineer — or Genie Code
in the Databricks workspace — needs to perform the transformation:

  REQUIREMENTS.md  what the migrated dashboard must do: business context and
                   usage, the cards and their metrics (Beast Modes), every
                   DataSet contract, sources and connectors, schedules, the
                   decisions already made, and testable acceptance criteria.
  DESIGN.md        how to build it on Databricks: target catalog/schema, the
                   ingestion path per source, the flow build order, each Magic
                   ETL / SQL step mapped to bronze / silver / gold with the
                   transpiler's draft code as a starting point, metric views,
                   the Workflow schedule, the AI/BI + Genie surface, and the
                   open items to resolve.
  project.json     the same content as structured data (for agents and tools).
  GENIE_CODE_PROMPT.md  a ready-to-paste prompt that points Genie Code at the
                   package.

Everything comes from the stored migration record (Domo snapshot + decisions),
so the package is reproducible. Documents are written to a local directory and,
optionally, published to a workspace folder (`publish_to_workspace`).
"""

from __future__ import annotations

import contextlib
import datetime
import io
import json
import os
from typing import Any, Dict, List, Optional

from . import projects as projmod

DEFAULT_WORKSPACE_ROOT = "/Workspace/Shared/domo-migration/projects"


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _transpile(lineage_id: str, provider=None) -> Optional[Dict[str, Any]]:
    """Run the deterministic transpiler quietly; None if there's no triplet."""
    from ..core.domo_client import get_provider
    from ..tools.transpile import transpile_with
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            res = transpile_with(provider or get_provider(), lineage_id)
    except Exception as e:  # noqa: BLE001 — a bad flow mustn't sink the package
        return {"error": f"{type(e).__name__}: {e}"}
    return None if res.get("error") else res


def _snapshot_ref() -> Dict[str, Any]:
    from . import snapshot
    return snapshot.latest_index() or {}


def build_package(project: Dict[str, Any], plan: Dict[str, Any],
                  with_drafts: bool = True, provider=None) -> Dict[str, Any]:
    """Assemble the structured intake content for one project."""
    drafts: Dict[str, Any] = {}
    if with_drafts:
        for f in project["flows"]:
            if not f.get("lineage_id"):
                continue
            d = _transpile(f["lineage_id"], provider)
            if d and provider is not None:
                # Keep the original Domo expressions next to the translations.
                try:
                    trip = provider.get_lineage_triplet(f["lineage_id"]) or {}
                    d["domo_beast_modes"] = (trip.get("card") or {}).get("beastModes", [])
                except Exception:  # noqa: BLE001
                    d["domo_beast_modes"] = []
            drafts[f["id"]] = d
    xp = None
    if provider is not None:
        from . import extract as extmod
        from . import config as cfgmod
        cfg = cfgmod.load_config()
        xp = extmod.build_plan(provider, project, plan,
                               instance=os.environ.get("DOMO_INSTANCE", "") or cfg.domo_instance,
                               s3_root=cfg.extract_s3_root, aws_region=cfg.extract_aws_region)
    return {"schema_version": 1, "generated_at": _now(), "snapshot": _snapshot_ref(),
            "project": project, "plan": plan, "drafts": drafts, "extract": xp}


# --------------------------------------------------------------------------- #
# Markdown rendering
# --------------------------------------------------------------------------- #
def _fqn(plan: Dict[str, Any], name: str) -> str:
    cat = plan.get("catalog") or "<catalog>"
    sch = plan.get("schema") or "<schema>"
    return f"{cat}.{sch}.{name}"


def _tbl(rows: List[List[Any]], head: List[str]) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
    for r in rows:
        out.append("| " + " | ".join(str(x if x not in (None, "") else "—").replace("|", "\\|")
                                     for x in r) + " |")
    return "\n".join(out)


def render_requirements(pkg: Dict[str, Any]) -> str:
    p, plan, drafts = pkg["project"], pkg["plan"], pkg["drafts"]
    ds = {d["id"]: d for d in p["datasets"]}
    snap = pkg.get("snapshot") or {}
    L: List[str] = []
    L += [f"# Requirements — {p['name']}", "",
          f"Migration intake for the Domo page **{p['name']}** and everything it depends on. "
          "Generated by the Databricks Domo Migration Accelerator from the stored migration "
          + (f"record (snapshot `{snap['snapshot_id']}` of {snap.get('source')}, taken "
             f"{snap.get('taken_at', '')}). " if snap.get("snapshot_id")
             else "record (read live; no stored snapshot yet). ")
          + "Read with DESIGN.md in this folder.", "",
          "## 1. Scope", "",
          _tbl([["Domo page", f"{p['page']['name']} (`{p['page']['id']}`)"],
                ["Owner", p["page"]["owner"]],
                ["Usage (snapshot window)", f"{p['page']['views']} views, {p['page']['viewers']} distinct viewers"],
                ["Cards", p["counts"]["cards"]], ["Beast Modes", p["counts"]["beast_modes"]],
                ["DataFlows", p["counts"]["flows"]], ["DataSets", p["counts"]["datasets"]],
                ["Source systems", ", ".join(p["connectors"])],
                ["Wave", plan.get("wave")], ["Build mode", plan.get("build_mode")]],
               ["Item", "Value"]), ""]
    L += ["## 2. What the dashboard must show", "",
          "Every card below must render the same numbers on Databricks as in Domo.", "",
          _tbl([[c["title"], c["type"], c["beast_modes"], c["views"],
                 ", ".join(ds.get(d, {"name": d})["name"] for d in c["datasets"])]
                for c in p["cards"]],
               ["Card", "Type", "Beast Modes", "Views", "Bound DataSet(s)"]), ""]
    metrics = []
    for fid, d in drafts.items():
        domo = {b.get("name"): b.get("expression", "") for b in (d or {}).get("domo_beast_modes", [])}
        for bm in ((d or {}).get("structured") or {}).get("beast_modes", []) or []:
            metrics.append([bm.get("name"), _code(domo.get(bm.get("name"), "")),
                            _code(bm.get("spark_expr", "")),
                            "translated" if bm.get("fully_translated") else "needs review"])
    if metrics:
        L += ["### Metric definitions (Beast Modes)", "",
              "These become governed Unity Catalog metric views. The Domo expression is the "
              "source of truth for each definition.", "",
              _tbl(metrics, ["Metric", "Domo expression", "Draft Spark SQL", "Status"]), ""]
    L += ["## 3. Data contracts", "",
          "Every DataSet a card reads must exist on Databricks with the same columns and types.", ""]
    for fid, d in drafts.items():
        st = (d or {}).get("structured") or {}
        cols = st.get("gold_schema") or []
        if cols:
            out = st.get("output_dataset") or fid
            L += [f"### {out} → `{_fqn(plan, (st.get('gold_view_fqn') or 'gold').split('.')[-1])}`", "",
                  _tbl([[c.get("name"), c.get("domo_type") or c.get("type")] for c in cols],
                       ["Column", "Domo type"]), ""]
    L += ["## 4. Sources and ingestion", "",
          _tbl([[d["name"], d["source_system"], d["rows"], "yes" if d["shared"] else "no"]
                for d in p["datasets"] if d["role"] == "source"],
               ["Source DataSet", "System / connector", "Rows", "Shared with other projects"]), ""]
    L += ["## 5. Transformations and schedule", "",
          _tbl([[f["name"], f["type"], f["actions"], f["cadence"], f["owner"],
                 "yes" if f["writeback"] else "no", "yes" if f["id"] in p["shared_flows"] else "no"]
                for f in p["flows"]],
               ["DataFlow", "Type", "Steps", "Cadence", "Owner", "Writeback", "Shared"]), ""]
    xp = pkg.get("extract")
    if xp:
        sm = xp["summary"]
        L += ["### Data that must come out of Domo", "",
              f"{sm['extract']} DataSet(s) only exist in Domo and must be extracted; "
              f"{sm['baseline']} card-facing output(s) are landed as parity baselines. "
              "See DESIGN §2b and `extract/`.", "",
              _tbl([[d["name"], d["strategy"], d["reason"]] for d in xp["datasets"]
                    if d["strategy"] in ("extract", "baseline")], ["DataSet", "Strategy", "Why"]), ""]
    L += ["## 6. Acceptance criteria", "",
          "- [ ] **Schema parity:** every card-bound gold table/view matches its Domo DataSet "
          "column for column (names and types).",
          "- [ ] **Metric parity:** every Beast Mode above is defined in a metric view and "
          "returns the same value as Domo for the same filters (spot-check 3 periods).",
          "- [ ] **Row parity:** gold row counts match the Domo DataSets within 0.5% for the "
          "latest refresh.",
          "- [ ] **Extracted data:** every DataSet marked `extract` lands with Domo's row count "
          "(`extract/reconcile.sql`), using a PDP-exempt token.",
          "- [ ] **Freshness:** the Workflow refreshes at least as often as the Domo cadence above.",
          "- [ ] **Lineage:** every source in §4 lands through the ingestion path in DESIGN.md; "
          "no Domo-hosted copy remains in the chain.",
          "- [ ] **Surface:** the dashboard is rebuilt (AI/BI) or repointed per DESIGN.md, and a "
          "Genie space answers the top questions for this page.",
          "- [ ] **Access:** Unity Catalog grants mirror who could see the Domo page today.", ""]
    if p["gaps"] or p["shared_flows"] or p["shared_datasets"]:
        L += ["## 7. Known gaps and dependencies", ""]
        L += [f"- {g}" for g in p["gaps"]]
        if p["shared_datasets"]:
            L += [f"- {len(p['shared_datasets'])} DataSet(s) are shared with other projects: build "
                  "them once and reuse; check whether another project already migrated them."]
        L += [""]
    return "\n".join(L)


def render_design(pkg: Dict[str, Any]) -> str:
    p, plan, drafts = pkg["project"], pkg["plan"], pkg["drafts"]
    ds = {d["id"]: d for d in p["datasets"]}
    cat = plan.get("catalog") or "<catalog>"
    sch = plan.get("schema") or "<schema>"
    L: List[str] = []
    L += [f"# Design — {p['name']}", "",
          "How to build this project on Databricks. Generated from the migration record; the "
          "code blocks are the accelerator's deterministic first draft, to be reviewed and "
          "completed (by an engineer or Genie Code).", "",
          "## 1. Target", "",
          _tbl([["Catalog", f"`{cat}`"], ["Schema", f"`{sch}`"],
                ["Pipeline language", plan.get("language", "sql")],
                ["Layers", "bronze (raw ingest) → silver (cleaned, joined) → gold (card contracts) "
                           "+ metric views"]], ["Setting", "Value"]), ""]
    if not (plan.get("catalog") and plan.get("schema")):
        L += ["> ⚠️ Target catalog/schema not set for this project yet. Set them in the console "
              "(Projects) or replace the `<catalog>.<schema>` placeholders.", ""]
    xp = pkg.get("extract")
    strat = {d["id"]: d for d in (xp or {}).get("datasets", [])}
    L += ["## 2. Ingestion", "",
          _tbl([[d["name"], d["source_system"],
                 "Extract from Domo (see §2b)" if strat.get(d["id"], {}).get("strategy") == "extract"
                 else _ingest(d["source_system"]),
                 f"`{cat}.{sch}.{'brz_domo_' if strat.get(d['id'], {}).get('strategy') == 'extract' else 'brz_'}{_snake(d['name'])}`"]
                for d in p["datasets"] if d["role"] == "source"],
               ["Source", "System", "Databricks path", "Bronze table"]), ""]
    if xp:
        sm = xp["summary"]
        L += ["### 2b. Getting data out of Domo", "",
              f"Landing: **{xp['landing']}**. {sm['extract']} to extract, {sm['baseline']} parity "
              f"baseline(s), {sm['reingest']} re-ingested from source, {sm['rebuild']} rebuilt by the "
              "pipeline. The `extract/` folder has the runner (`domo_extract.py`), the bronze pipeline "
              "(`bronze_domo.sql`), a bundle job (`domo_extract.job.yml`), `reconcile.sql`, and a README "
              "with the S3 / ADLS options and prerequisites.", "",
              "- **volume** (any cloud): the job pages rows out with Domo's Query API into a UC volume.",
              "- **s3_export** (AWS): Domo writes to S3 itself using short-lived, path-scoped credentials "
              "vended by Unity Catalog for an external location.",
              "- **domo_writeback** (Azure): Domo's ADLS Gen2 writeback connector writes to a container "
              "behind a UC external location; the pipeline only reads.", ""]
    L += ["## 3. Build order", "",
          "Flows are listed upstream first; each becomes one Lakeflow Declarative Pipeline "
          "(or one pipeline per project, if preferred).", ""]
    for i, f in enumerate(p["flows"], 1):
        L += [f"{i}. **{f['name']}** ({f['type']}, {f['actions']} steps) — reads "
              + ", ".join(ds.get(x, {"name": x})["name"] for x in f["inputs"])
              + " → writes " + ", ".join(ds.get(x, {"name": x})["name"] for x in f["outputs"])]
    L += [""]
    L += ["## 4. Lineage", "", "```mermaid", "flowchart LR"]
    for e in p["edges"]:
        L.append(f"  {_node(e['from'], p, ds)} --> {_node(e['to'], p, ds)}")
    L += ["```", ""]
    L += ["## 5. Transformations (draft code)", ""]
    for f in p["flows"]:
        d = drafts.get(f["id"])
        L += [f"### {f['name']}", ""]
        if not d:
            L += ["No exportable transform logic in the snapshot. Export the Magic ETL JSON from "
                  "Domo (or upload it in the console) and re-generate this package.", ""]
            continue
        gate = (d.get("reconciliation") or {}).get("gate", "?")
        L += [f"Reconcile gate on the draft: **{gate}**"
              + (" — SQL DataFlow, review required." if f["type"] == "SQL" else ""), ""]
        for layer in ("bronze", "silver", "gold"):
            sql = (d.get("sql") or {}).get(layer)
            if sql:
                L += [f"**{layer.title()}**", "", "```sql", sql.strip(), "```", ""]
    L += ["## 6. Semantic layer", "",
          f"Create one UC metric view per gold contract in `{cat}.{sch}` with the Beast Mode "
          "metrics from REQUIREMENTS §2. Draft:", ""]
    for d in drafts.values():
        sem = ((d or {}).get("sql") or {}).get("gold_semantic_metrics")
        if sem:
            L += ["```sql", sem.strip(), "```", ""]
    L += ["## 7. Orchestration", "",
          "One Databricks Workflow for the project: a task per pipeline in the build order above "
          "(`depends_on` the upstream task), scheduled at the tightest Domo cadence in "
          "REQUIREMENTS §5.", ""]
    L += ["## 8. Consumption", "",
          f"- **AI/BI dashboard** `{p['name']}`: one page, one widget per card in REQUIREMENTS §2, "
          "reading the metric views.",
          f"- **Genie space** over the gold tables + metric views, with sample questions drawn "
          "from the card titles.",
          "- **Or repoint first:** point the Domo cards at the gold views (schema parity makes "
          "this transparent), then rebuild in AI/BI when ready.", ""]
    L += ["## 9. Open items", ""]
    items = list(p["gaps"])
    items += [f"Review SQL DataFlow `{f['name']}` line by line." for f in p["flows"] if f["type"] == "SQL"]
    items += [f"`{f['name']}` writes back to Domo: re-platform the input form on Databricks Apps + "
              "Lakebase." for f in p["flows"] if f["writeback"]]
    L += [f"- {x}" for x in items] or ["- None identified."]
    L += [""]
    return "\n".join(L)


def render_prompt(pkg: Dict[str, Any], folder: str) -> str:
    p, plan = pkg["project"], pkg["plan"]
    return "\n".join([
        f"# Genie Code prompt — {p['name']}", "",
        "Paste this into Genie Code (Agent mode) in the workspace:", "",
        "```text",
        f"Read REQUIREMENTS.md, DESIGN.md and project.json in {folder}.",
        f"Build the Databricks version of the Domo dashboard \"{p['name']}\" in "
        f"{plan.get('catalog') or '<catalog>'}.{plan.get('schema') or '<schema>'}:",
        "1. Create the ingestion for every source in DESIGN §2. For data that only lives in Domo,",
        "   deploy extract/domo_extract.job.yml (DESIGN §2b) and run it; check extract/reconcile.sql.",
        "2. Create a Lakeflow Declarative Pipeline per flow in DESIGN §3, starting from the draft",
        "   code in DESIGN §5; complete anything marked for review.",
        "3. Create the metric views in DESIGN §6 with the Beast Mode definitions.",
        "4. Create the Workflow in DESIGN §7 and the AI/BI dashboard + Genie space in DESIGN §8.",
        "5. Check every acceptance criterion in REQUIREMENTS §6 and report the results.",
        "Ask before dropping or overwriting any existing table.",
        "```", ""])


_INGEST = [("salesforce", "Lakeflow Connect (Salesforce)"), ("servicenow", "Lakeflow Connect (ServiceNow)"),
           ("workday", "Lakeflow Connect (Workday)"), ("sql server", "Lakeflow Connect (SQL Server CDC)"),
           ("oracle", "Lakeflow Connect (Oracle CDC) or federation"), ("sap", "SAP BDC / partner connector"),
           ("snowflake", "Lakehouse Federation (Snowflake)"), ("s3", "Auto Loader"),
           ("sftp", "Auto Loader (landing volume)"), ("excel", "Auto Loader on a volume, or a Databricks App form"),
           ("sheets", "Auto Loader on exported files, or a Databricks App form"),
           ("writeback", "Databricks Apps + Lakebase"), ("form", "Databricks Apps + Lakebase"),
           ("derived", "Built in-pipeline (no external ingestion)")]


def _ingest(system: str) -> str:
    s = (system or "").lower()
    return next((v for k, v in _INGEST if k in s), "Confirm: Lakeflow Connect, federation or Auto Loader")


def _snake(s: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "_", str(s).lower()).strip("_")[:50] or "dataset"


def _node(ref: str, p: Dict[str, Any], ds: Dict[str, Any]) -> str:
    kind, _, oid = ref.partition(":")
    key = f"{kind}_{_snake(oid)}"
    if kind == "dataset":
        label = ds.get(oid, {"name": oid})["name"]
        return f'{key}[("{_esc(label)}")]'
    if kind == "flow":
        label = next((f["name"] for f in p["flows"] if f["id"] == oid), oid)
        return f'{key}[["{_esc(label)}"]]'
    label = next((c["title"] for c in p["cards"] if c["id"] == oid), oid)
    return f'{key}("{_esc(label)}")'


def _code(s: Any) -> str:
    """Inline code that survives backticks inside Domo / Spark expressions."""
    s = str(s or "").replace("\n", " ")
    return f"`` {s} ``" if s else "—"


def _esc(s: Any) -> str:
    return str(s).replace('"', "'")


# --------------------------------------------------------------------------- #
# Write + publish
# --------------------------------------------------------------------------- #
def render_files(pkg: Dict[str, Any], folder: str) -> Dict[str, str]:
    files = {"REQUIREMENTS.md": render_requirements(pkg),
             "DESIGN.md": render_design(pkg),
             "GENIE_CODE_PROMPT.md": render_prompt(pkg, folder),
             "project.json": json.dumps(pkg, indent=2, default=str)}
    if pkg.get("extract"):
        from . import extract as extmod
        files.update(extmod.render(pkg["extract"]))
    return files


def write_local(files: Dict[str, str], out_dir: str) -> List[str]:
    os.makedirs(out_dir, exist_ok=True)
    paths = []
    for name, body in files.items():
        path = os.path.join(out_dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        paths.append(path)
    return paths


def publish_to_workspace(files: Dict[str, str], folder: str,
                         profile: Optional[str] = None) -> Dict[str, Any]:
    """Upload the package to a workspace folder (overwrites). In an App this
    runs as the App's service principal; locally as the CLI profile."""
    try:
        from databricks.sdk import WorkspaceClient
        from databricks.sdk.service.workspace import ImportFormat
        w = WorkspaceClient(profile=profile) if profile else WorkspaceClient()
        w.workspace.mkdirs(folder)
        for sub in sorted({os.path.dirname(n) for n in files if "/" in n}):
            w.workspace.mkdirs(f"{folder}/{sub}")
        for name, body in files.items():
            w.workspace.upload(f"{folder}/{name}", io.BytesIO(body.encode("utf-8")),
                               format=ImportFormat.AUTO, overwrite=True)
        host = (w.config.host or "").rstrip("/")
        return {"published": True, "folder": folder,
                "url": f"{host}/#workspace{folder.replace('/Workspace', '', 1)}" if host else None}
    except Exception as e:  # noqa: BLE001
        return {"published": False, "folder": folder, "error": f"{type(e).__name__}: {e}"}


def generate(provider, project_id: str, workspace_root: str = "",
             publish: bool = True, profile: Optional[str] = None,
             local_root: Optional[str] = None) -> Dict[str, Any]:
    """Build, write and (optionally) publish one project's intake package,
    and record the path + status on the project plan."""
    project = projmod.get_project(provider, project_id)
    if not project:
        return {"error": f"Unknown project '{project_id}'."}
    plan = project.pop("plan")
    root = (workspace_root or DEFAULT_WORKSPACE_ROOT).rstrip("/")
    folder = f"{root}/{project_id}"
    pkg = build_package(project, plan, provider=provider)
    files = render_files(pkg, folder)
    from .runtime import is_app
    base = local_root or os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), "generated", "intake")
    local = write_local(files, os.path.join(base, project_id))
    result: Dict[str, Any] = {"project_id": project_id, "files": list(files),
                              "local_paths": local, "folder": folder}
    if publish:
        result["workspace"] = publish_to_workspace(files, folder, profile=None if is_app() else profile)
    ok = (not publish) or result["workspace"].get("published")
    projmod.save_plan(project_id, intake_path=folder if ok else "",
                      status="intake ready" if plan["status"] == "not started" and ok else plan["status"])
    return result
