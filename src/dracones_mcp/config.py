"""Runtime configuration, read from environment variables and `.env` files.

Every key is optional. A tool whose key is missing still shows up, but explains
what to configure when called. That lets the LLM tell the user exactly what's missing.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

HOME_DIR = Path.home() / ".dracones-mcp"

ALL_TOOLSETS = ("core", "aisafety", "research", "media", "social", "surveys")
DEFAULT_TOOLSETS = ",".join(ALL_TOOLSETS)
ALL_PROXIES = ("scite", "consensus", "apify", "influencers_club", "playwright", "paper_search", "semantic_scholar")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(HOME_DIR / ".env"), ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    # --- What to expose -------------------------------------------------
    toolsets: str = Field(DEFAULT_TOOLSETS, alias="DRACONES_TOOLSETS")
    proxies: str = Field("", alias="DRACONES_PROXIES")
    data_dir: Path = Field(HOME_DIR, alias="DRACONES_DATA_DIR")

    # --- Spending guard ---------------------------------------------------
    cost_confirm_usd: float = Field(0.10, alias="DRACONES_COST_CONFIRM_USD")
    session_budget_usd: float = Field(2.00, alias="DRACONES_SESSION_BUDGET_USD")

    # --- Free / optional keys ---------------------------------------------
    # OpenAlex works without a key on a small shared budget; a free key raises it.
    openalex_api_key: str | None = Field(None, alias="OPENALEX_API_KEY")
    semantic_scholar_api_key: str | None = Field(None, alias="SEMANTIC_SCHOLAR_API_KEY")
    # Optional contact email for "polite pool" APIs (Crossref). Never sent unless set.
    contact_email: str | None = Field(None, alias="DRACONES_CONTACT_EMAIL")

    # --- Paid services ------------------------------------------------------
    xai_api_key: str | None = Field(None, alias="XAI_API_KEY")
    xai_model: str = Field("grok-4.7", alias="XAI_MODEL")
    scrapecreators_api_key: str | None = Field(None, alias="SCRAPECREATORS_API_KEY")
    apify_token: str | None = Field(None, alias="APIFY_TOKEN")
    expected_parrot_api_key: str | None = Field(None, alias="EXPECTED_PARROT_API_KEY")
    influencers_club_api_key: str | None = Field(None, alias="INFLUENCERS_CLUB_API_KEY")

    # --- Surveys (EDSL) ------------------------------------------------------
    edsl_default_models: str = Field(
        "gpt-4o-mini,claude-haiku-5-5", alias="DRACONES_EDSL_MODELS"
    )

    # --- Claim checker (verify_citation's `claim`) -----------------------------
    # auto: the `claude` CLI on the user's subscription when started by Claude Code,
    # else the Anthropic API if ANTHROPIC_API_KEY is set, else no claim check.
    checker: str = Field("auto", alias="DRACONES_CHECKER")  # auto | claude-cli | api | off
    checker_model: str = Field("claude-haiku-5-5", alias="DRACONES_CHECKER_MODEL")
    anthropic_api_key: str | None = Field(None, alias="ANTHROPIC_API_KEY")

    # --- PaperQA2 --------------------------------------------------------------
    paperqa_llm: str | None = Field(None, alias="PQA_LLM")

    # --- Proxies -----------------------------------------------------------------
    apify_actors: str = Field(
        "clockworks/tiktok-scraper,clockworks/tiktok-comments-scraper,"
        "apify/instagram-scraper,apify/facebook-posts-scraper,"
        "trudax/reddit-scraper-lite,apify/google-trends-scraper",
        alias="DRACONES_APIFY_ACTORS",
    )
    playwright_mcp_package: str = Field("@playwright/mcp@latest", alias="DRACONES_PLAYWRIGHT_PACKAGE")
    # Optional comma-separated allowlists of upstream tool names per proxy
    # (before namespacing). Empty = expose every tool the vendor offers.
    proxy_tools_scite: str = Field("", alias="DRACONES_PROXY_TOOLS_SCITE")
    proxy_tools_consensus: str = Field("", alias="DRACONES_PROXY_TOOLS_CONSENSUS")
    proxy_tools_apify: str = Field("", alias="DRACONES_PROXY_TOOLS_APIFY")
    proxy_tools_influencers_club: str = Field("", alias="DRACONES_PROXY_TOOLS_INFLUENCERS_CLUB")
    # Read-oriented default: no arbitrary JS, uploads, or form-filling.
    proxy_tools_playwright: str = Field(
        "browser_navigate,browser_navigate_back,browser_snapshot,browser_click,browser_type,"
        "browser_press_key,browser_wait_for,browser_tabs,browser_take_screenshot,browser_find,browser_close",
        alias="DRACONES_PROXY_TOOLS_PLAYWRIGHT",
    )
    # paper-search-mcp: biomedical / public-health and open-access indexes that complement
    # OpenAlex (Europe PMC, PubMed, DOAJ, OpenAIRE) plus arXiv full text. Tested 2026-12-01:
    # SSRN, CORE, BASE, DBLP, CiteSeerX returned nothing and Zenodo/HAL crashed, so they're off.
    # Left out on purpose: Sci-Hub (download_scihub, and download_with_fallback, which tries
    # Sci-Hub by default) and Google Scholar scraping (also reached via search_papers' default
    # sources="all"), which Scholar's terms forbid.
    proxy_tools_paper_search: str = Field(
        "search_europepmc,search_pubmed,search_doaj,search_openaire,search_arxiv,read_arxiv_paper",
        alias="DRACONES_PROXY_TOOLS_PAPER_SEARCH",
    )
    # s2-mcp-server: only what papers_search doesn't already do (full-text snippets,
    # exact title match, recommendations).
    proxy_tools_semantic_scholar: str = Field(
        "semantic_scholar_snippet_search,semantic_scholar_match_paper,"
        "semantic_scholar_recommendations,semantic_scholar_multi_recommend",
        alias="DRACONES_PROXY_TOOLS_SEMANTIC_SCHOLAR",
    )
    paper_search_mcp_package: str = Field("paper-search-mcp", alias="DRACONES_PAPER_SEARCH_PACKAGE")
    semantic_scholar_mcp_package: str = Field("s2-mcp-server", alias="DRACONES_S2_MCP_PACKAGE")

    # ---------------------------------------------------------------------------
    @property
    def enabled_toolsets(self) -> set[str]:
        raw = {t.strip().lower() for t in self.toolsets.split(",") if t.strip()}
        if "all" in raw:
            return set(ALL_TOOLSETS)
        return raw | {"core"}  # core is always on

    @property
    def enabled_proxies(self) -> set[str]:
        raw = {p.strip().lower() for p in self.proxies.split(",") if p.strip()}
        if "all" in raw:
            return set(ALL_PROXIES)
        return raw

    def proxy_allowlist(self, name: str) -> set[str]:
        raw = getattr(self, f"proxy_tools_{name}", "") or ""
        return {t.strip() for t in raw.split(",") if t.strip()}

    @property
    def cache_path(self) -> Path:
        return self.data_dir / "cache.sqlite"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def papers_dir(self) -> Path:
        return self.data_dir / "papers"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    s = Settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    return s


def reset_settings() -> None:
    """For tests: forget the cached settings so env changes take effect."""
    get_settings.cache_clear()
