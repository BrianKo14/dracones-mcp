import pytest

from dracones_mcp import config
from dracones_mcp.core import coverage, http
from dracones_mcp.core.cost import reset_state


@pytest.fixture(autouse=True)
def isolated_env(request, tmp_path, monkeypatch):
    """Each test gets its own data dir (cache, logs). Offline tests also get no real
    API keys; live tests (-m live) keep the keys from your environment / .env."""
    live = request.node.get_closest_marker("live") is not None
    monkeypatch.setenv("DRACONES_DATA_DIR", str(tmp_path))
    if live:
        yield
        return
    for k in ("XAI_API_KEY", "SCRAPECREATORS_API_KEY", "APIFY_TOKEN", "EXPECTED_PARROT_API_KEY",
              "OPENALEX_API_KEY", "SEMANTIC_SCHOLAR_API_KEY", "DRACONES_PROXIES", "DRACONES_TOOLSETS",
              "ANTHROPIC_API_KEY", "CLAUDECODE", "DRACONES_CHECKER"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.chdir(tmp_path)  # don't pick up the repo's .env
    monkeypatch.setattr(config, "HOME_DIR", tmp_path)
    config.reset_settings()
    http.cache.reset()
    reset_state()
    coverage.reset()
    yield
    http.cache.reset()
    config.reset_settings()
