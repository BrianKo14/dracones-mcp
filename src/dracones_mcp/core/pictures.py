"""Pictures for the model to look at: chart images, and PDF pages that are mostly charts.

A chart published as an image has its numbers nowhere in the text. Clients pass images in tool
results on to the model, so fetch_page can show the chart instead of only saying it exists.
"""

from __future__ import annotations

import io
from typing import Any

from dracones_mcp.core import http

MAX_SIDE = 1500  # px; bigger adds tokens and no detail for the model
MAX_PAGES = 3
MAX_PIXELS = 80_000_000


class ImageFile(http.UpstreamError):
    """The URL is a picture. Carries it, so fetch_page can show it; other callers see an error."""

    def __init__(self, url: str, content: bytes):
        self.url, self.content = url, content
        super().__init__(f"{url} is an image, so there's no text to read or check. fetch_page shows it as a picture.")


def _encode(im: Any) -> tuple[bytes, str]:
    from PIL import Image

    if im.mode not in ("RGB", "L"):  # transparent charts are meant for a white page
        im = im.convert("RGBA")
        im = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im).convert("RGB")
    im.thumbnail((MAX_SIDE, MAX_SIDE))
    best: tuple[bytes, str] | None = None
    for fmt, opts in (("png", {"optimize": True}), ("jpeg", {"quality": 88})):  # charts: PNG, photos: JPEG
        buf = io.BytesIO()
        im.save(buf, fmt.upper(), **opts)
        if best is None or len(buf.getvalue()) < 0.6 * len(best[0]):
            best = buf.getvalue(), fmt
    return best  # type: ignore[return-value]


def from_image(content: bytes, url: str) -> tuple[bytes, str]:
    """(bytes, format) ready to send. CPU-bound: call through asyncio.to_thread."""
    from PIL import Image

    try:
        im = Image.open(io.BytesIO(content))
        if im.width * im.height > MAX_PIXELS:
            raise http.UpstreamError(f"{url}: the picture is too large ({im.width}x{im.height}).")
        im.load()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as e:
        raise http.UpstreamError(f"Couldn't open the picture at {url}: {type(e).__name__}. Open it in a browser.") from e
    return _encode(im)


def from_pdf(data: bytes, pages: list[int]) -> list[tuple[int, bytes, str]]:
    """[(page, bytes, format)] for 1-based pages. CPU-bound."""
    import pypdfium2

    doc = pypdfium2.PdfDocument(data)
    try:
        out = []
        for n in pages:
            page = doc[n - 1]
            scale = min(3.0, MAX_SIDE / max(page.get_size()))
            out.append((n, *_encode(page.render(scale=scale).to_pil())))
        return out
    finally:
        doc.close()
