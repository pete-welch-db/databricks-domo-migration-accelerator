"""MCP tools for project-by-project migration (page + all dependencies).

Typical Genie Code flow: list_projects → get_project → set_project_plan
(catalog/schema/wave) → generate_intake_docs → build from the docs in the
workspace → set_project_plan(status=...)."""

from __future__ import annotations

from typing import Any, Dict

from ..core import config as cfgmod
from ..core import intake as intakemod
from ..core import projects as projmod
from ..core.domo_client import get_provider

__all__ = ["list_projects", "get_project", "set_project_plan", "generate_intake_docs"]


def list_projects() -> Dict[str, Any]:
    """Every Domo page as a migration project: its cards, the DataSets they
    read, the DataFlows that produce them (upstream to the sources), the
    connectors behind the sources, shared assets, gaps, and the saved plan.
    Sorted by page views. Also returns flows/cards no page reaches."""
    res = projmod.build_projects(get_provider())
    plans = projmod.all_plans()
    for p in res["projects"]:
        p["plan"] = projmod.get_plan(p["project_id"], plans.get(p["project_id"], {}))
        p.pop("edges", None)
        p.pop("datasets", None)
    return res


def get_project(project_id: str) -> Dict[str, Any]:
    """Full lineage for one project: cards, datasets (role: card / intermediate
    / source, shared flag), flows in build order, connectors, lineage edges,
    gaps, and the plan (catalog, schema, language, wave, build mode, status)."""
    return projmod.get_project(get_provider(), project_id) or {"error": f"Unknown project '{project_id}'"}


def set_project_plan(project_id: str, catalog: str = "", schema: str = "",
                     language: str = "", wave: str = "", build_mode: str = "",
                     status: str = "") -> Dict[str, Any]:
    """Record decisions for a project. Empty arguments leave values unchanged.
    build_mode: ui (build in the console) | genie_code (hand off via intake docs).
    status: not started | intake ready | in progress | built | deployed | validated."""
    fields = {k: v for k, v in dict(catalog=catalog, schema=schema, language=language,
                                    wave=wave, build_mode=build_mode, status=status).items() if v}
    try:
        return projmod.save_plan(project_id, **fields)
    except ValueError as e:
        return {"error": str(e)}


def generate_intake_docs(project_id: str, workspace_root: str = "",
                         publish: bool = True) -> Dict[str, Any]:
    """Write REQUIREMENTS.md, DESIGN.md, project.json and GENIE_CODE_PROMPT.md
    for a project and publish them to <workspace_root>/<project_id> (default
    from config). These are the intake docs Genie Code builds the project from."""
    cfg = cfgmod.load_config()
    return intakemod.generate(get_provider(), project_id,
                              workspace_root=workspace_root or cfg.intake_workspace_root,
                              publish=publish, profile=cfg.databricks_profile or None)
