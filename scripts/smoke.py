"""Manual smoke test: call one tool per toolset and print the first lines of each result.

    uv run python scripts/smoke.py
"""
import asyncio, json
from fastmcp import Client
from dracones_mcp.server import build_server

CALLS = [
 ("find_sources", {"topic": "public opinion polling AI", "limit": 3}),
 ("get_guide", {}),
 ("forum_search", {"query": "AI risk messaging public", "limit": 3}),
 ("forum_post", {"post": "https://www.lesswrong.com/posts/5cWtwATHL6KyzChck/risks-from-ai-persuasion", "include_comments": True, "comment_limit": 2, "max_chars": 500}),
 ("forum_list", {"view": "top", "after": "2026-11-01", "before": "2026-11-30", "limit": 3}),
 ("forum_search", {"query": "AI polling", "site": "eaforum", "limit": 2}),
 ("forum_search", {"query": "AI polling", "site": "both", "limit": 2}),
 ("org_search", {"query": "superintelligence poll", "kind": "polling", "limit": 5}),
 ("org_search", {"query": "AI safety index", "sources": ["fli"], "limit": 3}),
 ("fetch_page", {"url": "https://futureoflife.org/wp-content/uploads/2025/10/FLI-Advanced-AI-Survey-Analysis-BG25-140.pdf", "find": "Expert-level"}),
 ("feeds_recent", {"days": 5, "query": "superintelligence", "limit": 3}),
 ("papers_search", {"query": "durability of persuasion effects survey experiment", "field": "social_sciences", "limit": 3}),
 ("paper", {"paper": "10.1073/pnas.1813932116", "citations": "citing", "limit": 2}),
 ("verify_citation", {"title": "Persuasion in Parallel", "first_author": "Coppock"}),
 ("verify_citation", {"title": "The Durable Effects of Fear Appeals on AI Risk Attitudes Among Rural Voters", "year": 2024}),
 ("news_search", {"query": "\"AI safety\" sourcecountry:US", "days": 7, "limit": 3}),
 ("video_search", {"query": "Dario Amodei interview risk", "limit": 3}),
 ("fetch_page", {"url": "https://safe.ai/statement-on-ai-risk", "max_chars": 600}),
 ("verify_quote", {"quote": "Mitigating the risk of extinction from AI should be a global priority alongside other societal-scale risks such as pandemics and nuclear war", "url": "https://safe.ai/statement-on-ai-risk"}),
 ("social_fetch", {"platform": "tiktok", "search": "search"}),
 ("social_fetch", {"endpoint": "/v1/tiktok/search/keyword", "params": {"query": "AI"}}),
 ("x_search", {"request": "test"}),
 ("services", {"action": "spend"}),
 ("sources_retrieved", {"limit": 5}),
]

async def main():
    async with Client(build_server()) as c:
        for name, args in CALLS:
            try:
                r = await c.call_tool(name, args, raise_on_error=False)
                txt = r.content[0].text if r.content else json.dumps(r.structured_content)
                print(f"\n### {name} {'ERROR' if r.is_error else 'ok'}\n{txt[:700]}")
            except Exception as e:
                print(f"\n### {name} EXC {type(e).__name__}: {e}"[:800])
asyncio.run(main())
