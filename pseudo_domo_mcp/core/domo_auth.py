"""domo_auth — connect to Domo with an instance name and ONE access token.

The simplest path that reads everything the migration needs (see
LiveProvider token mode): a Domo admin creates an access token
(Admin > Authentication > Access Tokens) and pastes it, with the instance
name, into the Connect step. No OAuth client, no CLI, no redeploy:

  * In a Databricks App the token is written to the App's secret scope
    (key `domo-developer-token`, the same key the App's secret resource
    injects as DOMO_DEVELOPER_TOKEN at start), so it survives restarts.
    deploy.sh grants the App's service principal WRITE on that scope.
  * Locally it is held in the process environment only (export
    DOMO_DEVELOPER_TOKEN to keep it across runs). It is never written to
    the config file or the store.

The instance name (not secret) is saved in config. Switching source takes
effect immediately: the provider singleton is rebuilt.
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict

from . import config as cfgmod
from .runtime import is_app

_UNSET = {"", "none", "not-set"}
SCOPE_ENV = "PSEUDO_DOMO_SECRET_SCOPE"
TOKEN_KEY = "domo-developer-token"


def _env(name: str) -> str:
    v = os.environ.get(name, "").strip()
    return "" if v.lower() in _UNSET else v


def normalize_instance(raw: str) -> str:
    """'https://acme.domo.com/page/1' | 'acme.domo.com' | 'acme' -> 'acme'."""
    s = (raw or "").strip().lower()
    s = re.sub(r"^https?://", "", s).split("/")[0]
    s = s[:-len(".domo.com")] if s.endswith(".domo.com") else s
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", s or ""):
        raise ValueError("Enter the Domo instance name, e.g. 'acme' for acme.domo.com.")
    return s


def _reset_provider() -> None:
    from .domo_client import get_provider
    get_provider.cache_clear()


def status() -> Dict[str, Any]:
    cfg = cfgmod.load_config()
    mode = os.environ.get("PSEUDO_DOMO_PROVIDER", cfg.domo_provider)
    return {"provider": mode,
            "instance": _env("DOMO_INSTANCE") or cfg.domo_instance,
            "token_present": bool(_env("DOMO_DEVELOPER_TOKEN")),
            "oauth_client_present": bool(_env("DOMO_CLIENT_ID") and _env("DOMO_CLIENT_SECRET")),
            "token_storage": "App secret scope" if is_app() else "process environment (this run)"}


def _write_secret(token: str) -> Dict[str, Any]:
    scope = os.environ.get(SCOPE_ENV, "domo-migration")
    try:
        from databricks.sdk import WorkspaceClient
        WorkspaceClient().secrets.put_secret(scope=scope, key=TOKEN_KEY, string_value=token)
        return {"stored": True, "scope": scope}
    except Exception as e:  # noqa: BLE001
        return {"stored": False, "scope": scope,
                "error": f"{type(e).__name__}: {str(e)[:200]}",
                "hint": "Grant the App's service principal WRITE on the secret scope "
                        "(deploy.sh does this), or set the token with the CLI."}


def connect(instance: str, token: str, test: bool = True) -> Dict[str, Any]:
    """Save instance + token, switch to live, and (optionally) test."""
    inst = normalize_instance(instance)
    token = (token or "").strip()
    if not token:
        raise ValueError("Paste a Domo access token (Admin > Authentication > Access Tokens).")
    stored: Dict[str, Any] = {"stored": False, "scope": None}
    if is_app():
        stored = _write_secret(token)
    os.environ["DOMO_INSTANCE"] = inst
    os.environ["DOMO_DEVELOPER_TOKEN"] = token
    os.environ["PSEUDO_DOMO_PROVIDER"] = "live"
    cfgmod.save_config({"domo_instance": inst, "domo_provider": "live"})
    _reset_provider()
    out: Dict[str, Any] = {"connected": True, "instance": inst, "secret": stored, **status()}
    if test:
        from .domo_client import get_provider
        rows = get_provider().test_connection()
        out["tests"] = rows
        out["ok"] = all(r["status"] != "fail" for r in rows)
    return out


def use_source(mode: str) -> Dict[str, Any]:
    """Switch to the demo tenant / small fixture tenant / stored snapshot."""
    if mode not in ("demo", "fixture", "snapshot", "live"):
        raise ValueError("mode must be demo | fixture | snapshot | live")
    if mode == "live" and not _env("DOMO_DEVELOPER_TOKEN"):
        raise ValueError("No Domo access token yet — connect first.")
    os.environ["PSEUDO_DOMO_PROVIDER"] = mode
    cfgmod.save_config({"domo_provider": mode})
    _reset_provider()
    return status()


def apply_persisted() -> None:
    """At startup, honor the source the user last chose in the console (the
    App's bundle env only sets the initial default)."""
    try:
        cfg = cfgmod._load_persisted()  # noqa: SLF001 — raw saved prefs, pre-env
    except Exception:  # noqa: BLE001
        return
    mode = cfg.get("domo_provider")
    inst = cfg.get("domo_instance")
    if inst and not _env("DOMO_INSTANCE"):
        os.environ["DOMO_INSTANCE"] = inst
    if mode == "live" and not _env("DOMO_DEVELOPER_TOKEN"):
        return  # token not available in this process; keep the env default
    if mode in ("demo", "fixture", "snapshot", "live"):
        os.environ["PSEUDO_DOMO_PROVIDER"] = mode
