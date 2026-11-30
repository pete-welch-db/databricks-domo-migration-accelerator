# Requirements — Databricks Domo Migration Accelerator

Status as of 2026-11-30. Companion docs: [TOOL_DESIGN.md](./TOOL_DESIGN.md) (how it's
built), [GUIDE.md](./GUIDE.md) (how to use it), [FAQ.md](./FAQ.md).

This document is written to be read by people **and** by coding agents (Genie
Code, Claude Code). Every requirement has an ID, a status, and acceptance
criteria, so an agent can check the code against it and propose the next change.

**Status legend:** ✅ Done · 🟡 Partial · 🔲 Planned · ❓ Open question

---

## 1. Purpose

Domo has no automated path to Databricks: Lakebridge covers SQL/ETL platforms
and Genie Code's BI import covers Power BI and Tableau. Field teams hand-build
Domo exits. The accelerator lets an SA, partner, or customer team:

1. **Assess** a Domo estate (inventory, governance, usage, complexity, value),
2. **Rationalize** it (decide what to retire / repoint / rebuild / elevate / consolidate),
3. **Convert** what's worth moving to Lakeflow, Unity Catalog and AI/BI, and
4. **Reconcile** the result against the Domo original before shipping.

## 2. Users

| User | Needs |
|---|---|
| **Solutions Architect / partner (operator)** | Run the assessment with a customer, produce a wave plan and estimate, convert a pilot. Uses the web console. |
| **Customer data engineering team** | Deploy into their own workspace, connect their Domo tenant, convert and deploy pipelines, open PRs into their repo. |
| **AI-assisted engineer** | Drive the same capabilities from Genie Code / Claude Code / Cursor over MCP, starting from the stored assessment. |
| **Account team / leadership** | Directional effort, consumption and savings numbers to frame the migration. |

## 3. Scope

**In scope:** Domo tenants reachable via Domo's public API (OAuth client
credentials) and instance API (developer token); AWS and Azure Databricks;
Magic ETL and SQL DataFlows; Beast Modes; cards, pages, connectors, writeback apps.

**Out of scope (today):** pixel-for-pixel card/dashboard visual conversion;
Domo Workbench/agent internals; Domo credit (consumption) data; GCP; a
supported SLA (the tool is beta and best effort).

---

## 4. Functional requirements

### 4.1 Connect

| ID | Requirement | Status | Acceptance criteria |
|---|---|---|---|
| FR-C1 | Run fully offline against a built-in sample tenant. | ✅ | `PSEUDO_DOMO_PROVIDER=fixture` (default) runs the whole flow with no network. |
| FR-C2 | Connect to a live tenant via the public API (OAuth client credentials). | 🟡 | Census, schemas, users and audit-log usage are read. Implemented against Domo's documented API; **not yet proven on a production tenant** (first pilot in progress). |
| FR-C3 | Read transform internals via the instance API (developer token). | 🟡 | Magic ETL DAG / SQL body, run history and Beast Modes are read when `DOMO_INSTANCE` + `DOMO_DEVELOPER_TOKEN` are set. Same validation caveat as FR-C2. |
| FR-C4 | Test each Domo endpoint once and report pass/fail per endpoint, without scanning. | ✅ | Connect → **Test connection**; `/api/connect/test`. |
| FR-C5 | Accept a manually uploaded Magic ETL JSON (plus optional schema and card) when the APIs are locked down. | ✅ | Upload on Connect or Build; schema inferred if not supplied. |
| FR-C6 | Secrets are never written to config or source. | ✅ | Client secret, developer token and git token come from env / App secret resources only. |

### 4.2 Assess

| ID | Requirement | Status | Acceptance criteria |
|---|---|---|---|
| FR-A1 | Typed inventory of connectors, Magic ETL, SQL DataFlows, DataSets, cards, Beast Modes and pages. | ✅ | `domo_inventory`, `/api/inventory`. |
| FR-A2 | Infer governed vs. shadow IT, with a confidence score and the signals behind the call. | ✅ | Rule-based (source type, writeback, owner shape, cadence); overridable. |
| FR-A3 | Score complexity (0-100), value band, effort (1-5) and usage per asset. | ✅ | Usage is measured from the activity log + run history when available, else a labeled proxy (`is_proxy`). |
| FR-A4 | Rate each source system's ingestion path GREEN / AMBER / RED with a recommended pattern. | ✅ | `lakeflow_feasibility`. |
| FR-A5 | Detect duplicate dataflows (identical input dataset sets) and pick a canonical one. | ✅ | `core/dedup.py`. |
| FR-A6 | Pull Domo credit consumption per asset. | 🔲 | Not implemented; usage is views, distinct users and run history only. |

### 4.3 Rationalize and plan

| ID | Requirement | Status | Acceptance criteria |
|---|---|---|---|
| FR-R1 | Set a disposition (Retire · Repoint · Rebuild · Elevate · Consolidate) and target surface per asset, pre-filled from the assess signals. | ✅ | Per row or bulk; persisted to the store. |
| FR-R2 | Save a filter set as a migration-wave candidate. | ✅ | `save_filter_set` / `/api/filter-sets`. |
| FR-R3 | Build a value-driven wave plan that honors saved decisions. | ✅ | Retired assets excluded; auto heuristic when no decisions exist. |
| FR-R4 | Recover schedules and dataflow dependencies and map them to a Databricks Workflow. | ✅ | `orchestration_plan`; dependencies inferred from output→input links. |
| FR-R5 | Produce a directional future-state estimate (FTE-weeks, consumption size, savings). | ✅ | `estimate_migration`; savings only when current Domo spend is supplied. |
| FR-R6 | Draft-map Domo columns onto a Databricks Industry Data Model. | ✅ | `industry_model_map`; accepted mappings persisted. |

### 4.4 Convert and reconcile

| ID | Requirement | Status | Acceptance criteria |
|---|---|---|---|
| FR-V1 | Render a Magic ETL as a bronze → silver → gold DAG from the same parser that converts it. | ✅ | Build → Analyze. |
| FR-V2 | Transpile Magic ETL to Lakeflow Declarative Pipelines (SQL or Python). | ✅ | `transpile_lineage`. |
| FR-V3 | Transpile SQL DataFlows and route them to human review. | ✅ | Gate returns `NEEDS_REVIEW`, never auto-PASS. |
| FR-V4 | Fold Beast Modes into Unity Catalog metric views. | ✅ | Metric Views build target. |
| FR-V5 | Reconcile gate: gold schema matches the Domo DataSet and every Beast Mode is accounted for. | ✅ | PASS / NEEDS_REVIEW; pipeline target is gate-protected. |
| FR-V6 | Data-level reconciliation (row counts, aggregates) against Domo output. | 🔲 | Not implemented; schema parity only. |
| FR-V7 | Selectable build targets written to a Declarative Automation Bundle: pipeline, metric views, AI/BI dashboard, Genie space, Workflow, UC ingestion. | ✅ | Non-pipeline targets are scaffolds to review. |
| FR-V8 | Per-asset catalog / schema / language overrides. | ✅ | Create step. |
| FR-V9 | Optionally open a PR with the bundle in GitHub or Azure DevOps. | ✅ | `git_provider` + `GIT_TOKEN`. |
| FR-V10 | Deploy the bundle in place when a CLI profile is configured (local runs). | ✅ | In an App, Create writes the bundle / PR only (no CLI). |

### 4.5 Stored migration record and AI integration

| ID | Requirement | Status | Acceptance criteria |
|---|---|---|---|
| FR-S1 | Persist human decisions (dispositions, waves, mappings, asset status, bundle registry, config) to Lakebase in an App. | ✅ | `pseudo_domo_*` tables; local JSON when not in an App. |
| FR-S2 | **Persist the raw Domo API output of every full scan to Lakebase as a snapshot** (census, activity log, run history, transform triplets), so it outlives the process and doesn't require re-calling Domo. | ✅ *(branch `feat/lakebase-snapshot-mcp`)* | A full console scan writes `snapshots[<id>]` and points `snapshot_index["latest"]` at it; a partial read is saved with its errors. |
| FR-S3 | Persist uploaded Magic ETL triplets to the store (App disk is ephemeral). | ✅ *(branch)* | Uploads survive a restart; disk is rebuilt from the store on demand. |
| FR-S4 | **The MCP server reads the same Lakebase record as the console** (snapshot + decisions) and needs no Domo credentials. | ✅ *(branch)* | MCP app runs `PSEUDO_DOMO_PROVIDER=snapshot`, `STORE_BACKEND=lakebase`, same instance; `deploy.sh --with-mcp` wires the resource + role. |
| FR-S5 | MCP tools expose the record to agents: snapshot status and per-asset / rolled-up decisions and progress. | ✅ *(branch)* | `snapshot_status`, `snapshot_refresh`, `migration_record`. |
| FR-S6 | Genie Code converts and refines pipelines in the workspace with full Domo context from the record. | 🔲 | Needs the MCP app registered in Genie Code + a guided workflow (see DESIGN §9). |
| FR-S7 | Natural-language questions over the estate ("what's left in wave 2?"). | 🟡 | `migration_record` answers rollups via MCP; a Genie space over the record (Lakebase → UC) is planned. |
| FR-S8 | Track each asset through converted → deployed → validated. | 🟡 | `asset_status` records built/deployed; "validated" needs FR-V6. |
| FR-S9 | Keep snapshot history and diff two scans (what changed in Domo since last scan). | 🔲 | Snapshots are kept by id; no diff yet. |

### 4.6 Deployment and operations

| ID | Requirement | Status | Acceptance criteria |
|---|---|---|---|
| FR-D1 | One-command deploy as a Databricks App + Lakebase on AWS and Azure. | ✅ | `deploy/deploy.sh -p <profile> [--live --instance <sub>] [--with-mcp]`, idempotent. |
| FR-D2 | Same codebase runs locally and as an App. | ✅ | `core/runtime.py` switches seams on `DATABRICKS_APP_NAME`. |
| FR-D3 | Optional LLM augmentation via a serving endpoint, never required. | ✅ | Deterministic result is always available. |

---

### 4.7 Projects, intake docs and simpler Domo auth (2026-11-30)

| ID | Requirement | Status | Acceptance criteria |
|---|---|---|---|
| FR-P1 | Group the estate into one project per Domo page with its full upstream lineage (cards → DataSets → flows → sources → connectors), shared assets and gaps. | ✅ | `core/projects.py`; Projects step; `list_projects` / `get_project`. |
| FR-P2 | Per-project plan: target catalog/schema (no global default), language, wave, build mode, status. | ✅ | `projects` collection; Create requires a target. |
| FR-P3 | Per-project intake package for Genie Code (REQUIREMENTS.md, DESIGN.md, project.json, prompt) published to a workspace folder. | ✅ | `core/intake.py`; `generate_intake_docs`; Projects → Publish. |
| FR-P4 | Two build paths: build here (transpiler + optional LLM) or hand off to Genie Code. | ✅ | Projects step build-mode toggle. |
| FR-C7 | Connect with the instance name + one access token, entered in the console; no OAuth client, CLI or redeploy. | 🟡 | Token mode on documented Product APIs; tested against simulated responses, **not yet on a real tenant**. |
| FR-D4 | Persistence is not user-configurable in an App (the bundle provisions Lakebase). | ✅ | Removed from Config. |
| FR-D5 | Realistic seeded demo tenant. | ✅ | `pseudo_domo_mcp/demo/`; `PSEUDO_DOMO_PROVIDER=demo`. |
| FR-X1 | Classify each project DataSet: extract (Domo-only) / baseline / reingest / rebuild, overridable. | ✅ | `core/extract.py`; `plan_data_extraction`. |
| FR-X2 | Generate an extraction job per project that lands Domo data in a UC volume (any cloud), S3 (Domo export with UC-vended temp creds) or reads Domo's ADLS writeback; bronze Auto Loader tables cast to the Domo schema; row-count reconcile. | 🟡 | `extract/` in the intake package; bundle validates; runner tested on simulated Domo responses, **not on a real tenant**. |

## 5. Non-functional requirements

| ID | Requirement | Status |
|---|---|---|
| NFR-1 | **Explainable:** every score and governance call is rule-based and shows its signals. | ✅ |
| NFR-2 | **Customer-agnostic and open-source clean:** no customer data, names or internal references in the repo. | ✅ |
| NFR-3 | **Never blocks on persistence:** a store failure degrades to local and the scan still completes. | ✅ |
| NFR-4 | **No sample data mistaken for real data:** snapshot mode never falls back to fixtures; `snapshot_status` says which source the record came from. | ✅ *(branch)* |
| NFR-5 | **Least privilege:** the MCP app holds no Domo credentials; secrets only via App secret resources. | ✅ *(branch)* |
| NFR-6 | **Scale:** a scan of a large tenant (thousands of dataflows) completes, and triplet capture can be disabled (`PSEUDO_DOMO_SNAPSHOT_TRIPLETS=0`). | 🟡 Untested at that size; snapshot is one JSONB row. |
| NFR-7 | **Tests run offline** (`pytest -q`). | ✅ 65 tests. |

---

## 6. Known gaps and open questions

| # | Item | Notes |
|---|---|---|
| G1 | Live connector unproven on a real tenant | Highest risk. Use Test connection, then JSON upload as fallback. |
| G2 | Credits not pulled | Don't promise per-asset Domo cost. |
| G3 | Snapshot size | One JSONB row per scan; split per family if a tenant exceeds tens of MB. |
| G4 | Concurrent scans | One capture per process at a time; two console replicas can each capture (last write wins on the index). |
| G5 | Data-level reconcile | Schema parity only (FR-V6). |
| ❓ Q1 | Should the record also land in **Unity Catalog** (Delta via Lakebase sync / federation) so Genie spaces and dashboards can query it? | Enables FR-S7 without MCP. |
| ❓ Q2 | Should the console itself run in snapshot mode after the first scan (fewer Domo calls, consistent reads)? | Today the console stays live. |
| ❓ Q3 | Retention: how many snapshots to keep? | Currently unbounded. |
