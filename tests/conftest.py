"""Keep tests off the developer's real local state and config files."""

import pytest

from pseudo_domo_mcp.core import config as cfgmod
from pseudo_domo_mcp.core import store


@pytest.fixture(autouse=True)
def _isolated_state(tmp_path, monkeypatch):
    ls = store.LocalStore(str(tmp_path / "state.json"))
    monkeypatch.setattr(store, "get_store", lambda: ls)
    monkeypatch.setattr(cfgmod, "_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setenv("PSEUDO_DOMO_SNAPSHOT_ASYNC", "0")
    # Tests assume the small fixture tenant unless they build another provider
    # directly; never inherit a source chosen in a local console session.
    monkeypatch.setenv("PSEUDO_DOMO_PROVIDER", "fixture")
    from pseudo_domo_mcp.core.domo_client import get_provider
    get_provider.cache_clear()
    yield ls
    get_provider.cache_clear()
