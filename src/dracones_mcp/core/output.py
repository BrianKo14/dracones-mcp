"""Helpers to keep tool output compact. Context is precious for every LLM client."""

from __future__ import annotations

import contextlib
import re
import sys
from typing import Any, Iterator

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
    tree = HTMLParser(html)
    title = ""
    if tree.css_first("title"):
        title = tree.css_first("title").text(strip=True)
    for sel in ("script", "style", "noscript", "nav", "footer", "header", "aside", "form", "svg", "iframe"):
        for node in tree.css(sel):
            node.decompose()
    main = tree.css_first("article") or tree.css_first("main") or tree.body
    body_html = main.html if main is not None else html
    md = markdownify(body_html or "", heading_style="ATX", strip=["img"])
    md = re.sub(r"\n{3,}", "\n\n", md).strip()
    return title, md


@contextlib.contextmanager
def stdout_to_stderr() -> Iterator[None]:
    """stdio MCP uses stdout for protocol messages. Libraries that print (EDSL,
    yt-dlp, PaperQA) must be silenced or they corrupt the stream."""
    with contextlib.redirect_stdout(sys.stderr):
        yield
