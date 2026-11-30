# Design — Databricks Domo Migration Accelerator

Status as of 2026-11-30. Requirements are in [TOOL_REQUIREMENTS.md](./TOOL_REQUIREMENTS.md)
(IDs like FR-S4 are referenced below). Written for people and for coding agents:
section 10 lists concrete questions to analyze.

---

## 1. Architecture at a glance

```
                 ┌──────────────────────── Databricks workspace ────────────────────────┐
  Domo tenant    │                                                                       │
 ┌────────────┐  │  ┌────────────────────┐   snapshot + decisions   ┌─────────────────┐  │
 │ public API │◄─┼──┤ Console App        ├─────────────────────────►│ Lakebase        │  │
 │ instance   │  │  │ FastAPI + wizard   │◄─────────────────────────┤ pseudo_domo_*   │  │
 │ API        │  │  │ provider = live    │                          │ tables (JSONB)  │  │
 └────────────┘  │  └─────────┬──────────┘                          └────────▲────────┘  │
                 │            │ Create: bundle / PR                          │ read      │
                 │            ▼                                              │           │
                 │  Lakeflow pipelines · metric views ·          ┌───────────┴────────┐  │
                 │  AI/BI · Genie · Workflows                    │ MCP App            │  │
                 │                                               │ provider = snapshot│  │
                 │                                               └───────────▲────────┘  │
                 └───────────────────────────────────────────────────────────┼──────────┘
                                                                              │ MCP (HTTP)
                                                           Genie Code / Claude Code / Cursor
```

One Python package (`pseudo_domo_mcp`), three layers over one engine:

| Layer | Path | Role |
|---|---|---|
| Core | `core/` | Pure logic: inventory, governance, scoring, dedup, rationalize, estimate, orchestration, mapping, SDP/bundle generation, store, snapshot. |
| Tools | `tools/` | Thin MCP-tool wrappers over core (registered by `server.py`). |
| Web | `webapp/` | FastAPI REST + zero-build HTML/JS wizard; every endpoint wraps the same core/tool function. |
| Providers | `providers/` | Read contract over a Domo tenant: `FixtureProvider`, `LiveProvider`, `SnapshotProvider`. |
| Transpiler | `transpiler/` | ingest → parse → beastmode → emit → repoint → reconcile (the "6 agents"). |

## 2. Provider abstraction

`providers/base.py::DomoProvider` is the only way anything reads Domo:
`list_datasets`, `list_dataflows`, `list_cards`, `list_pages`,
`get_lineage_triplet`, plus optional `activity_log`, `dataflow_executions`,
`test_connection`, `triplet_dir`. `core/domo_client.get_provider()` picks one
from `PSEUDO_DOMO_PROVIDER` (process singleton):

| Mode | Class | Reads from | Used by |
|---|---|---|---|
| `fixture` | `FixtureProvider` | `fixtures/` sample tenant ("Northwind Manufacturing") | local demo, tests |
| `live` | `LiveProvider` | Domo public API (`api.domo.com`, OAuth) + instance API (`<instance>.domo.com`, developer token) | console in a customer workspace |
| `snapshot` | `SnapshotProvider` | latest snapshot in the state store | MCP app; anything that shouldn't call Domo |

A **triplet** is what the transpiler needs per migratable flow:
`{dataflow (Magic ETL DAG or SQL), schema (output DataSet columns), card (Beast Modes)}`.
Uploaded flows get synthetic `upload_*` lineage ids.

## 3. State store

`core/store.py::StateStore` — `append / put / get / delete / list` over named
collections. Two backends with the same interface:

* `LocalStore` — `.pseudo_domo_state.json` (local runs).
* `LakebaseStore` — one Postgres table per collection, `pseudo_domo_<collection>
  (key TEXT PK, record JSONB, ts TIMESTAMPTZ)`, created on first use. Auth: the
  SDK mints a short-lived database credential (user U2M locally, the App's
  service principal in an App); the connection is recycled before the token
  expires and serialized with a lock. Any failure degrades to `LocalStore` (NFR-3).

| Collection | Key | Written by | Contents |
|---|---|---|---|
| `snapshots` | snapshot id | console full scan (`core/snapshot.py`) | raw Domo output — see §4 |
| `snapshot_index` | `latest` | same | pointer + counts + `complete`/`partial` |
| `uploads` | `upload_*` id | Upload JSON | `{meta, flow, schema, card}` |
| `rationalizations` | asset id | Rationalize | disposition, target surface, wave, rationale, who/when |
| `filter_sets` | id | Save as wave | saved filter criteria |
| `mappings` | lineage id | Map step | industry-model table + accepted column mapping |
| `asset_status` | lineage id | Create | `built` / `deployed` |
| `bundles` | (append) | Create | bundle registry: pipeline, target, language, deployed |
| `scans` | (append) | full scan | timestamp + counts by type (history view) |
| `config` | `current` | Config panel (App only) | non-secret settings |

## 4. Snapshot: the stored Domo output (FR-S2)

**Why.** Before this change the live connector held Domo responses only in
process memory: they vanished on restart, every session re-called Domo, and the
MCP app had to hold its own credentials and couldn't see the console's work.

**Capture** (`core/snapshot.capture`): reads every family from the active
provider — datasets, dataflows, cards, pages, activity log, run history per
dataflow, and the triplet for every dataflow that has one. Each call is wrapped:
a failure is recorded in `errors` / `triplet_errors` and the rest still saves,
so a tenant without a developer token still yields a census + usage snapshot.

**When.** `/api/inventory` with no filter (the Connect & Scan and Re-scan path)
starts a capture on a daemon thread after returning the inventory, so the scan
never waits on per-flow triplet reads. One capture per process at a time. A
console already in snapshot mode doesn't re-save.

**Shape** (`snapshots[<id>]`):

```json
{
  "snapshot_id": "snap_20261130T190000Z_ab12cd",
  "taken_at": "2026-11-30T19:00:00+00:00",
  "source": "live",              // provider mode it was read from
  "instance": "acme",
  "counts": {"datasets": 0, "dataflows": 0, "cards": 0, "pages": 0,
             "activity_events": 0, "triplets": 0},
  "datasets": [], "dataflows": [], "cards": [], "pages": [],
  "activity": [],
  "executions": {"<dataflow_id>": []},
  "triplets": {"<lineage_id>": {"dataflow": {}, "schema": {}, "card": {}}},
  "triplet_errors": {"<lineage_id>": "HTTPError: 403"},
  "errors": {"cards": "..."}
}
```

**Replay** (`providers/snapshot_provider.py`): serves every provider call from
the latest snapshot, re-checking the index at most every 30 s so a long-running
MCP process picks up a new scan without a restart. Uploaded triplets are
resolved from the `uploads` collection. With no snapshot it returns empty
families and `test_connection` fails with a hint; it **never** falls back to
sample data (NFR-4).

**Controls.** `PSEUDO_DOMO_SNAPSHOT_TRIPLETS=0` skips triplet capture (census +
usage only) for very large tenants.

## 5. MCP server (FR-S4, FR-S5)

`server.py` registers every `tools/*` function (each run off the event loop via
`asyncio.to_thread`). Transports: stdio (local) or streamable HTTP (App; name
must start with `mcp-` for Genie Code discovery).

In an App the MCP server runs with:

```
PSEUDO_DOMO_PROVIDER=snapshot
PSEUDO_DOMO_STORE_BACKEND=lakebase
PSEUDO_DOMO_LAKEBASE_INSTANCE=<the console's instance>
```

so all 22 tools — assess, rationalize, plan, map, transpile, generate — operate
on the customer's stored estate and decisions. Record-specific tools:

| Tool | Purpose |
|---|---|
| `snapshot_status` | Which snapshot is loaded, when, from which source, complete/partial. Call first. |
| `snapshot_refresh` | Re-capture (only when the process reads Domo directly). |
| `migration_record(asset_id)` | Disposition, wave, mapping, status and bundles for one asset, or the estate rollup. |

Writes from MCP tools (e.g. `rationalize_asset`) land in the same tables, so the
console sees decisions made from Genie Code and vice versa.

## 6. Console flow

Configure → Connect (Test connection / Upload / Connect & Scan) → Discover →
Rationalize → Model → Plan → Build & Deploy (Analyze → Map → Draft → Create).
The frontend is static (`webapp/static`), no build step; light/dark theme.

## 7. Build output

`core/bundle.py` writes a Declarative Automation Bundle per asset:
`src/pipeline/pipeline.{sql,py}` (gate-protected), `src/metric_views/*.sql`,
`src/dashboards/*.lvdash.json`, `src/genie/*.genie.yml`,
`resources/*.job.yml`, `src/ingestion/*`. Patterns track ai-dev-kit via a cached
manifest (`core/patterns.py`). `core/gitlink.py` optionally opens a PR.

## 8. Deployment

`databricks.yml` + `resources/` define the Lakebase instance and the console
App (env, secret resources, database resource, LLM endpoint). `deploy/deploy.sh`:

1. secret scope + Domo credentials (placeholders in demo mode),
2. `bundle deploy`,
3. federate the console SP as a `DATABRICKS_SUPERUSER` Lakebase role
   (`ensure_role`; a bundle database resource alone creates a non-federated role),
4. `bundle run console`,
5. `--with-mcp`: create/update `mcp-<console>` with **only** a database resource
   on the same instance, federate its SP (`ensure_role`), sync source, import an
   `app.yaml` with the snapshot env above, deploy. No Domo secrets.

Gotchas: pin `databricks-sdk` (a loose pin loses `w.database` and silently
drops to local storage); updating an App can drop its Lakebase grants (re-run
the script); Apps read only the root `app.yaml`, hence the import step.

## 9. Planned: Genie Code on the migration record (FR-S6..S9)

1. **Register the MCP app in Genie Code** and ship a short workflow prompt:
   `snapshot_status` → `migration_record` → pick the next asset in the wave →
   `transpile_lineage` / `generate_*` → write the bundle into the user's repo
   folder → `rationalize_asset` / status update.
2. **Expose the record in Unity Catalog** (Q1) so a Genie space and an AI/BI
   dashboard can answer estate questions without MCP.
3. **Validated status**: add data-level reconcile (FR-V6) and record it in
   `asset_status`.
4. **Snapshot diff** (FR-S9): compare two snapshot ids and report added /
   removed / changed flows.

## 10. Questions for analysis (agents start here)

1. **Snapshot size** — for a tenant with N dataflows, estimate the JSONB row
   size from `core/snapshot.capture`. At what N should it split per family
   (G3)? Propose the table layout.
2. **Concurrency** — two console replicas scan at once: what happens to
   `snapshot_index` and the `uploads` cache (G4)? Is a per-row `ts` check enough?
3. **Q1 design** — the cleanest way to get `pseudo_domo_*` JSONB into Unity
   Catalog for a Genie space (Lakebase synced tables vs. federation vs. a job
   that flattens to Delta). Sketch the flattened schema.
4. **Live connector risk** — review `providers/live_provider.py` against
   Domo's API reference: pagination limits, rate limits, retry/backoff, and the
   instance-plane endpoints (FR-C2/C3).
5. **Gaps vs. requirements** — walk REQUIREMENTS.md §4 and flag any ✅ row the
   code doesn't actually satisfy.
