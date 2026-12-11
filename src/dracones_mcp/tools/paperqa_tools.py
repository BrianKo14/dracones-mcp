"""`research` add-on, only when PaperQA2 is installed: download open-access PDFs
into a local library, and ask PaperQA2 for cited, synthesized answers over it.
Without PaperQA2 neither tool is registered: fetch_page already reads OA PDFs.

PaperQA2 does careful retrieval plus summarization over full texts, not just
abstracts. It runs its own LLM calls through LiteLLM, so it works with any
provider: set PQA_LLM, e.g. "claude-sonnet-5-5" or "gpt-4.1", plus that provider's key.
Install with `uv sync --extra paperqa`.
"""

from __future__ import annotations

import importlib.util
import re
from typing import Annotated, Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from dracones_mcp.config import get_settings
from dracones_mcp.core import http
from dracones_mcp.core.output import clip, stdout_to_stderr

TAGS = {"research"}


def _safe_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s)[:120]


def register(mcp: FastMCP) -> None:
    if importlib.util.find_spec("paperqa") is None:
        return

    @mcp.tool(tags=TAGS, annotations={"openWorldHint": True})
    async def paper_download(
        paper: Annotated[str, "DOI, OpenAlex W-id, arXiv id, or a direct PDF URL"],
    ) -> dict[str, Any]:
        """Save a paper's open-access PDF into the local library
        (~/.dracones-mcp/papers), for paperqa_ask or for the team to read.
        Paywalled papers can't be fetched: ask a human via request_human."""
        from dracones_mcp.tools.papers import openalex_get

        if paper.lower().startswith("http") and paper.lower().endswith(".pdf"):
            pdf_url, title = paper, paper.rsplit("/", 1)[-1]
        else:
            w = await openalex_get(paper)
            pdf_url, title = w.get("oa_pdf"), w.get("title") or paper
            if not pdf_url:
                raise ToolError(f"No open-access PDF known for {paper!r} ({title}). "
                                "Try the landing page with fetch_page, or request_human for a copy.")
        resp = await http.client().get(pdf_url)
        if resp.status_code >= 400 or not resp.content.startswith(b"%PDF"):
            raise ToolError(f"Download didn't return a PDF (HTTP {resp.status_code}) from {pdf_url}. "
                            "The publisher may block automated downloads: use request_human.")
        d = get_settings().papers_dir
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{_safe_name(title)}.pdf"
        path.write_bytes(resp.content)
        return {"saved": str(path), "title": title, "source": pdf_url, "bytes": len(resp.content)}

    @mcp.tool(tags=TAGS, annotations={"openWorldHint": True})
    async def paperqa_ask(
        question: Annotated[str, "A specific research question"],
        max_chars: int = 8000,
    ) -> dict[str, Any]:
        """Answer a research question from the full texts of the PDFs in the local
        library (PaperQA2: retrieval, evidence summaries, cited answer). Fill the
        library with paper_download first. Slower and pricier than papers_search, but
        grounded in full texts with page-level citations."""
        from paperqa import Settings, agent_query

        s = get_settings()
        pdir = s.papers_dir
        if not pdir.exists() or not any(pdir.glob("*.pdf")):
            raise ToolError(f"No PDFs in {pdir}. Use paper_download first.")
        kwargs: dict[str, Any] = {}
        if s.paperqa_llm:
            kwargs.update(llm=s.paperqa_llm, summary_llm=s.paperqa_llm)
        try:
            settings = Settings(agent={"index": {"paper_directory": str(pdir)}}, **kwargs)
        except Exception:
            settings = Settings(paper_directory=str(pdir), **kwargs)
        with stdout_to_stderr():
            resp = await agent_query(query=question, settings=settings)
        session = getattr(resp, "session", resp)
        answer = getattr(session, "formatted_answer", None) or getattr(session, "answer", "")
        return {"answer": clip(str(answer), max_chars), "library": str(pdir)}
