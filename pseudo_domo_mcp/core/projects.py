"""projects — group a Domo estate into migration projects by lineage.

A *project* is one Domo page (dashboard) plus everything it depends on:

    page → cards → the DataSets each card is bound to
         → the DataFlow (Magic ETL / SQL) that produces each DataSet
         → that flow's input DataSets → … recursively …
         → the source DataSets at the top, and the connectors behind them

Migrating project by project moves a dashboard together with all of its
dependencies. Assets used by more than one project are flagged `shared`, so
they migrate once (with the first project that needs them) and later projects
reuse them. What no page reaches is reported separately as `unassigned`.

The lineage graph is computed from the provider (live tenant, snapshot, or
demo), so it's exactly what the stored Domo snapshot in Lakebase says.
Per-project human decisions (target catalog/schema, language, wave, build
mode, status) live in the `projects` store collection.
"""

from __future__ import annotations

import datetime
import hashlib
import re
from collections import defaultdict
from typing import Any, Dict, List, Optional, Set

from . import store

BUILD_MODES = ("ui", "genie_code")          # build here (transpiler + LLM) | hand off
STATUSES = ("not started", "intake ready", "in progress", "built", "deployed", "validated")


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")[:60] or "project"


class Lineage:
    """Indexes over the estate, built once per call."""

    def __init__(self, provider):
        self.datasets = {d["id"]: d for d in provider.list_datasets()}
        self.flows = {f["id"]: f for f in provider.list_dataflows()}
        self.cards = {str(c["id"]): c for c in provider.list_cards()}
        self.pages = {str(p["id"]): p for p in provider.list_pages()}
        try:
            self.activity = provider.activity_log()
        except Exception:  # noqa: BLE001
            self.activity = []
        self.producer: Dict[str, List[str]] = defaultdict(list)   # dataset -> flows
        self.consumers: Dict[str, List[str]] = defaultdict(list)  # dataset -> flows
        for f in self.flows.values():
            for o in f.get("outputDatasetIds", []):
                self.producer[o].append(f["id"])
            for i in f.get("inputDatasetIds", []):
                self.consumers[i].append(f["id"])
        self.cards_on_dataset: Dict[str, List[str]] = defaultdict(list)
        for c in self.cards.values():
            for d in c.get("boundDatasetIds", []) or []:
                self.cards_on_dataset[d].append(str(c["id"]))
        self.views: Dict[str, int] = defaultdict(int)
        self.viewers: Dict[str, Set[str]] = defaultdict(set)
        for e in self.activity:
            oid = str(e.get("objectId") or "")
            if not oid:
                continue
            self.views[oid] += 1
            actor = (e.get("actor") or {}).get("id") or (e.get("actor") or {}).get("name")
            if actor:
                self.viewers[oid].add(str(actor))

    def closure(self, card_ids: List[str]) -> Dict[str, Any]:
        """Walk upstream from a set of cards. Returns datasets by role, flows in
        build order (upstream first), sources, and lineage edges."""
        ds_seen: Set[str] = set()
        flows_seen: List[str] = []
        edges: List[Dict[str, str]] = []
        stack: List[str] = []
        for cid in card_ids:
            for d in (self.cards.get(cid, {}).get("boundDatasetIds") or []):
                edges.append({"from": f"dataset:{d}", "to": f"card:{cid}"})
                stack.append(d)
        depth: Dict[str, int] = {}
        while stack:
            d = stack.pop()
            if d in ds_seen:
                continue
            ds_seen.add(d)
            for fid in self.producer.get(d, []):
                edges.append({"from": f"flow:{fid}", "to": f"dataset:{d}"})
                if fid not in flows_seen:
                    flows_seen.append(fid)
                for i in self.flows[fid].get("inputDatasetIds", []):
                    edges.append({"from": f"dataset:{i}", "to": f"flow:{fid}"})
                    stack.append(i)
        # Build order: a flow after every flow that produces one of its inputs.
        order: List[str] = []
        pending = set(flows_seen)

        def _visit(fid: str, path: Set[str]):
            if fid in order or fid in path:
                return
            path.add(fid)
            for i in self.flows[fid].get("inputDatasetIds", []):
                for up in self.producer.get(i, []):
                    if up in pending:
                        _visit(up, path)
            order.append(fid)
        for fid in flows_seen:
            _visit(fid, set())
        for i, fid in enumerate(order):
            depth[fid] = i
        bound = {d for cid in card_ids for d in (self.cards.get(cid, {}).get("boundDatasetIds") or [])}
        sources = sorted(d for d in ds_seen if not self.producer.get(d))
        produced = sorted(d for d in ds_seen if self.producer.get(d))
        return {"datasets": sorted(ds_seen), "card_datasets": sorted(bound),
                "source_datasets": sources, "produced_datasets": produced,
                "flows": order, "edges": edges}


def _summ_flow(lin: Lineage, fid: str) -> Dict[str, Any]:
    f = lin.flows[fid]
    return {"id": fid, "name": f.get("name"), "type": f.get("databaseType", "MAGIC"),
            "inputs": f.get("inputDatasetIds", []), "outputs": f.get("outputDatasetIds", []),
            "actions": f.get("actionCount"), "owner": (f.get("owner") or {}).get("name", ""),
            "cadence": f.get("runCadence", ""), "writeback": bool(f.get("_has_writeback")),
            "lineage_id": f.get("_triplet_lineage_id")}


def _summ_ds(lin: Lineage, did: str) -> Dict[str, Any]:
    d = lin.datasets.get(did, {"id": did, "name": did})
    return {"id": did, "name": d.get("name", did), "rows": d.get("rows"),
            "columns": d.get("columns"), "source_system": d.get("_source_system", "Unknown"),
            "owner": (d.get("owner") or {}).get("name", ""),
            "produced_by": lin.producer.get(did, []),
            "missing_from_census": did not in lin.datasets}


def build_projects(provider) -> Dict[str, Any]:
    """Every page as a project, plus shared assets and the unassigned remainder."""
    lin = Lineage(provider)
    raw: List[Dict[str, Any]] = []
    for pid, pg in lin.pages.items():
        card_ids = [str(c) for c in pg.get("cardIds", [])]
        cl = lin.closure(card_ids)
        raw.append({"pid": pid, "page": pg, "card_ids": card_ids, "closure": cl})

    # Shared = appears in more than one page's closure.
    use: Dict[str, int] = defaultdict(int)
    for r in raw:
        for k in ("flows", "datasets"):
            for x in r["closure"][k]:
                use[f"{k}:{x}"] += 1

    projects = []
    reached_flows: Set[str] = set()
    reached_cards: Set[str] = set()
    for r in raw:
        cl, pg = r["closure"], r["page"]
        reached_flows.update(cl["flows"])
        reached_cards.update(r["card_ids"])
        flows = [_summ_flow(lin, f) for f in cl["flows"]]
        gaps: List[str] = []
        missing_cards = [c for c in r["card_ids"] if c not in lin.cards]
        unbound = [c for c in r["card_ids"] if c in lin.cards and not lin.cards[c].get("boundDatasetIds")]
        if missing_cards:
            gaps.append(f"{len(missing_cards)} card(s) on the page aren't in the card census")
        if unbound:
            gaps.append(f"{len(unbound)} card(s) have no bound DataSet (static, text or app cards?)")
        derived_no_flow = [d for d in cl["source_datasets"]
                           if lin.datasets.get(d, {}).get("_source_system") == "Domo (derived)"]
        if derived_no_flow:
            gaps.append(f"{len(derived_no_flow)} Domo-derived DataSet(s) with no producing DataFlow "
                        "(likely a DataSet View or DataFusion — trace manually)")
        no_triplet = [f["name"] for f in flows if not f["lineage_id"]]
        if no_triplet:
            gaps.append(f"{len(no_triplet)} flow(s) without exportable transform logic: "
                        + ", ".join(no_triplet[:5]))
        cards = []
        for c in r["card_ids"]:
            cd = lin.cards.get(c, {"id": c, "title": "(not in census)"})
            cards.append({"id": c, "title": cd.get("title"), "type": cd.get("type"),
                          "datasets": cd.get("boundDatasetIds", []),
                          "beast_modes": cd.get("beastModeCount", 0),
                          "views": lin.views.get(c, 0)})
        connectors = sorted({lin.datasets.get(d, {}).get("_source_system", "Unknown")
                             for d in cl["source_datasets"]})
        projects.append({
            "project_id": f"{_slug(pg.get('name'))}-{hashlib.sha1(str(r['pid']).encode()).hexdigest()[:6]}",
            "name": pg.get("name"),
            "page": {"id": r["pid"], "name": pg.get("name"),
                     "owner": (pg.get("owner") or {}).get("name", ""),
                     "views": lin.views.get(r["pid"], 0),
                     "viewers": len(lin.viewers.get(r["pid"], set()))},
            "cards": cards,
            "flows": flows,
            "datasets": [_summ_ds(lin, d) | {"role": ("card" if d in cl["card_datasets"] else
                                                      "source" if d in cl["source_datasets"] else
                                                      "intermediate"),
                                             "shared": use[f"datasets:{d}"] > 1}
                         for d in cl["datasets"]],
            "connectors": connectors,
            "edges": cl["edges"],
            "shared_flows": [f for f in cl["flows"] if use[f"flows:{f}"] > 1],
            "shared_datasets": [d for d in cl["datasets"] if use[f"datasets:{d}"] > 1],
            "gaps": gaps,
            "counts": {"cards": len(r["card_ids"]), "flows": len(cl["flows"]),
                       "datasets": len(cl["datasets"]), "connectors": len(connectors),
                       "beast_modes": sum(c["beast_modes"] or 0 for c in cards)},
        })

    unassigned = {
        "flows": [_summ_flow(lin, f) for f in lin.flows if f not in reached_flows],
        "cards_without_page": [{"id": c, "title": lin.cards[c].get("title")}
                               for c in lin.cards if c not in reached_cards],
    }
    projects.sort(key=lambda p: (-p["page"]["views"], p["name"] or ""))
    return {"projects": projects, "unassigned": unassigned,
            "counts": {"projects": len(projects),
                       "unassigned_flows": len(unassigned["flows"]),
                       "cards_without_page": len(unassigned["cards_without_page"])}}


def get_project(provider, project_id: str) -> Optional[Dict[str, Any]]:
    for p in build_projects(provider)["projects"]:
        if p["project_id"] == project_id:
            p["plan"] = get_plan(project_id)
            return p
    return None


# -- per-project decisions --------------------------------------------------- #
def all_plans() -> Dict[str, Dict[str, Any]]:
    """Every saved plan in one store read (the Projects list needs them all)."""
    return {r.get("project_id"): r for r in store.get_store().list("projects") if r.get("project_id")}


def get_plan(project_id: str, rec: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if rec is None:
        rec = store.get_store().get("projects", project_id) or {}
    return {"project_id": project_id, "catalog": rec.get("catalog", ""),
            "schema": rec.get("schema", ""), "language": rec.get("language", "sql"),
            "wave": rec.get("wave", ""), "build_mode": rec.get("build_mode", "genie_code"),
            "status": rec.get("status", "not started"),
            "intake_path": rec.get("intake_path", ""),
            # How Domo-only data is landed (core/extract.py) + per-DataSet overrides.
            "landing": rec.get("landing", "volume"),
            "extract_overrides": rec.get("extract_overrides", {}),
            "updated_at": rec.get("updated_at")}


def save_plan(project_id: str, **fields) -> Dict[str, Any]:
    cur = get_plan(project_id)
    for k, v in fields.items():
        if k in cur and v is not None:
            cur[k] = v
    if cur["build_mode"] not in BUILD_MODES:
        raise ValueError(f"build_mode must be one of {BUILD_MODES}")
    if cur["status"] not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}")
    from .extract import LANDINGS, STRATEGIES
    if cur["landing"] not in LANDINGS:
        raise ValueError(f"landing must be one of {LANDINGS}")
    if not isinstance(cur["extract_overrides"], dict) or \
            any(v not in STRATEGIES for v in cur["extract_overrides"].values()):
        raise ValueError(f"extract_overrides values must be one of {STRATEGIES}")
    cur["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    store.get_store().put("projects", project_id, cur)
    return cur
