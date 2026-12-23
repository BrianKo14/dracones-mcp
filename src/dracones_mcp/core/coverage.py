"""What this session has searched, opened and left unread.

Two failures this guards against: stopping after a few tidy tool results as if they were
the whole field, and citing somebody's summary of a poll when the topline was one click
away. The provenance middleware feeds every call in; `research_coverage` shows the state
and search tools add a one-line reminder from it.

State is per server process, like the spend guard (core/provenance.session_key).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

# Tools whose query says what was looked for.
SEARCH_TOOLS = {
    "org_search": "query", "news_search": "query", "papers_search": "query", "forum_search": "query",
    "video_search": "query", "x_search": "request", "find_sources": "topic", "feeds_recent": "query",
    "legislation_search": "query",
}
READ_TOOLS = {"fetch_page", "forum_post", "paper", "video_transcript", "verify_quote"}
STRONG = 4  # weight from which an unread document is worth insisting on (page_parts)
MAX_DOCS = 200

_STOP = set("the a an and or of to in on for with by from about how what who why is are do does vs than their "
            "us american americans public people".split())


@dataclass
class State:
    calls: dict[str, int] = field(default_factory=dict)
    searches: list[dict[str, Any]] = field(default_factory=list)
    reads: list[dict[str, str]] = field(default_factory=list)
    documents: dict[str, dict[str, Any]] = field(default_factory=dict)
    opened: set[str] = field(default_factory=set)
    refused: set[str] = field(default_factory=set)  # tried, and the site or the file said no
    topics: list[str] = field(default_factory=list)
    done: dict[str, str] = field(default_factory=dict)  # topic -> how the model answered it
    web_searches: list[str] = field(default_factory=list)


_STATES: dict[str, State] = {}


def state(session: str) -> State:
    return _STATES.setdefault(session, State())


def reset() -> None:
    """For tests."""
    _STATES.clear()


def _key(url: str) -> str:
    return re.sub(r"^https?://(www\.)?", "", url.split("#")[0]).rstrip("/").lower()


def _count(sc: Any) -> int | None:
    if not isinstance(sc, dict):
        return None
    if isinstance(sc.get("count"), int):
        return sc["count"]
    lists = [v for v in sc.values() if isinstance(v, list)]
    return max(map(len, lists)) if lists else None


def record(session: str, tool: str, args: dict[str, Any], structured: Any, failed: bool) -> None:
    """Called for every finished tool call."""
    st = state(session)
    st.calls[tool] = st.calls.get(tool, 0) + 1
    if failed:
        if tool in READ_TOOLS and (ref := str(args.get("url") or "")):
            st.refused.add(_key(ref))
        return
    if tool in SEARCH_TOOLS and args.get(SEARCH_TOOLS[tool]):
        titles = []
        if isinstance(structured, dict):
            rows = next((v for v in structured.values() if isinstance(v, list)), [])
            titles = [str(r.get("title")) for r in rows[:20] if isinstance(r, dict) and r.get("title")]
        st.searches.append({"tool": tool, "query": str(args[SEARCH_TOOLS[tool]])[:200],
                            "results": _count(structured), "_titles": " | ".join(titles)})
    if tool in READ_TOOLS:
        ref = str(args.get("url") or args.get("post") or args.get("paper") or "")
        if ref:
            st.opened.add(_key(ref))
            title = structured.get("title") if isinstance(structured, dict) else None
            row = {"ref": ref, "title": str(title or "")}
            if row not in st.reads:
                st.reads.append(row)
    if isinstance(structured, dict):
        for d in structured.get("primary_documents") or []:
            if isinstance(d, dict) and d.get("url") and len(st.documents) < MAX_DOCS:
                st.documents.setdefault(_key(d["url"]), {**d, "found_on": args.get("url")})


def is_open(session: str, url: str) -> bool:
    return _key(url) in state(session).opened


def unread_documents(session: str, limit: int = 15) -> list[dict[str, Any]]:
    """Toplines, crosstabs and full reports that pages linked to and nobody opened."""
    st = state(session)
    rows = [d for k, d in st.documents.items() if k not in st.opened and d.get("weight", STRONG) >= STRONG]
    rows.sort(key=lambda d: _key(d["url"]) in st.refused)
    return [{k: d.get(k) for k in ("what", "label", "url", "found_on")}
            | ({"tried": "couldn't be opened. Look for another copy with your own web search, or request_human"}
               if _key(d["url"]) in st.refused else {}) for d in rows[:limit]]


# ---------------------------------------------------------------- topics
def _words(s: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", s.lower())
    return {re.sub(r"(ing|es|s)$", "", w) if len(w) > 5 else w for w in words if w not in _STOP and len(w) > 1}


# In nearly every query here, so they say nothing about which topic was covered.
_COMMON = _words("ai artificial intelligence poll polls polling survey surveys opinion opinions view views attitude "
                 "attitudes data study studies research evidence voters recent latest new")


def _matches(topic: str, text: str) -> bool:
    """Strict on purpose: calling a covered topic empty costs one search, the reverse hides a gap."""
    want = _words(topic)
    want = (want - _COMMON) or want
    return bool(want) and len(want & _words(text)) >= math.ceil(0.6 * len(want))


def topic_status(session: str) -> list[dict[str, Any]]:
    """Per topic: empty (nobody looked), searched (looked, but nothing opened) or read."""
    st = state(session)
    out = []
    for t in st.topics:
        searches = [s for s in st.searches if _matches(t, s["query"])]
        web = [q for q in st.web_searches if _matches(t, q)]
        reads = [r for r in st.reads if _matches(t, r["title"] + " " + re.sub(r"[-_/.]+", " ", r["ref"]))]
        status = "done" if t in st.done else "read" if reads else "searched" if searches or web else "empty"
        row: dict[str, Any] = {"topic": t, "status": status}
        if t in st.done:
            row["answered_from"] = st.done[t]
        if searches:
            row["searches"] = [f"{s['tool']}: {s['query']}" for s in searches[-4:]]
        if web:
            row["web_searches"] = web[-3:]
        if reads:
            row["opened"] = [r["title"] or r["ref"] for r in reads[-4:]]
        out.append(row)
    return out


def set_topics(session: str, topics: list[str], replace: bool = False) -> None:
    st = state(session)
    if replace:
        st.topics, st.done = [], {}
    have = {t.lower() for t in st.topics}
    for t in topics:
        t = re.sub(r"\s+", " ", t).strip()[:120]
        if t and t.lower() not in have and len(st.topics) < 30:
            st.topics.append(t)
            have.add(t.lower())


def reminder(session: str) -> dict[str, Any]:
    """Keys that search tools merge into their result."""
    out: dict[str, Any] = {}
    empty = [r["topic"] for r in topic_status(session) if r["status"] == "empty"]
    if empty:
        out["topics_still_empty"] = empty
    if unread := [d for d in unread_documents(session, 15) if "tried" not in d][:5]:
        out["unread_primary_documents"] = [f"{d['what']}: {d['url']}" for d in unread]
    st = state(session)
    if not st.topics and len(st.searches) >= 2:  # the middleware counts this search after we return
        out["coverage_tip"] = ("Several searches and no topic list yet. Call research_coverage(topics=[…]) with the parts "
                               "a complete answer needs, so that gaps show. Starting points: "
                               + "; ".join(starter_topics(" ".join(s["query"] for s in st.searches[-4:]))) + ".")
    return out


# What a complete answer usually covers, by kind of question. Hints to adapt, not a template.
_STARTERS = [
    (r"poll|survey|opinion|voter|support|approv|attitude|public", [
        "overall support and opposition", "how it changed over time", "party and ideology", "age, gender, education, race",
        "intensity and salience (does it move votes?)", "question wording effects", "polls that disagree"]),
    (r"messag|persua|fram|campaign|ad\b|ads\b|narrativ", [
        "message tests with effect sizes", "which audiences move", "backfire and null results", "how long effects last",
        "who the best messengers are", "what the other side says"]),
    (r"bill|law|legislat|regulat|congress|senate|policy|act\b", [
        "what the text says", "status and dates", "sponsors and opponents", "public support", "industry position",
        "state versus federal"]),
    (r"news|coverage|media|press|journalis", [
        "biggest stories and dates", "left, right and local outlets", "who gets quoted", "broadcast and podcasts",
        "how framing changed"]),
    (r"influencer|creator|tiktok|instagram|youtube|podcast", [
        "who reaches this audience", "their recent activity", "what they've said on the topic", "engagement, not just followers",
        "risks and past controversies"]),
]


def starter_topics(question: str) -> list[str]:
    for rx, topics in _STARTERS:
        if re.search(rx, question.lower()):
            return topics
    return ["the main finding", "the best evidence against it", "differences between groups", "change over time",
            "newest data"]
