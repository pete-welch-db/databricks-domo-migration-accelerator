"""Seed the demo tenant into the state store as the latest snapshot.

    python -m pseudo_domo_mcp.demo.seed            # only if no snapshot exists
    python -m pseudo_domo_mcp.demo.seed --force    # overwrite the latest pointer

In an App the store is Lakebase, so the MCP server (snapshot mode) and the
console read the demo estate exactly as they would a customer's scan.
"""

from __future__ import annotations

import argparse
import json
from typing import Any, Dict, Optional

from ..core import snapshot


def seed_demo_snapshot(force: bool = False, seed: int = 7) -> Optional[Dict[str, Any]]:
    """Save the generated demo tenant via `core.snapshot.save`.

    Returns the new index row, or the existing one untouched when a snapshot
    is already stored and `force` is False."""
    existing = snapshot.latest_index()
    if existing and not force:
        return existing
    from .tenant_gen import generate_tenant
    return snapshot.save(generate_tenant(seed))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Seed the demo Domo tenant as the latest snapshot.")
    ap.add_argument("--force", action="store_true", help="save even if a snapshot already exists")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args(argv)
    print(json.dumps(seed_demo_snapshot(force=args.force, seed=args.seed), indent=2))


if __name__ == "__main__":
    main()
