"""Find an element on a screenshot with Microsoft's OmniParser.

Used only when Android's UI tree doesn't contain the target (Flutter apps,
games, canvas-drawn buttons). Talks to OmniParser's own server
(``omnitool/omniparserserver``): POST /parse/ with {"base64_image": ...}
returns ``parsed_content_list`` items with ``content`` and a ``bbox`` of
screen fractions [x1, y1, x2, y2].
"""

from __future__ import annotations

from difflib import SequenceMatcher
from typing import Any

import httpx
import structlog

logger = structlog.get_logger()


def best_match(label: str, items: list[dict[str, Any]], min_score: float = 0.6) -> dict[str, Any] | None:
    want = label.strip().casefold()
    best, best_score = None, 0.0
    for item in items:
        content = (item.get("content") or "").strip().casefold()
        if not content or not item.get("bbox"):
            continue
        if want == content or want in content:
            score = 1.0 if want == content else 0.9
        else:
            score = SequenceMatcher(None, want, content).ratio()
        if item.get("interactivity"):
            score += 0.05
        if score > best_score:
            best, best_score = item, score
    return best if best_score >= min_score else None


class OmniParserLocator:
    def __init__(self, url: str, timeout: float = 30.0):
        self.url = url.rstrip("/") + "/parse/"
        self.timeout = timeout

    async def locate(self, label: str, screenshot_b64: str, width: int, height: int) -> tuple[int, int] | None:
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(self.url, json={"base64_image": screenshot_b64})
                resp.raise_for_status()
                items = resp.json().get("parsed_content_list", [])
        except Exception as e:
            logger.warning("OmniParser request failed", error=str(e))
            return None
        item = best_match(label, items)
        if not item:
            return None
        x1, y1, x2, y2 = item["bbox"]
        return int((x1 + x2) / 2 * width), int((y1 + y2) / 2 * height)
