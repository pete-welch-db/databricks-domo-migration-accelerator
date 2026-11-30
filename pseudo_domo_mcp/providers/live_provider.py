"""LiveProvider — a real Domo tenant, over the two documented API planes.

Verified against developer.domo.com. Domo exposes TWO planes and a full
migration inventory needs both:

  A) PUBLIC API  — host `https://api.domo.com`, OAuth2 client_credentials.
     Auth:  POST /oauth/token?grant_type=client_credentials
            &scope=data%20user%20dashboard%20audit   (Basic auth id:secret)
            -> access_token, expires_in ~3600s. Valid scopes: data, user,
            dashboard, audit, buzz, account, workflow (space-separated).
     Reads:
       list_datasets  -> GET /v1/datasets?limit=50&offset=N            (paginate)
       dataset detail -> GET /v1/datasets/{id}   -> {id,name,description,rows,
                         columns, schema.columns[{name,type}], owner{id,name},
                         createdAt, updatedAt}
       list_streams   -> GET /v1/streams  (dataSource + dataProvider → the
                         source system behind each dataset; Domo has no
                         source field on the dataset object itself)
       list_pages     -> GET /v1/pages   (+ GET /v1/pages/{id} for cardIds)
       list_cards     -> GET /v1/cards   (metadata only; NO Beast Mode exprs)

  B) INSTANCE API — host `https://{instance}.domo.com`, X-DOMO-Developer-Token.
     This is where transform internals + Beast Modes live:
       list_dataflows -> GET /api/dataprocessing/v1/dataflows
       dataflow detail-> GET /api/dataprocessing/v1/dataflows/{id}  (Magic ETL
                         action DAG + SQL DataFlow body — the transpiler input)
       card export    -> GET /api/content/v1/cards?urns=...&parts=...  (Beast
                         Mode expressions live here, not in public /v1/cards)

  C) TOKEN-ONLY MODE (preferred, simplest) — just the instance + ONE Domo
     access token (Admin > Authentication > Access Tokens), no OAuth client.
     Every family comes from documented Product APIs on the instance host:
       census         -> POST /api/search/v1/query  (entityList dataset|page|card)
       dataset detail -> GET  /api/data/v3/datasources/{id}
       dataset schema -> GET  /api/query/v1/datasources/{id}/schema/indexed
       cards on page  -> GET  /api/content/v1/pages/{id}/cards
       dataset->cards -> GET  /api/content/v1/datasources/{id}/cards
       Beast Modes    -> POST /api/query/v1/functions/search (links to cards +
                         datasets) + GET /api/query/v1/functions/template/{id}
       activity log   -> GET  /api/audit/v1/user-audits
     Token mode is used whenever instance + token are set; the OAuth client is
     only needed on tenants where the access token can't be issued.

Each read is NORMALIZED to the same internal shape the FixtureProvider returns,
so the tools/UI never branch on provider. The instance plane is optional: the
census + schemas come from the public plane; only the transform TRIPLET
(get_lineage_triplet) needs the instance token, and it returns None (skips) when
that isn't configured — matching how a public-API-only object behaves.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from .base import DomoProvider


class LiveProvider(DomoProvider):
    def __init__(self, client_id: str, client_secret: str,
                 host: str = "https://api.domo.com",
                 instance: str = "", developer_token: str = "",
                 scopes: str = "data user dashboard audit"):
        # Public-API plane (OAuth): datasets, streams, pages, cards-metadata.
        self.client_id = client_id
        self.client_secret = client_secret
        self.host = host.rstrip("/")
        self.scopes = scopes
        # Instance plane (developer token): dataflow internals + card export.
        self.instance = instance
        self.developer_token = developer_token
        self._token: Optional[str] = None
        self._token_exp: float = 0.0
        # Memoize usage reads — the singleton provider is hit by several entry
        # points per request; without this each dataflow_executions is a repeated
        # HTTP call. Cleared implicitly per process (provider is lru_cached).
        self._activity_cache: Optional[List[Dict[str, Any]]] = None
        self._exec_cache: Dict[str, List[Dict[str, Any]]] = {}

    # -- auth -------------------------------------------------------------- #
    def _bearer(self) -> str:
        """Cached OAuth2 client_credentials token (public plane)."""
        if self._token and time.time() < self._token_exp - 60:
            return self._token
        creds = base64.b64encode(
            f"{self.client_id}:{self.client_secret}".encode()).decode()
        q = urllib.parse.urlencode(
            {"grant_type": "client_credentials", "scope": self.scopes})
        req = urllib.request.Request(
            f"{self.host}/oauth/token?{q}", method="GET",
            headers={"Authorization": f"Basic {creds}"})
        data = self._json(req)
        self._token = data["access_token"]
        self._token_exp = time.time() + int(data.get("expires_in", 3600))
        return self._token

    def _public_get(self, path: str) -> Any:
        req = urllib.request.Request(
            f"{self.host}{path}",
            headers={"Authorization": f"Bearer {self._bearer()}",
                     "Accept": "application/json"})
        return self._json(req)

    def _instance_get(self, path: str) -> Any:
        if not (self.instance and self.developer_token):
            return None
        req = urllib.request.Request(
            f"https://{self.instance}.domo.com{path}",
            headers={"X-DOMO-Developer-Token": self.developer_token,
                     "Accept": "application/json"})
        return self._json(req)

    @property
    def token_mode(self) -> bool:
        """Instance + access token present: read everything from the instance
        Product APIs (one credential). OAuth client creds become optional."""
        return bool(self.instance and self.developer_token)

    def _instance_post(self, path: str, body: Dict[str, Any]) -> Any:
        req = urllib.request.Request(
            f"https://{self.instance}.domo.com{path}", method="POST",
            data=json.dumps(body).encode(),
            headers={"X-DOMO-Developer-Token": self.developer_token,
                     "Content-Type": "application/json",
                     "Accept": "application/json"})
        return self._json(req)

    @staticmethod
    def _sid(obj: Dict[str, Any]) -> Optional[str]:
        """Search objects aren't documented field-by-field; take the id from
        the keys Domo uses across entity types."""
        for k in ("databaseId", "id", "entityId", "uuid"):
            v = obj.get(k)
            if v not in (None, ""):
                return str(v)
        return None

    def _search(self, entity: str, cap: int = 10000) -> List[Dict[str, Any]]:
        """Documented Search API; 10,000-record ceiling per entity."""
        out: List[Dict[str, Any]] = []
        offset, count = 0, 500
        while offset < cap:
            res = self._instance_post("/api/search/v1/query", {
                "count": count, "offset": offset, "query": "*", "filters": [],
                "entityList": [[entity]], "facetValuesToInclude": []}) or {}
            objs = res.get("searchObjects") or \
                (res.get("searchResultsMap") or {}).get(entity) or []
            out.extend(objs)
            total = res.get("totalResultCount") or 0
            offset += count
            if not objs or offset >= total:
                break
        return out

    _SOURCE_LABELS = {"webform": "Domo App/Form (writeback)",
                      "dataflow": "Domo (derived)", "magic": "Domo (derived)",
                      "dataset-view": "Domo (derived)", "datafusion": "Domo (derived)",
                      "workbench": "Excel/Workbench", "file-upload": "Excel/Workbench",
                      "google-sheets": "Google Sheets"}

    def _source_label(self, meta: Dict[str, Any]) -> str:
        raw = str(meta.get("displayType") or meta.get("dataProviderType")
                  or meta.get("type") or "").strip()
        key = raw.lower().replace(" ", "-")
        for k, v in self._SOURCE_LABELS.items():
            if k in key:
                return v
        return raw or "Domo (derived)"

    @staticmethod
    def _json(req) -> Any:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode() or "null")

    def _paginate(self, path: str, limit: int = 50) -> List[Dict[str, Any]]:
        """Walk a public list endpoint using limit/offset."""
        out: List[Dict[str, Any]] = []
        offset = 0
        sep = "&" if "?" in path else "?"
        while True:
            page = self._public_get(f"{path}{sep}limit={limit}&offset={offset}")
            if not page:
                break
            out.extend(page)
            if len(page) < limit:
                break
            offset += limit
        return out

    # -- source-system enrichment (from the Stream API) -------------------- #
    def _source_by_dataset(self) -> Dict[str, str]:
        """dataset_id -> source system, derived from Stream dataProvider.

        Domo datasets carry no source field; the Stream API links a dataset to
        the connector (dataProvider) that feeds it. Best-effort; datasets with
        no stream (derived/manual) fall back to 'Domo (derived)'.
        """
        mapping: Dict[str, str] = {}
        try:
            for st in self._paginate("/v1/streams"):
                ds = (st.get("dataSet") or {})
                ds_id = ds.get("id")
                provider = (st.get("dataProvider") or {}).get("name") \
                    or st.get("dataProviderType") or "Unknown"
                if ds_id:
                    mapping[ds_id] = provider
        except Exception:
            pass
        return mapping

    # -- census reads (normalized to the fixture shape) -------------------- #
    def list_datasets(self) -> List[Dict[str, Any]]:
        if self.token_mode:
            return self._token_datasets()
        raw = self._paginate("/v1/datasets")
        src = self._source_by_dataset()
        out = []
        for d in raw:
            ds_id = d.get("id")
            source = src.get(ds_id, "Domo (derived)")
            out.append({
                "id": ds_id, "name": d.get("name"),
                "description": d.get("description", ""),
                "rows": d.get("rows"), "columns": d.get("columns"),
                "owner": d.get("owner", {}),
                "dataCurrentAt": d.get("dataCurrentAt"),
                "createdAt": d.get("createdAt"), "updatedAt": d.get("updatedAt"),
                "pdpEnabled": d.get("pdpEnabled", False),
                "schema": d.get("schema"),          # present on detail calls
                "_source_system": source,           # inferred (not a Domo field)
            })
        return out

    def list_dataflows(self) -> List[Dict[str, Any]]:
        """Instance plane. Empty list when no instance token (census still
        works from datasets/streams; the transform layer is just unavailable)."""
        raw = self._instance_get("/api/dataprocessing/v1/dataflows") or []
        out = []
        for df in raw:
            # Domo dataflow objects vary; map the fields the tools use.
            inputs = [i.get("dataSourceId") or i.get("id")
                      for i in (df.get("inputs") or [])]
            outputs = [o.get("dataSourceId") or o.get("id")
                       for o in (df.get("outputs") or [])]
            db_type = str(df.get("databaseType", "MAGIC")).upper()
            out.append({
                "id": df.get("id"), "name": df.get("name"),
                "databaseType": "SQL" if db_type in ("MYSQL", "SQL", "REDSHIFT")
                                else "MAGIC",
                "inputDatasetIds": [i for i in inputs if i],
                "outputDatasetIds": [o for o in outputs if o],
                "actionCount": len(df.get("actions") or []),
                "owner": {"name": df.get("responsibleUserName")
                          or df.get("owner", "")},
                "runCadence": df.get("runState") or df.get("executionType", ""),
                "_has_writeback": bool(df.get("onboardFlowId")),
                # Live dataflows are addressable directly by their Domo id.
                "_triplet_lineage_id": df.get("id"),
            })
        return out

    def list_cards(self) -> List[Dict[str, Any]]:
        if self.token_mode:
            return self._token_cards()
        raw = self._paginate("/v1/cards")
        out = []
        for c in raw:
            out.append({
                "id": c.get("id"), "title": c.get("title") or c.get("name"),
                "type": c.get("type", "unknown"),
                "pageId": c.get("pageId", ""),
                "boundDatasetIds": c.get("datasources")
                or c.get("datasetIds", []),
                # public /v1/cards has no Beast Mode exprs; count via export.
                "beastModeCount": len(c.get("beastModes") or []),
            })
        return out

    def list_pages(self) -> List[Dict[str, Any]]:
        if self.token_mode:
            return self._token_pages()
        raw = self._paginate("/v1/pages")
        out = []
        for pg in raw:
            card_ids = pg.get("cardIds") or []
            if not card_ids and pg.get("id") is not None:
                # The list response omits cardIds; the page detail carries them.
                try:
                    card_ids = (self._public_get(f"/v1/pages/{pg['id']}") or {}).get("cardIds", [])
                except Exception:
                    card_ids = []
            out.append({
                "id": pg.get("id"), "name": pg.get("name"),
                "owner": {"name": (pg.get("owner") or {}).get("name", "")},
                "cardIds": card_ids,
            })
        return out

    # -- token-mode census (instance Product APIs, one credential) --------- #
    def _token_datasets(self) -> List[Dict[str, Any]]:
        if getattr(self, "_ds_cache", None) is not None:
            return self._ds_cache
        out = []
        for obj in self._search("dataset"):
            ds_id = self._sid(obj)
            if not ds_id:
                continue
            try:
                meta = self._instance_get(f"/api/data/v3/datasources/{ds_id}?part=core") or {}
            except Exception:
                meta = {}
            out.append({
                "id": ds_id, "name": meta.get("name") or obj.get("name") or obj.get("title"),
                "description": meta.get("description", ""),
                "rows": meta.get("rowCount"), "columns": meta.get("columnCount"),
                "owner": meta.get("owner") or {},
                "dataCurrentAt": meta.get("lastUpdated"),
                "createdAt": meta.get("created"), "updatedAt": meta.get("lastUpdated"),
                "pdpEnabled": bool(meta.get("pdpEnabled", False)),
                "_source_system": self._source_label(meta),
                "_transport": (meta.get("transportType") or ""),
            })
        self._ds_cache = out
        return out

    def _token_pages(self) -> List[Dict[str, Any]]:
        if getattr(self, "_pg_cache", None) is not None:
            return self._pg_cache
        self._card_seen: Dict[str, Dict[str, Any]] = getattr(self, "_card_seen", {})
        out = []
        for obj in self._search("page"):
            pid = self._sid(obj)
            if not pid:
                continue
            try:
                cards = self._instance_get(f"/api/content/v1/pages/{pid}/cards") or []
            except Exception:
                cards = []
            if isinstance(cards, dict):
                cards = cards.get("cards") or []
            ids = []
            for c in cards:
                cid = str(c.get("id"))
                ids.append(cid)
                self._card_seen.setdefault(cid, {"card": c, "pageId": pid})
            out.append({"id": pid, "name": obj.get("name") or obj.get("title"),
                        "owner": {"name": obj.get("ownedByName") or obj.get("ownerName") or ""},
                        "cardIds": ids})
        self._pg_cache = out
        return out

    def _beast_modes(self) -> List[Dict[str, Any]]:
        """All Beast Modes with their card/dataset links (documented search)."""
        if getattr(self, "_bm_cache", None) is not None:
            return self._bm_cache
        out: List[Dict[str, Any]] = []
        offset = 0
        try:
            while True:
                res = self._instance_post("/api/query/v1/functions/search", {
                    "name": "", "filters": [{"field": "notvariable"}],
                    "sort": {"field": "name", "ascending": True},
                    "limit": 5000, "offset": offset}) or {}
                out.extend(res.get("results") or [])
                if not res.get("hasMore"):
                    break
                offset += 5000
        except Exception:
            pass
        self._bm_cache = out
        return out

    @staticmethod
    def _link_card_id(resource_id: str) -> str:
        # Card links look like "<cardId>" or drill paths "dr:<cardId>:<drillId>".
        rid = str(resource_id)
        return rid.split(":")[1] if rid.startswith("dr:") and rid.count(":") >= 2 else rid

    def _token_cards(self) -> List[Dict[str, Any]]:
        if getattr(self, "_cards_cache", None) is not None:
            return self._cards_cache
        self._token_pages()                     # fills _card_seen + pageIds
        seen = self._card_seen
        for obj in self._search("card"):
            cid = self._sid(obj)
            if cid:
                seen.setdefault(cid, {"card": obj, "pageId": ""})
        # card -> datasets: documented reverse lookup per dataset
        bound: Dict[str, List[str]] = {}
        for ds in self._token_datasets():
            try:
                cards = self._instance_get(
                    f"/api/content/v1/datasources/{ds['id']}/cards?drill=false") or []
            except Exception:
                cards = []
            for c in cards:
                cid = str(c.get("id"))
                bound.setdefault(cid, []).append(ds["id"])
                seen.setdefault(cid, {"card": c, "pageId": ""})
        bm_count: Dict[str, int] = {}
        for bm in self._beast_modes():
            for ln in bm.get("links") or []:
                res = ln.get("resource") or {}
                if res.get("type") == "CARD":
                    cid = self._link_card_id(res.get("id", ""))
                    bm_count[cid] = bm_count.get(cid, 0) + 1
        out = []
        for cid, rec in seen.items():
            c = rec["card"]
            out.append({
                "id": cid, "title": c.get("title") or c.get("name"),
                "type": c.get("type") or c.get("chartType") or "unknown",
                "pageId": rec.get("pageId", ""),
                "boundDatasetIds": bound.get(cid, []),
                "beastModeCount": bm_count.get(cid, 0),
            })
        self._cards_cache = out
        return out

    # -- usage / activity -------------------------------------------------- #
    def activity_log(self, hours: int = 720) -> List[Dict[str, Any]]:
        """Activity/audit events (public plane, `audit` scope). Normalized to
        {timestamp, actor, eventType, objectType, objectId, details}. Degrades to
        [] when the audit scope isn't granted. Domo audit endpoint (confirm exact
        path/params against the tenant): GET /v1/audit?start=<ms>&end=<ms>."""
        if self._activity_cache is not None:
            return self._activity_cache
        try:
            import time
            end = int(time.time() * 1000)
            start = end - int(hours * 3600 * 1000)
            if self.token_mode:
                raw, off = [], 0
                while True:
                    pg = self._instance_get(
                        f"/api/audit/v1/user-audits?start={start}&end={end}"
                        f"&offset={off}&limit=1000") or []
                    raw.extend(pg)
                    if len(pg) < 1000:
                        break
                    off += 1000
            else:
                raw = self._paginate(f"/v1/audit?start={start}&end={end}") or []
        except Exception:
            self._activity_cache = []
            return []
        out = []
        for e in raw:
            out.append({
                "timestamp": e.get("time") or e.get("eventTime"),
                "actor": {"id": e.get("userId"), "name": e.get("userName")},
                "eventType": e.get("eventType") or e.get("actionType"),
                "objectType": (e.get("objectType") or "").lower(),
                "objectId": e.get("objectId") or e.get("resourceId"),
                "details": e.get("additionalComment") or {},
            })
        self._activity_cache = out
        return out

    def dataflow_executions(self, dataflow_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        """DataFlow run history (instance plane). [] when no instance token.
        GET /api/dataprocessing/v1/dataflows/{id}/executions (confirm on tenant)."""
        if dataflow_id in self._exec_cache:
            return self._exec_cache[dataflow_id]
        raw = self._instance_get(
            f"/api/dataprocessing/v1/dataflows/{dataflow_id}/executions?limit={limit}") or []
        out = []
        for r in raw:
            out.append({
                "startTime": r.get("beginTime") or r.get("startTime"),
                "endTime": r.get("endTime"),
                "status": (r.get("state") or r.get("status") or "").upper(),
                "triggeredBy": r.get("activationType") or r.get("triggeredBy", ""),
                "rowsProcessed": r.get("dataProcessed") or r.get("rowsProcessed", 0),
            })
        self._exec_cache[dataflow_id] = out
        return out

    # -- per-lineage triplet (instance plane) ------------------------------ #
    def get_lineage_triplet(self, lineage_id: str) -> Optional[Dict[str, Any]]:
        """Assemble a migration unit from both planes. Returns None (skip) when
        the instance token isn't configured — same as a public-only object."""
        if not (self.instance and self.developer_token):
            return None
        df = self._instance_get(f"/api/dataprocessing/v1/dataflows/{lineage_id}")
        if not df:
            return None
        out_ids = [o.get("dataSourceId") or o.get("id")
                   for o in (df.get("outputs") or [])]
        out_id = next((o for o in out_ids if o), None)
        if self.token_mode or not (self.client_id and self.client_secret):
            schema_doc = self._instance_schema(out_id) if out_id else None
            card_doc = self._beast_mode_card(out_id) if out_id else None
        else:
            schema_doc = self._public_get(f"/v1/datasets/{out_id}") if out_id else None
            # Beast Modes via the instance content export for cards bound to output.
            card_doc = self._card_export(out_id) if out_id else None
        if df is None or schema_doc is None:
            return None
        return {"dataflow": df, "schema": schema_doc,
                "card": card_doc or {"id": "", "beastModes": []}}

    def _instance_schema(self, dataset_id: str) -> Optional[Dict[str, Any]]:
        """Output DataSet schema in the public-API shape the transpiler reads."""
        try:
            doc = self._instance_get(
                f"/api/query/v1/datasources/{dataset_id}/schema/indexed") or {}
            meta = self._instance_get(f"/api/data/v3/datasources/{dataset_id}?part=core") or {}
        except Exception:
            return None
        tables = doc.get("tables") or []
        cols = (tables[0].get("columns") if tables else doc.get("columns")) or []
        return {"id": dataset_id, "name": meta.get("name", dataset_id),
                "rows": meta.get("rowCount"), "columns": len(cols),
                "schema": {"columns": [{"name": c.get("name"), "type": c.get("type", "STRING"),
                                        "visible": c.get("visible", True)} for c in cols]}}

    def _beast_mode_card(self, dataset_id: str) -> Optional[Dict[str, Any]]:
        """A synthetic card doc carrying every Beast Mode linked to the output
        DataSet (or to a card on it), with expressions from the template API."""
        bms = []
        for bm in self._beast_modes():
            links = bm.get("links") or []
            if not any((ln.get("resource") or {}).get("id") == dataset_id for ln in links):
                continue
            try:
                tpl = self._instance_get(f"/api/query/v1/functions/template/{bm['id']}") or {}
            except Exception:
                tpl = {}
            expr = tpl.get("expression") or tpl.get("formula")
            if expr:
                bms.append({"name": bm.get("name"), "expression": expr})
        return {"id": f"{dataset_id}-beastmodes", "title": "Beast Modes",
                "type": "synthetic", "pageId": "",
                "datasources": [{"dataSourceId": dataset_id}],
                "beastModes": bms, "filters": [], "series": []}

    def _card_export(self, dataset_id: str) -> Optional[Dict[str, Any]]:
        try:
            return self._instance_get(
                "/api/content/v1/cards?parts=metadata,properties"
                f"&datasetId={urllib.parse.quote(dataset_id)}")
        except Exception:
            return None

    # -- connection test --------------------------------------------------- #
    def test_connection(self) -> List[Dict[str, Any]]:
        """Call each endpoint the scan depends on ONCE (smallest page) and report
        pass / fail / skipped per endpoint, so a failure points at the exact API
        and credential instead of surfacing later as an empty inventory.

        Never raises. Error bodies are truncated; credentials are never echoed."""
        import urllib.error
        rows: List[Dict[str, Any]] = []

        def probe(plane, name, unlocks, fn, describe=None):
            t0 = time.time()
            row = {"plane": plane, "name": name, "unlocks": unlocks}
            try:
                res = fn()
                row["status"] = "ok"
                row["detail"] = describe(res) if describe else "OK"
            except urllib.error.HTTPError as e:
                body = ""
                try:
                    body = e.read().decode("utf-8", "replace")[:200]
                except Exception:
                    pass
                hint = {401: "credentials rejected", 403: "not permitted (scope / user role)",
                        404: "endpoint not found on this tenant"}.get(e.code, "")
                row["status"] = "fail"
                row["detail"] = f"HTTP {e.code}{' — ' + hint if hint else ''}{': ' + body if body else ''}"
            except Exception as e:  # DNS, timeout, bad JSON, missing key...
                row["status"] = "fail"
                row["detail"] = f"{type(e).__name__}: {str(e)[:200]}"
            row["ms"] = int((time.time() - t0) * 1000)
            rows.append(row)
            return row["status"] == "ok", (res if row["status"] == "ok" else None)

        def skip(plane, name, unlocks, why):
            rows.append({"plane": plane, "name": name, "unlocks": unlocks,
                         "status": "skipped", "detail": why, "ms": 0})

        def n(res):
            return f"OK — {len(res)} returned" if isinstance(res, list) else "OK"

        if self.token_mode:
            self._test_token_mode(probe, skip, n)
            return rows

        # A) public plane --------------------------------------------------
        pub = [
            ("DataSets", "Inventory: datasets + schemas", "/v1/datasets?limit=1"),
            ("Streams", "Source system behind each dataset (connectors)", "/v1/streams?limit=1"),
            ("Pages", "Dashboards", "/v1/pages?limit=1"),
            ("Cards", "Card metadata + dataset lineage", "/v1/cards?limit=1"),
        ]
        if not (self.client_id and self.client_secret):
            skip("public", "OAuth token", "Everything on the public API",
                 "DOMO_CLIENT_ID / DOMO_CLIENT_SECRET not set")
            for name, unlocks, _ in pub + [("Audit log", "", "")]:
                skip("public", name, unlocks or "Usage: views + distinct users", "no OAuth token")
        else:
            self._token = None  # force a fresh token so a bad secret shows here
            ok_tok, _ = probe("public", "OAuth token", "Everything on the public API",
                              self._bearer, lambda _: f"OK — scopes: {self.scopes}")
            for name, unlocks, path in pub:
                if ok_tok:
                    probe("public", name, unlocks, lambda path=path: self._public_get(path), n)
                else:
                    skip("public", name, unlocks, "OAuth token failed")
            end = int(time.time() * 1000)
            start = end - 7 * 86400 * 1000
            if ok_tok:
                probe("public", "Audit log", "Usage: views + distinct users",
                      lambda: self._public_get(f"/v1/audit?start={start}&end={end}&limit=1"), n)
            else:
                skip("public", "Audit log", "Usage: views + distinct users", "OAuth token failed")

        # B) instance plane ------------------------------------------------
        inst = [("DataFlows (list)", "Magic ETL + SQL DataFlow inventory"),
                ("DataFlow detail", "Transform logic (the converter's input)"),
                ("Run history", "Usage: run count, recency, last status"),
                ("Card export", "Beast Mode expressions -> metric views")]
        missing = [k for k, v in (("DOMO_INSTANCE", self.instance),
                                  ("DOMO_DEVELOPER_TOKEN", self.developer_token)) if not v]
        if missing:
            for name, unlocks in inst:
                skip("instance", name, unlocks, f"{' + '.join(missing)} not set")
            return rows
        ok, flows = probe("instance", inst[0][0], inst[0][1],
                          lambda: self._instance_get("/api/dataprocessing/v1/dataflows") or [], n)
        first = (flows or [None])[0] if ok else None
        if not first:
            why = "no DataFlows returned" if ok else "DataFlow list failed"
            for name, unlocks in inst[1:]:
                skip("instance", name, unlocks, why)
            return rows
        fid = first.get("id")
        ok_d, detail = probe("instance", inst[1][0], inst[1][1],
                             lambda: self._instance_get(f"/api/dataprocessing/v1/dataflows/{fid}"),
                             lambda d: f"OK — '{(d or {}).get('name', fid)}': "
                                       f"{len((d or {}).get('actions') or [])} actions")
        probe("instance", inst[2][0], inst[2][1],
              lambda: self._instance_get(
                  f"/api/dataprocessing/v1/dataflows/{fid}/executions?limit=1") or [], n)
        out_id = None
        if ok_d and detail:
            out_id = next((o.get("dataSourceId") or o.get("id")
                           for o in (detail.get("outputs") or []) if o), None)
        if out_id:
            probe("instance", inst[3][0], inst[3][1],
                  lambda: self._instance_get(
                      "/api/content/v1/cards?parts=metadata,properties"
                      f"&datasetId={urllib.parse.quote(out_id)}"),
                  lambda r: n(r) if isinstance(r, list) else "OK")
        else:
            skip("instance", inst[3][0], inst[3][1], "no output DataSet on the sampled DataFlow")
        return rows

    def _test_token_mode(self, probe, skip, n) -> None:
        """Token mode: one credential, every family on the instance host.
        Appends rows through the caller's probe/skip closures."""

        def first_id(res):
            objs = (res or {}).get("searchObjects") or []
            return self._sid(objs[0]) if objs else None

        def search(entity):
            return self._instance_post("/api/search/v1/query", {
                "count": 1, "offset": 0, "query": "*", "filters": [],
                "entityList": [[entity]], "facetValuesToInclude": []})

        def total(res):
            return f"OK — {(res or {}).get('totalResultCount', 0)} found"

        ok_ds, ds_res = probe("instance", "Search: DataSets", "Inventory: every dataset",
                              lambda: search("dataset"), total)
        ok_pg, pg_res = probe("instance", "Search: Pages", "Dashboards (projects start here)",
                              lambda: search("page"), total)
        probe("instance", "Search: Cards", "Cards", lambda: search("card"), total)
        ds_id = first_id(ds_res) if ok_ds else None
        if ds_id:
            probe("instance", "DataSet detail", "Rows, owner, source system",
                  lambda: self._instance_get(f"/api/data/v3/datasources/{ds_id}?part=core"))
            probe("instance", "DataSet schema", "Column contract for the gold table",
                  lambda: self._instance_get(f"/api/query/v1/datasources/{ds_id}/schema/indexed"))
            probe("instance", "Cards on a DataSet", "Card → dataset lineage",
                  lambda: self._instance_get(f"/api/content/v1/datasources/{ds_id}/cards?drill=false") or [], n)
        else:
            for name in ("DataSet detail", "DataSet schema", "Cards on a DataSet"):
                skip("instance", name, "", "no DataSet to sample")
        pg_id = first_id(pg_res) if ok_pg else None
        if pg_id:
            probe("instance", "Cards on a Page", "Page → card lineage",
                  lambda: self._instance_get(f"/api/content/v1/pages/{pg_id}/cards") or [], n)
        else:
            skip("instance", "Cards on a Page", "Page → card lineage", "no Page to sample")
        probe("instance", "Beast Modes", "Calculated fields → metric views",
              lambda: self._instance_post("/api/query/v1/functions/search", {
                  "name": "", "filters": [{"field": "notvariable"}],
                  "sort": {"field": "name", "ascending": True}, "limit": 1, "offset": 0}),
              lambda r: f"OK — {(r or {}).get('totalHits', 0)} found")
        end = int(time.time() * 1000)
        start = end - 7 * 86400 * 1000
        probe("instance", "Activity log", "Usage: views + distinct users",
              lambda: self._instance_get(
                  f"/api/audit/v1/user-audits?start={start}&end={end}&offset=0&limit=1") or [], n)
        ok, flows = probe("instance", "DataFlows (list)", "Magic ETL + SQL DataFlow inventory",
                          lambda: self._instance_get("/api/dataprocessing/v1/dataflows") or [], n)
        first = (flows or [None])[0] if ok else None
        if first:
            fid = first.get("id")
            probe("instance", "DataFlow detail", "Transform logic (the converter's input)",
                  lambda: self._instance_get(f"/api/dataprocessing/v1/dataflows/{fid}"),
                  lambda d: f"OK — {len((d or {}).get('actions') or [])} actions")
            probe("instance", "Run history", "Usage: run count, recency, last status",
                  lambda: self._instance_get(
                      f"/api/dataprocessing/v1/dataflows/{fid}/executions?limit=1") or [], n)
        else:
            for name in ("DataFlow detail", "Run history"):
                skip("instance", name, "", "no DataFlows returned")

