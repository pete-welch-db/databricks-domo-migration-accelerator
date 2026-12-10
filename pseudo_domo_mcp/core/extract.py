"""extract — get the DATA out of Domo, per project.

Most Domo DataSets are copies of a real source system; those should be
re-ingested from the source (Lakeflow Connect / Auto Loader / federation), not
exported from Domo. What has to come out of Domo itself:

  extract   Domo-only data: Excel / Workbench / Google Sheets uploads, webform
            and writeback DataSets, and Domo-derived DataSets with no producing
            flow in the snapshot (DataSet Views / DataFusions / manual).
  baseline  Domo's output DataSets that cards read — landed once so the rebuilt
            gold tables can be checked for row and metric parity.
  reingest  a source DataSet with a real upstream system: ingest from there.
  rebuild   produced by a flow in the project: the migrated pipeline rebuilds it.

Each project gets a strategy per DataSet (overridable in its plan) and a
generated extraction package under `extract/` in the intake folder:

  datasets.json        what to land, with Domo schema + row counts
  domo_extract.py      standalone runner (the job's Python task)
  bronze_domo.sql      Lakeflow pipeline: Auto Loader streaming tables over the
                       landed files, cast to the Domo schema
  reconcile.sql        row-count parity: bronze/gold vs the Domo baseline
  domo_extract.job.yml a bundle job: land → bronze pipeline
  databricks.yml       so `databricks bundle deploy` works from the folder
  README.md            landing options and prerequisites (volume, S3, ADLS)

Landing options: `volume` (any cloud: S3/ADLS/GCS behind a UC volume),
`s3_export` (AWS: Domo writes to S3 with UC-vended temporary credentials), or
`domo_writeback` (Azure: a Domo admin points Domo's ADLS Gen2 writeback
connector at a UC external location; we only read).
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

LANDINGS = ("volume", "s3_export", "domo_writeback")
STRATEGIES = ("extract", "baseline", "reingest", "rebuild", "skip")

_DOMO_ONLY = ("excel", "workbench", "upload", "sheets", "webform", "form", "writeback",
              "manual", "domo (derived)", "domo app")
_TYPES = {"STRING": "STRING", "LONG": "BIGINT", "DOUBLE": "DOUBLE", "DECIMAL": "DECIMAL(38,6)",
          "DATE": "DATE", "DATETIME": "TIMESTAMP"}


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(s).lower()).strip("_")[:60] or "dataset"


def _domo_only(system: str) -> bool:
    s = (system or "").lower()
    return any(k in s for k in _DOMO_ONLY)


def classify(project: Dict[str, Any], overrides: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """Strategy per DataSet in the project, with the reason."""
    overrides = overrides or {}
    out = []
    for d in project["datasets"]:
        # No producing flow = a source, even when a card reads it directly
        # (e.g. an Excel upload bound straight to a card).
        if d["role"] == "source" or not d.get("produced_by"):
            if _domo_only(d["source_system"]):
                strat, why = "extract", f"{d['source_system']}: the data only lives in Domo"
            else:
                strat, why = "reingest", f"re-ingest from {d['source_system']} (Domo holds a copy)"
        elif d["role"] == "card":
            strat, why = "baseline", "card-facing output: land once for row/metric parity"
        else:
            strat, why = "rebuild", "produced by a flow in this project"
        if d["id"] in overrides and overrides[d["id"]] in STRATEGIES:
            strat, why = overrides[d["id"]], "set in the project plan"
        out.append({"id": d["id"], "name": d["name"], "slug": _slug(d["name"]),
                    "role": d["role"], "source_system": d["source_system"],
                    "rows": d.get("rows"), "shared": d.get("shared", False),
                    "strategy": strat, "reason": why})
    return out


def summary(classified: List[Dict[str, Any]]) -> Dict[str, int]:
    s = {k: 0 for k in STRATEGIES}
    for d in classified:
        s[d["strategy"]] += 1
    return s


def _columns(provider, dataset_id: str, project: Dict[str, Any]) -> List[Dict[str, str]]:
    """Domo schema for a DataSet: the census entry, else the flow triplet."""
    for ds in provider.list_datasets():
        if ds["id"] == dataset_id:
            cols = ((ds.get("schema") or {}).get("columns")) or []
            if cols:
                return [{"name": c["name"], "type": c.get("type", "STRING")} for c in cols]
    for f in project["flows"]:
        if dataset_id in f["outputs"] and f.get("lineage_id"):
            trip = provider.get_lineage_triplet(f["lineage_id"]) or {}
            cols = ((trip.get("schema") or {}).get("schema") or {}).get("columns") or []
            return [{"name": c["name"], "type": c.get("type", "STRING")} for c in cols]
    return []


def build_plan(provider, project: Dict[str, Any], plan: Dict[str, Any],
               instance: str = "", s3_root: str = "", aws_region: str = "") -> Dict[str, Any]:
    cat = plan.get("catalog") or "<catalog>"
    sch = plan.get("schema") or "<schema>"
    classified = classify(project, plan.get("extract_overrides") or {})
    for d in classified:
        if d["strategy"] in ("extract", "baseline"):
            d["columns"] = _columns(provider, d["id"], project)
    return {"project_id": project["project_id"], "project": project["name"],
            "instance": instance or "<domo-instance>",
            "landing": plan.get("landing") or "volume",
            "volume_root": f"/Volumes/{cat}/{sch}/domo_landing",
            "s3_root": s3_root, "aws_region": aws_region,
            "catalog": cat, "schema": sch,
            "summary": summary(classified), "datasets": classified}


# --------------------------------------------------------------------------- #
# Artifacts
# --------------------------------------------------------------------------- #
def _bronze_sql(xp: Dict[str, Any]) -> str:
    cat, sch = xp["catalog"], xp["schema"]
    L = ["-- Lakeflow Declarative Pipeline: bronze tables over the Domo extract.",
         f"-- Project: {xp['project']}. Generated by the Domo Migration Accelerator.",
         "-- Each table streams the landed files with Auto Loader and casts to the",
         "-- Domo schema recorded in the migration snapshot.", ""]
    for d in xp["datasets"]:
        if d["strategy"] not in ("extract", "baseline"):
            continue
        prefix = "brz_domo" if d["strategy"] == "extract" else "baseline_domo"
        sub = "extract" if d["strategy"] == "extract" else "baseline"
        if xp["landing"] == "s3_export":
            src, fmt = f"{xp['s3_root'].rstrip('/') or 's3://<bucket>/<prefix>'}/{d['slug']}/", "csv"
        elif xp["landing"] == "domo_writeback":
            src, fmt = f"<abfss://container@account.dfs.core.windows.net/domo>/{d['slug']}/", "csv"
        else:
            src, fmt = f"{xp['volume_root']}/{sub}/{d['slug']}/", "json"
        cols = d.get("columns") or []
        casts = ",\n  ".join(f"CAST(`{c['name']}` AS {_TYPES.get(str(c['type']).upper(), 'STRING')}) AS `{c['name']}`"
                             for c in cols) or "*"
        opts = f"format => '{fmt}'" + (", header => true" if fmt == "csv" else "") + \
               (", pathGlobFilter => 'part-*.json'" if fmt == "json" else "") + \
               ", schemaEvolutionMode => 'rescue'"
        L += [f"-- {d['name']} ({d['strategy']}: {d['reason']}; Domo rows: {d.get('rows')})",
              f"CREATE OR REFRESH STREAMING TABLE {prefix}_{d['slug']}",
              f"  COMMENT 'Landed from Domo DataSet {d['id']} ({d['name']}).'",
              f"AS SELECT\n  {casts},\n  _rescued_data,  -- values that didn't fit the Domo schema\n"
              f"  _metadata.file_path AS _domo_source_file",
              f"FROM STREAM read_files('{src}', {opts});", ""]
    return "\n".join(L)


def _reconcile_sql(xp: Dict[str, Any]) -> str:
    rows = []
    for d in xp["datasets"]:
        if d["strategy"] in ("extract", "baseline"):
            tbl = f"{xp['catalog']}.{xp['schema']}.{'brz_domo' if d['strategy'] == 'extract' else 'baseline_domo'}_{d['slug']}"
            rows.append(f"  SELECT '{d['name'].replace(chr(39), '')}' AS dataset, '{d['strategy']}' AS kind, "
                        f"{d.get('rows') if d.get('rows') is not None else 'NULL'} AS domo_rows, "
                        f"(SELECT COUNT(*) FROM {tbl}) AS landed_rows")
    if not rows:
        return "-- Nothing to extract for this project.\n"
    return ("-- Row-count parity: landed Domo data vs Domo's own row counts (from the snapshot).\n"
            "-- For baselines, also compare against the rebuilt gold table once it exists.\n"
            "WITH counts AS (\n" + "\n  UNION ALL\n".join(rows) + "\n)\n"
            "SELECT *, landed_rows = domo_rows AS row_match FROM counts ORDER BY row_match, dataset;\n")


def _job_yml(xp: Dict[str, Any]) -> str:
    key = re.sub(r"[^a-z0-9_]", "_", xp["project_id"])[:40]
    return f"""# Bundle resource: land the project's Domo data, then build bronze.
resources:
  pipelines:
    {key}_domo_bronze:
      name: "domo-bronze-{xp['project_id']}"
      catalog: {xp['catalog']}
      schema: {xp['schema']}
      serverless: true
      libraries:
        - file:
            path: ./bronze_domo.sql
  jobs:
    {key}_domo_extract:
      name: "domo-extract-{xp['project_id']}"
      parameters:
        - {{name: landing, default: {xp['landing']}}}
        - {{name: volume_root, default: "{xp['volume_root']}"}}
        - {{name: s3_root, default: "{xp['s3_root']}"}}
        - {{name: aws_region, default: "{xp['aws_region']}"}}
        - {{name: secret_scope, default: domo-migration}}
        - {{name: secret_key, default: domo-developer-token}}
        - {{name: chunk_rows, default: "50000"}}
      tasks:
        - task_key: land
          notebook_task:
            notebook_path: ./domo_extract.py
        - task_key: bronze
          depends_on: [{{task_key: land}}]
          pipeline_task:
            pipeline_id: ${{resources.pipelines.{key}_domo_bronze.id}}
"""


def _readme(xp: Dict[str, Any]) -> str:
    s = xp["summary"]
    lines = [f"# Getting the data out of Domo: {xp['project']}", "",
             f"**{s['extract']}** DataSet(s) only exist in Domo and are extracted, **{s['baseline']}** "
             f"card-facing output(s) are landed as parity baselines, **{s['reingest']}** source(s) are "
             f"re-ingested from their real system, and **{s['rebuild']}** are rebuilt by the pipeline.", "",
             "| DataSet | Strategy | Why | Domo rows |", "|---|---|---|---|"]
    lines += [f"| {d['name']} | {d['strategy']} | {d['reason']} | {d.get('rows') if d.get('rows') is not None else '—'} |"
              for d in xp["datasets"]]
    lines += ["", "## Landing options", "",
              f"Current choice: **{xp['landing']}**.", "",
              "1. **`volume` (any cloud, default).** The job pages rows out of Domo with the Query API "
              "(`POST /api/query/v1/execute/export/{id}`, the same access token the console uses) and writes "
              f"JSON-lines files to `{xp['volume_root']}/extract|baseline/<dataset>/run=<ts>/`. Create the "
              "volume first (`CREATE VOLUME IF NOT EXISTS <catalog>.<schema>.domo_landing`). On Azure the "
              "volume's storage is ADLS.",
              "2. **`s3_export` (AWS, large tables).** Domo writes the DataSet to S3 itself "
              "(`POST /api/query/v1/export/{id}`). The job mints short-lived AWS credentials scoped to the "
              "landing path from Unity Catalog (`/api/2.0/unity-catalog/temporary-path-credentials`, "
              "`PATH_READ_WRITE`) and hands them to Domo, so no long-lived keys are shared. Needs: a UC "
              "external location on the bucket, `GRANT EXTERNAL USE LOCATION` to the job's identity, "
              "external data access enabled on the metastore, and the bucket in the **same region** as "
              "the Domo instance. Set `s3_root` and `aws_region`.",
              "3. **`domo_writeback` (Azure ADLS, Domo-side).** A Domo admin configures Domo's *Azure Data "
              "Lake Storage Gen2 writeback* connector to write each DataSet to a container behind a UC "
              "external location; the bronze pipeline only reads it. Alternative: Domo Cloud Amplifier "
              "can write Magic ETL outputs directly to Unity Catalog tables.", "",
              "## Prerequisites and caveats", "",
              "- **PDP:** Domo applies row-level permissions to exports. Use an admin / PDP-exempt user's "
              "access token, or the data will be silently partial. `reconcile.sql` catches row-count gaps.",
              "- **Types:** files are cast to the Domo schema in `bronze_domo.sql`; check DECIMAL precision.",
              "- **Volume:** the Query API is paged (`chunk_rows`, default 50,000); Domo rate-limits, and "
              "the runner retries 429/5xx with backoff.",
              "- **Repeat runs:** each run lands under a new `run=<ts>` folder; Auto Loader picks up only new "
              "files. For a one-time cutover, run once and then retire the Domo DataSet.", ""]
    return "\n".join(lines)


def render(xp: Dict[str, Any]) -> Dict[str, str]:
    here = os.path.dirname(os.path.abspath(__file__))
    runner = open(os.path.join(here, "generators", "templates", "domo_extract_runner.py.tmpl"),  # .tmpl: a .py with the notebook header syncs as a NOTEBOOK (extension dropped)
                  encoding="utf-8").read()
    payload = {k: v for k, v in xp.items() if k != "summary"}
    return {"extract/datasets.json": json.dumps(payload, indent=2, default=str),
            "extract/domo_extract.py": runner,
            "extract/bronze_domo.sql": _bronze_sql(xp),
            "extract/reconcile.sql": _reconcile_sql(xp),
            "extract/domo_extract.job.yml": _job_yml(xp),
            "extract/databricks.yml": _bundle_yml(xp),
            "extract/README.md": _readme(xp)}


def _bundle_yml(xp: Dict[str, Any]) -> str:
    return f"""# Deploy from this folder:  databricks bundle deploy -t dev  &&  databricks bundle run {re.sub(r'[^a-z0-9_]', '_', xp['project_id'])[:40]}_domo_extract -t dev
bundle:
  name: domo-extract-{xp['project_id']}
include:
  - domo_extract.job.yml
targets:
  dev:
    default: true
"""
