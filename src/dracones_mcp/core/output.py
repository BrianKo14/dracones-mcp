"""Helpers to keep tool output compact. Context is precious for every LLM client."""

from __future__ import annotations

import contextlib
import re
import sys
from typing import Any, Iterator
from urllib.parse import urljoin

from markdownify import markdownify
from selectolax.lexbor import LexborHTMLParser as HTMLParser

DEFAULT_MAX_CHARS = 12_000


def clip(text: str | None, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Truncate text and say so, so the LLM knows more exists."""
    if not text:
        return ""
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + f"\n\n[... truncated {len(text) - max_chars} chars; raise max_chars or narrow the request]"


def prune(obj: Any, *, max_list: int = 50, max_str: int = 2_000, drop_keys: set[str] | None = None) -> Any:
    """Recursively drop empty values / noisy keys and cap long lists and strings."""
    drop_keys = drop_keys or set()
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in drop_keys:
                continue
            pv = prune(v, max_list=max_list, max_str=max_str, drop_keys=drop_keys)
            if pv in (None, "", [], {}):
                continue
            out[k] = pv
        return out
    if isinstance(obj, list):
        items = [prune(v, max_list=max_list, max_str=max_str, drop_keys=drop_keys) for v in obj[:max_list]]
        if len(obj) > max_list:
            items.append(f"[... {len(obj) - max_list} more items]")
        return items
    if isinstance(obj, str) and len(obj) > max_str:
        return obj[:max_str] + "…"
    return obj


# Keys that bloat social-media payloads without helping an analyst.
NOISY_KEYS = {
    "thumbnail", "thumbnails", "cover", "covers", "avatar", "avatar_thumb", "avatar_medium",
    "avatar_larger", "display_resources", "image_versions2", "video_versions", "play_addr",
    "download_addr", "bit_rate", "big_thumbnail", "dynamic_cover", "origin_cover",
    "share_info", "text_extra", "cha_list", "music", "added_sound_music_info", "images",
    "srcset", "candidates", "profile_pic_url", "profile_pic_url_hd", "hd_profile_pic_url_info",
    "hd_profile_pic_versions", "url_list", "uri", "dash_info", "clips_metadata",
    "sharing_friendship_status", "friendship_status", "accessibility_caption",
}


def html_to_markdown(html: str, base_url: str | None = None) -> tuple[str, str]:
    """Return (title, readable markdown) from an HTML page, dropping chrome."""
    doc = read_html(html, base_url or "")
    return doc["title"], doc["text"]


def read_html(html: str, base_url: str = "") -> dict[str, Any]:
    """{title, text, published, visuals, leads} from an HTML page.

    Charts can't become text, so each one leaves a numbered marker in the text and an
    entry in `visuals`: dropping them silently would hide the page's key numbers.
    `leads` are links to the documents behind the page (toplines, crosstabs, full report)."""
    from dracones_mcp.core import page_parts

    tree = HTMLParser(html)
    title = ""
    if tree.css_first("title"):
        title = " ".join(tree.css_first("title").text().split())
    published = page_parts.published_date(tree, base_url)
    leads = page_parts.primary_documents(tree, base_url)  # before the side boxes go: downloads often sit there
    page_parts.expand_script_charts(tree)
    for sel in ("script", "style", "noscript", "nav", "footer", "header", "aside", "form"):
        for node in tree.css(sel):
            node.decompose()
    for a in tree.css("a[href]"):  # a relative link is useless to somebody who reads only this text
        if base_url and not (a.attributes.get("href") or "").startswith(("#", "mailto:", "javascript:", "tel:")):
            with contextlib.suppress(ValueError):
                a.attrs["href"] = urljoin(base_url, (a.attributes.get("href") or "").strip())
    main = tree.css_first("article") or tree.css_first("main") or tree.body
    if main is not None and tree.body is not None and len(main.text(strip=True)) < 300:
        main = tree.body  # a teaser card or an empty shell, not the page's content
    visuals = page_parts.mark_visuals(main, base_url, title) if main is not None else []
    visuals += page_parts.scripted_charts(html, visuals)
    for node in tree.css("svg, iframe, canvas"):
        node.decompose()
    body_html = main.html if main is not None else html
    md = markdownify(body_html or "", heading_style="ATX", strip=["img"])
    md = re.sub(r"\n{3,}", "\n\n", md).strip()
    return {"title": title, "text": md, "published": published, "visuals": visuals, "leads": leads}


@contextlib.contextmanager
def stdout_to_stderr() -> Iterator[None]:
    """stdio MCP uses stdout for protocol messages. Libraries that print (EDSL,
    yt-dlp, PaperQA) must be silenced or they corrupt the stream."""
    with contextlib.redirect_stdout(sys.stderr):
        yield
