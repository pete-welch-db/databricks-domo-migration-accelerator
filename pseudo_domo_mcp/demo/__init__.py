"""Demo tenant: a seeded, realistic synthetic Domo estate for demos.

`tenant_gen.generate_tenant()` builds a fictional manufacturer's Domo tenant
(pages, cards, Beast Modes, Magic ETL / SQL DataFlows, datasets, connectors,
90 days of usage and run history) in exactly the snapshot shape the console
saves to Lakebase, so a demo runs on it like a real customer estate.
`seed.seed_demo_snapshot()` stores it as the latest snapshot.
"""

from .tenant_gen import generate_tenant  # noqa: F401
