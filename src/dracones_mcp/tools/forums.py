"""`aisafety` toolset: LessWrong, AI Alignment Forum, EA Forum (all ForumMagnum),
plus recent items from curated AI-safety newsletters/blogs (RSS).

LessWrong and AF expose an agent-friendly markdown API (/api/search, /api/post/<id>,
/api/post/<id>/comments, /api/tag/<slug>, /api/latest…) and a GraphQL endpoint for
date-filtered listings. The EA Forum runs the same software, but its main site serves
scripts a bot checkpoint, which we never try to get around. Its operators run an official
read-only mirror for bots and agents, forum-bots.effectivealtruism.org (GraphQL, search
and pages, at most 1 request per second), so that's where EA Forum reads go. Links are
rewritten to forum.effectivealtruism.org, the address people should cite.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal

import feedparser
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from dracones_mcp.core import http, recency
from dracones_mcp.core.output import clip, read_html

TAGS = {"aisafety"}
RO = {"readOnlyHint": True, "openWorldHint": True}

Site = Literal["lesswrong", "alignmentforum", "eaforum"]
SITES: dict[str, str] = {
    "lesswrong": "https://www.lesswrong.com",
    "alignmentforum": "https://www.alignmentforum.org",
    "eaforum": "https://forum.effectivealtruism.org",
}


def site_key(site_or_host: str) -> str:
    s = site_or_host.lower()
    if s in SITES:
        return s
    if "alignmentforum" in s:
        return "alignmentforum"
    if "effectivealtruism" in s:
        return "eaforum"
    return "lesswrong"


def site_base(site_or_host: str) -> str:
    return SITES[site_key(site_or_host)]


# ---------------------------------------------------------------- EA Forum (official bot mirror)
EA_BOTS = "https://forum-bots.effectivealtruism.org"
EA_INTERVAL = 1.0  # its robots.txt asks for a crawl delay of 1 s


def official_url(url: str) -> str:
    """The forum's own address for a page given through a mirror (greaterwrong.com, the bot mirror)."""
    url = re.sub(r"^https?://ea\.greaterwrong\.com(?=/|$)", SITES["eaforum"], url)
    url = re.sub(r"^https?://(?:www\.)?greaterwrong\.com(?=/|$)", SITES["lesswrong"], url)
    return re.sub(rf"^{re.escape(EA_BOTS)}(?=/|$)", SITES["eaforum"], url)


def readable_url(url: str) -> str:
    """The address to fetch for a forum page: the bot mirror for the EA Forum."""
    return re.sub(r"^https?://(?:www\.|forum\.)?effectivealtruism\.org(?=/|$)",
                  lambda m: EA_BOTS if "forum." in m.group(0) else m.group(0), url)


def _ea_canonical(text: str) -> str:
    return text.replace(EA_BOTS, SITES["eaforum"])


async def _ea_post(path: str, body: Any, ttl: int) -> Any:
    return await http.request("POST", f"{EA_BOTS}{path}", json_body=body, cache_ttl=ttl, retries=2,
                              service="EA Forum", min_interval=EA_INTERVAL)


async def ea_graphql(query: str, ttl: int = 900) -> dict[str, Any]:
    data = await _ea_post("/graphql", {"query": query}, ttl)
    if data.get("errors"):
        raise http.UpstreamError(f"EA Forum GraphQL error: {data['errors'][0].get('message')}")
    return json.loads(_ea_canonical(json.dumps(data.get("data") or {})))


def _snippet(hit: dict[str, Any], n: int = 260) -> str:
    s = ((hit.get("_snippetResult") or {}).get("body") or {}).get("value") or hit.get("body") or ""
    s = re.sub(r"\s+", " ", re.sub(r"</?em>", "", s)).strip()
    return s[:n] + ("…" if len(s) > n else "")


def _ea_hit(kind: str, h: dict[str, Any]) -> str:
    base = SITES["eaforum"]
    day = (h.get("postedAt") or h.get("createdAt") or "")[:10]
    if kind == "posts":
        tags = ", ".join(t.get("name", "") for t in (h.get("tags") or [])[:4] if isinstance(t, dict))
        return (f"- [{h.get('title')}]({base}/posts/{h.get('objectID')}/{h.get('slug') or ''}) by "
                f"{h.get('authorDisplayName')} · karma {h.get('baseScore')} · {h.get('commentCount') or 0} comments · {day}"
                + (f" · {tags}" if tags else "") + f"\n  {_snippet(h)}")
    if kind == "comments":
        return (f"- [Comment on \"{h.get('postTitle')}\"]({base}/posts/{h.get('postId')}/{h.get('postSlug') or ''}"
                f"?commentId={h.get('objectID')}) by {h.get('authorDisplayName')} · karma {h.get('baseScore')} · {day}"
                f"\n  {_snippet(h)}")
    if kind == "tags":
        return f"- [{h.get('name')}]({base}/topics/{h.get('slug')}) · {h.get('postCount')} posts · tag slug `{h.get('slug')}`"
    if kind == "users":
        return f"- [{h.get('displayName')}]({base}/users/{h.get('slug')}) · karma {h.get('karma')}"
    return f"- [{h.get('title')}]({base}/s/{h.get('objectID')}) by {h.get('authorDisplayName')} · {day}"


async def ea_search(query: str, kind: str | None, limit: int, page: int) -> str:
    kinds = [kind] if kind else ["posts", "comments", "tags", "users", "sequences"]
    try:
        data = await _ea_post("/api/search", {
            "options": {"emptyStringSearchResults": "default"},
            "queries": [{"indexName": f"test_{k}", "params": {"query": query, "hitsPerPage": limit, "page": page}}
                        for k in kinds]}, 900)
    except http.UnreachableError as e:
        raise http.UnreachableError(f"{e} Meanwhile, run this with your own web search: "
                                    f"site:forum.effectivealtruism.org {query} (then forum_post reads the posts, from "
                                    "an archived copy if needed).", e.status) from None
    out = []
    for k, res in zip(kinds, data):
        hits = res.get("hits") or []
        rows = "\n".join(_ea_hit(k, h) for h in hits) or "(none)"
        out.append(f"## {k.capitalize()} ({len(hits)} of {res.get('nbHits', len(hits))}, page {page})\n{rows}")
    return "\n\n".join(out)


async def _ea_archived(ref: str, why: Exception) -> str:
    """The Internet Archive's copy of a post, for when the official mirror is down."""
    url = f"{SITES['eaforum']}/posts/{ref}"
    try:
        raw = await http.fetch_raw(f"https://web.archive.org/web/2id_/{url}")
    except ToolError:
        raise http.UnreachableError(f"{why} There's no archived copy of {url} either. Look for the post with your own "
                                    "web search.") from None
    doc = await asyncio.to_thread(read_html, raw.text, url)
    day = m.group(1) if (m := re.search(r"/web/(\d{8})", raw.url)) else ""
    copied = f"{day[:4]}-{day[4:6]}-{day[6:]}" if day else "an unknown day"
    return (f"# {doc['title']}\n{url}\nPosted {doc.get('published') or 'on an unknown date'}\n_Note: the EA Forum's "
            f"mirror for agents was unreachable, so this is the Internet Archive's copy, saved {copied}. Karma and newer "
            f"comments are missing._\n\n{doc['text']}")


async def ea_post(ref: str, ttl: int = 3600) -> str:
    """One EA Forum post as markdown."""
    try:
        return await _ea_post_live(ref, ttl)
    except http.UnreachableError as e:
        if not re.fullmatch(r"[A-Za-z0-9]{17}", ref):
            raise
        return await _ea_archived(ref, e)


async def _ea_post_live(ref: str, ttl: int) -> str:
    if not re.fullmatch(r"[A-Za-z0-9]{17}", ref):
        rows = (await ea_graphql(f'{{ posts(input:{{terms:{{view:"slugPost", slug:{json.dumps(ref)}}}}})'
                                 "{ results { _id } } }")).get("posts") or {}
        if not rows.get("results"):
            raise http.UpstreamError(f"No EA Forum post with the slug {ref!r}. Give the post's URL or 17-character id.", 404)
        ref = rows["results"][0]["_id"]
    data = await ea_graphql(
        f'{{ post(input:{{selector:{{_id:"{ref}"}}}}){{ result {{ _id title slug baseScore commentCount postedAt '
        "user { displayName } coauthors { displayName } tags { name } contents { markdown } } } }", ttl)
    p = (data.get("post") or {}).get("result")
    if not p:
        raise http.UpstreamError(f"No EA Forum post with the id {ref!r}.", 404)
    who = ", ".join(u["displayName"] for u in [p.get("user"), *(p.get("coauthors") or [])] if u and u.get("displayName"))
    head = [f"# {p.get('title')}",
            f"{SITES['eaforum']}/posts/{p['_id']}/{p.get('slug') or ''}",
            f"By {who or 'unknown'} · {(p.get('postedAt') or '')[:10]} · karma {p.get('baseScore')} · "
            f"{p.get('commentCount') or 0} comments"]
    if p.get("tags"):
        head.append("Tags: " + ", ".join(t["name"] for t in p["tags"]))
    return "\n".join(head) + "\n\n" + ((p.get("contents") or {}).get("markdown") or "(no body)")


async def ea_comments(ref: str, sort: str, limit: int, ttl: int = 1800) -> str:
    view = {"top": "postCommentsTop", "new": "postCommentsNew", "old": "postCommentsOld"}[sort]
    data = await ea_graphql(
        f'{{ comments(input:{{terms:{{view:"{view}", postId:"{ref}", limit:{int(limit)}}}}}){{ results {{ _id postedAt '
        "baseScore parentCommentId user { displayName } contents { markdown } } } }", ttl)
    rows = (data.get("comments") or {}).get("results") or []
    return "\n\n".join(
        f"### {(c.get('user') or {}).get('displayName')} · karma {c.get('baseScore')} · {(c.get('postedAt') or '')[:10]}"
        f"{' · reply' if c.get('parentCommentId') else ''}\n{(c.get('contents') or {}).get('markdown') or ''}"
        for c in rows) or "(no comments)"


async def ea_tag(slug: str, limit: int) -> str:
    q = (f'{{ tags(input:{{terms:{{view:"tagBySlug", slug:{json.dumps(slug)}}}}}){{ results {{ _id name postCount '
         "description { markdown } } } }")
    tags = ((await ea_graphql(q, 3600)).get("tags") or {}).get("results") or []
    if not tags:
        raise http.UpstreamError(f"No EA Forum topic with the slug {slug!r}. Find it with "
                                 "forum_search(site='eaforum', type='tags').")
    t = tags[0]
    data = await ea_graphql(
        f'{{ posts(input:{{terms:{{view:"tagRelevance", tagId:"{t["_id"]}", limit:{int(limit)}}}}}){{ results {{ '
        "title pageUrl baseScore postedAt user { displayName } } } }", 3600)
    rows = (data.get("posts") or {}).get("results") or []
    return (f"# {t['name']} ({t.get('postCount')} posts)\n{((t.get('description') or {}).get('markdown') or '')[:1200]}\n\n"
            + "\n".join(f"- [{r['title']}]({r['pageUrl']}) by {(r.get('user') or {}).get('displayName')} · karma "
                        f"{r.get('baseScore')} · {(r.get('postedAt') or '')[:10]}" for r in rows))


# ---------------------------------------------------------------- one entry point per task
async def read_post(site: str, ref: str, ttl: int = 3600) -> str:
    if site == "eaforum":
        return await ea_post(ref, ttl)
    return await forum_markdown(site, f"/api/post/{ref}", {"compact": 1}, ttl=ttl)


async def find_post(post: str, site: str | None) -> tuple[str, str, str]:
    """(site, ref, markdown). A bare id or slug doesn't say which forum it's from, so if
    LessWrong doesn't have it, the EA Forum is tried, and the other way round for a wrong `site`."""
    post = official_url(post.strip())
    named = next((s for s, base in SITES.items() if base.split("//")[1].removeprefix("www.") in post), None)
    first, ref = named or site or "lesswrong", _post_ref(post)
    try:
        return first, ref, await read_post(first, ref)
    except http.UpstreamError as e:
        if named or e.status != 404:
            raise
        other = "lesswrong" if first == "eaforum" else "eaforum"
        try:
            return other, ref, await read_post(other, ref)
        except http.UpstreamError:
            raise http.UpstreamError(f"Neither LessWrong nor the EA Forum has a post {ref!r}. Find it with "
                                     "forum_search(site='both').", 404) from None


async def search_site(site: str, query: str, kind: str | None, limit: int, page: int) -> str:
    if site == "eaforum":
        return _mark_old(await ea_search(query, kind, limit, page))
    params = {"search": query, "limit": limit, "page": page} | ({"type": kind} if kind else {})
    return _mark_old(await forum_markdown(site, "/api/search", params))


def _mark_old(md: str) -> str:
    """Say how old a result is next to its date, as the other search tools do."""
    def one(m: re.Match[str]) -> str:
        old = recency.age_text(m[2])
        return f"{m[0]} (STALE: {old})" if old else m[0]

    return re.sub(r"^(- \[.*(?:date: |· ))(\d{4}-\d\d-\d\d)(?: [\d:]+Z)?", one, md, flags=re.MULTILINE)


# lesswrong.com and alignmentforum.org are one database behind two front ends. AF's
# post, comment and search endpoints return every LessWrong item (not only AF posts),
# so when lesswrong.com is down (it has stalled TLS handshakes for hours) we read
# through AF. AF's listings (top/new, tags, curated) only show AF posts, so results
# served that way carry a note saying so.
_MIRROR = {"lesswrong": "alignmentforum"}
_DOWN_FOR = 600.0  # after a failure, go straight to the mirror for this long
_down_until: dict[str, float] = {}


async def _with_mirror(site: str, call: Any) -> tuple[Any, bool]:
    """Run call(site); if the site is unreachable and has a mirror, run call(mirror).
    Returns (result, served_by_mirror)."""
    mirror = _MIRROR.get(site)
    if mirror and _down_until.get(site, 0.0) > time.monotonic():
        return await call(mirror), True
    try:
        return await call(site), False
    except http.UnreachableError:
        if not mirror:
            raise
        _down_until[site] = time.monotonic() + _DOWN_FOR
        return await call(mirror), True


def _mirror_note(full: bool) -> str:
    note = ("lesswrong.com was unreachable, so this came from www.alignmentforum.org, "
            "which shares LessWrong's database. Links point to lesswrong.com for citing; "
            "the same path on www.alignmentforum.org works too.")
    if not full:
        note += (" This listing view only includes Alignment Forum posts, a subset of "
                 "LessWrong. Use forum_search for broader coverage until lesswrong.com is back.")
    return note


def _absolutize(md: str, base: str) -> str:
    """Turn the API's relative links into canonical human URLs (good for citing)."""
    md = re.sub(r"\]\(/api/post/([A-Za-z0-9]{17})\)", rf"]({base}/posts/\1)", md)
    md = re.sub(r"\]\(/api/post/([^)\s]+)\)", rf"]({base}/api/post/\1)", md)
    return re.sub(r"\]\(/(?!/)", f"]({base}/", md)


def _post_ref(post: str) -> str:
    """Accept an id, slug, or full URL; return what /api/post/<ref> expects."""
    m = re.search(r"/posts/([A-Za-z0-9]{17})", post)
    if m:
        return m.group(1)
    m = re.search(r"/api/post/([^/?#\s]+)", post)
    if m:
        return m.group(1)
    return post.strip().strip("/")


async def forum_markdown(site: str, path: str, params: dict[str, Any] | None = None, ttl: int = 900) -> str:
    """GET a markdown API path. `site` may be a site key or a hostname."""
    site = site_key(site)
    retries = 1 if site in _MIRROR else 3  # fail over fast when there's somewhere to go

    async def call(s: str) -> str:
        return await http.get_text(f"{SITES[s]}{path}", params=params, cache_ttl=ttl,
                                   service=f"{s} API", retries=retries)

    text, mirrored = await _with_mirror(site, call)
    text = _absolutize(text, SITES[site])
    if mirrored:
        full = path.startswith(("/api/post/", "/api/search"))
        text += f"\n\n---\n_Note: {_mirror_note(full)}_"
    return text


async def forum_graphql(site: str, query: str, ttl: int = 900) -> dict[str, Any]:
    """POST a GraphQL query. If it was served by a mirror, the result has `_mirror_note`."""
    site = site_key(site)
    if site == "eaforum":
        return await ea_graphql(query, ttl)
    retries = 1 if site in _MIRROR else 3

    async def call(s: str) -> Any:
        return await http.request("POST", f"{SITES[s]}/graphql", json_body={"query": query},
                                  cache_ttl=ttl, service=f"{s} GraphQL", retries=retries)

    data, mirrored = await _with_mirror(site, call)
    if data.get("errors"):
        raise http.UpstreamError(f"{site} GraphQL error: {data['errors'][0].get('message')}")
    out = data.get("data") or {}
    if mirrored:
        out["_mirror_note"] = _mirror_note(full=False)
    return out


# ---------------------------------------------------------------- RSS feeds
async def _fetch_feed(entry: dict[str, Any], since: datetime, query: str | None) -> list[dict[str, Any]]:
    try:
        raw = await http.get_text(entry["rss"], cache_ttl=1800, service=entry["id"], retries=1)
    except ToolError as e:
        return [{"source": entry["id"], "error": str(e)[:200]}]
    feed = feedparser.parse(raw)
    out = []
    q = [w.lower() for w in (query or "").split() if len(w) > 2]
    for it in feed.entries:
        ts = it.get("published_parsed") or it.get("updated_parsed")
        dt = datetime(*ts[:6], tzinfo=timezone.utc) if ts else None
        if dt and dt < since:
            continue
        summary = re.sub(r"<[^>]+>", " ", it.get("summary", "") or "")
        summary = re.sub(r"\s+", " ", summary).strip()
        hay = f"{it.get('title', '')} {summary}".lower()
        if q and not any(w in hay for w in q):
            continue
        out.append({
            "source": entry["name"],
            "title": it.get("title"),
            "url": it.get("link"),
            "published": dt.isoformat() if dt else None,
            "summary": summary[:400],
        })
    return out


def register(mcp: FastMCP) -> None:
    @mcp.tool(tags=TAGS, annotations=RO)
    async def forum_search(
        query: str,
        site: Annotated[
            Site | Literal["both"],
            "'both' searches LessWrong and the EA Forum in parallel. AF posts also appear on LessWrong",
        ] = "lesswrong",
        type: Annotated[
            Literal["posts", "comments", "tags", "users", "sequences"] | None,
            "Restrict to one result type; omit for all types",
        ] = "posts",
        limit: Annotated[int, "Results per type (max 20)"] = 10,
        page: Annotated[int, "Zero-based page"] = 0,
    ) -> str:
        """Keyword search on LessWrong, the AI Alignment Forum, or the EA Forum (read through
        its official mirror for agents). The EA Forum is a separate site and database
        (forum.effectivealtruism.org), so LessWrong results never include it: use
        site="eaforum" or "both". Results show title, author, karma and date, with links. Karma is a rough quality signal.
        Use forum_post to read a result. Use forum_list to get recent or top posts by
        date range."""
        limit = min(max(limit, 1), 20)
        if site != "both":
            return clip(await search_site(site, query, type, limit, page), 12_000)

        async def one(s: str) -> str:
            try:
                return clip(await search_site(s, query, type, limit, page), 7_000)
            except ToolError as e:  # one site down: keep the other's results
                return f"(search failed: {e})"

        lw, ea = await asyncio.gather(one("lesswrong"), one("eaforum"))
        return f"# LessWrong (incl. Alignment Forum)\n\n{lw}\n\n# EA Forum\n\n{ea}"

    @mcp.tool(tags=TAGS, annotations=RO)
    async def forum_post(
        post: Annotated[str, "Post URL, 17-char id, or slug"],
        site: Annotated[Site | None, "Inferred from the URL if omitted"] = None,
        include_comments: bool = False,
        comment_sort: Literal["top", "new", "old"] = "top",
        comment_limit: int = 20,
        max_chars: int = 20_000,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Read a forum post as markdown (metadata, tags, body), optionally with its
        top comments. Comments are often where the sharpest critiques and
        counter-arguments are."""
        site, ref, body = await find_post(post, site)  # type: ignore[assignment]
        day = m.group(1) if (m := re.search(r"\b(20\d\d-\d\d-\d\d)", body[:1500])) else None
        out: dict[str, Any] = {
            "site": site,
            **({"published": day} if day else {}),
            **({"age_note": note} if (note := recency.age_note(day)) else {}),
            "total_chars": len(body),
            "content": clip(body[offset:], max_chars),
            "has_more": offset + max_chars < len(body),
        }
        if include_comments:
            if site == "eaforum":
                m = re.search(r"/posts/([A-Za-z0-9]{17})/", body)  # the id, when the post was given as a slug
                comments = await ea_comments(m.group(1) if m else ref, comment_sort, comment_limit)
            else:
                comments = await forum_markdown(
                    site, f"/api/post/{ref}/comments", {"sort": comment_sort, "limit": comment_limit}, ttl=1800
                )
            out["comments"] = clip(comments, 15_000)
        return out

    @mcp.tool(tags=TAGS, annotations=RO)
    async def forum_list(
        site: Site = "lesswrong",
        view: Annotated[
            Literal["top", "new", "curated", "tag"],
            "top/new over a date range, curated picks, or posts under a tag",
        ] = "top",
        after: Annotated[str | None, "YYYY-MM-DD (top/new only)"] = None,
        before: Annotated[str | None, "YYYY-MM-DD (top/new only)"] = None,
        tag: Annotated[str | None, "Tag slug for view='tag', e.g. 'ai-persuasion', 'ai-governance'"] = None,
        min_karma: int | None = None,
        limit: int = 20,
    ) -> Any:
        """List forum posts: most upvoted or newest in a date window (for 'what did
        the community discuss this month'), curated posts, or posts under a tag."""
        if view == "tag":
            if not tag:
                raise ToolError("view='tag' needs tag (slug).")
            return clip(await (ea_tag(tag, limit) if site == "eaforum" else
                               forum_markdown(site, f"/api/tag/{tag}", ttl=3600)), 15_000)
        if view == "curated" and site != "eaforum":
            return clip(await forum_markdown(site, "/api/curated", {"limit": limit}), 12_000)
        terms = [f'view: "{view}"', f"limit: {min(limit, 100)}"]
        if after:
            terms.append(f'after: "{after}"')
        if before:
            terms.append(f'before: "{before}"')
        if min_karma is not None:
            terms.append(f"karmaThreshold: {int(min_karma)}")
        q = (
            "{ posts(input:{terms:{" + ", ".join(terms) + "}}){ results { _id title pageUrl baseScore "
            "postedAt commentCount user { displayName } tags { name } } } }"
        )
        data = await forum_graphql(site, q)
        rows = (data.get("posts") or {}).get("results") or []
        note = {"note": data["_mirror_note"]} if "_mirror_note" in data else {}
        return {"site": site, **note, "count": len(rows), "posts": [
            {"title": r["title"], "url": r.get("pageUrl"), "karma": r.get("baseScore"),
             "date": (day := (r.get("postedAt") or "")[:10]), "comments": r.get("commentCount"),
             **({"stale": old} if (old := recency.age_text(day)) else {}),
             "author": (r.get("user") or {}).get("displayName"),
             "tags": [t["name"] for t in (r.get("tags") or [])][:6]}
            for r in rows
        ]}

    @mcp.tool(tags=TAGS, annotations=RO)
    async def feeds_recent(
        sources: Annotated[
            list[str] | None,
            "Source ids from find_sources (those with rss). Omit for all curated AI-safety/AI-policy feeds",
        ] = None,
        days: int = 14,
        query: Annotated[str | None, "Only keep items whose title/summary contains any of these words"] = None,
        limit: int = 40,
    ) -> dict[str, Any]:
        """Latest posts from curated AI-safety/AI-policy newsletters and blogs
        (AI Safety Newsletter, Transformer, Import AI, Zvi, Obsolete, Epoch, ControlAI,
        Techmeme…). Good for 'what happened recently' and finding fresh framings."""
        from dracones_mcp.tools.core_tools import load_sources

        feeds = [s for s in load_sources() if s.get("rss")]
        if sources:
            wanted = {s.lower() for s in sources}
            feeds = [f for f in feeds if f["id"] in wanted]
            if not feeds:
                raise ToolError("None of those ids has an RSS feed. Use find_sources to see ids.")
        since = datetime.now(timezone.utc) - timedelta(days=days)
        results = await asyncio.gather(*[_fetch_feed(f, since, query) for f in feeds])
        items = [i for r in results for i in r if "error" not in i]
        errors = [i for r in results for i in r if "error" in i]
        items.sort(key=lambda x: x.get("published") or "", reverse=True)
        return {"count": len(items), "items": items[:limit], "feed_errors": errors}
