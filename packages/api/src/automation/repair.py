"""Ask the model to fix the one step that broke.

The model sees the task, the whole script with the failing step marked, the
error, the current UI tree and a screenshot, and returns replacement steps in
the same JSON format. Only the broken step is replaced, so a fix costs one
model call instead of re-running the whole task with the AI.
"""

from __future__ import annotations

import json
from typing import Any

import structlog

from .script import ACTIONS, Script, Step

logger = structlog.get_logger()

REPAIR_SYSTEM_PROMPT = f"""You repair Android automation scripts.

A script is a JSON list of steps that runs without AI. One step just failed,
usually because the app changed (a button moved, was renamed, or a popup is
in the way). Return the steps that should replace the failed step so the
script reaches the same goal from the current screen.

Step format:
{{"action": one of {sorted(ACTIONS)},
  "target": {{"resource_id": str, "content_desc": str, "text": str,
             "class_name": str, "index": int, "label": str}},
  "point": [x_fraction, y_fraction],
  "text": str, "swipe": [x1, y1, x2, y2], "wait_ms": int or [min, max],
  "optional": bool, "package": str, "note": str}}

Rules:
- Find elements by resource_id first, then content_desc, then text, using
  values that appear in the UI elements list you are given. Never invent IDs.
- Use "point" only for a tap on something with no ID, description or text.
- Always give target.label a short human description of the element.
- If a popup or dialog blocks the screen, first add a step that dismisses it
  (mark it "optional": true), then the original intent.
- Keep any {{{{variable}}}} placeholders from the original step's text.
- Return [] only if the failed step is no longer needed at all.

Reply with JSON only: {{"steps": [...], "reason": "one sentence"}}"""


def _ui_summary(elements: list[dict[str, Any]], width: int, height: int, limit: int = 120) -> str:
    lines = []
    for e in elements[:limit]:
        c = e.get("center") or {}
        lines.append(json.dumps({
            "resource_id": e.get("resource_id") or None,
            "content_desc": e.get("content_desc") or None,
            "text": e.get("text") or None,
            "class": e.get("class") or None,
            "at": [round(c.get("x", 0) / width, 3), round(c.get("y", 0) / height, 3)] if width and height else None,
        }, ensure_ascii=False))
    return "\n".join(lines)


def parse_steps(text: str) -> list[Step]:
    text = text.strip()
    if "```" in text:
        start = text.find("```")
        start = text.find("\n", start) + 1
        end = text.find("```", start)
        text = text[start:end if end > start else None]
    first, last = text.find("{"), text.rfind("}")
    data = json.loads(text[first : last + 1])
    return [Step.from_dict(s) for s in data.get("steps", [])]


class LLMRepairer:
    def __init__(self, llm_client, model: str | None = None, screen_size: tuple[int, int] | None = None):
        self.llm = llm_client
        self.model = model
        self.screen_size = screen_size or (0, 0)
        self.tokens_used = 0

    def build_message(
        self, script: Script, index: int, error: str, elements: list[dict[str, Any]], screenshot_b64: str
    ) -> list[dict[str, Any]]:
        listing = "\n".join(
            f"{'>>> FAILED ' if i == index else ''}{i}: {json.dumps(s.to_dict(), ensure_ascii=False)}"
            for i, s in enumerate(script.steps)
        )
        width, height = self.screen_size
        return [
            {
                "type": "text",
                "text": (
                    f"Task: {script.task}\n"
                    f"App package: {script.package or 'unknown'}\n\n"
                    f"Script (failed step marked):\n{listing}\n\n"
                    f"Error: {error}\n\n"
                    f"UI elements on screen now (positions as screen fractions):\n"
                    f"{_ui_summary(elements, width, height)}\n\nCurrent screen:"
                ),
            },
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": screenshot_b64}},
        ]

    async def repair(
        self, script: Script, index: int, error: str, elements: list[dict[str, Any]], screenshot_b64: str
    ) -> list[Step]:
        content = self.build_message(script, index, error, elements, screenshot_b64)
        text, tokens = await self.llm.create_message(
            messages=[{"role": "user", "content": content}],
            system=REPAIR_SYSTEM_PROMPT,
            model=self.model,
            max_tokens=1500,
            temperature=0.0,
        )
        self.tokens_used += tokens
        steps = parse_steps(text)
        logger.info("Repaired script step", index=index, replacement=[s.describe() for s in steps])
        return steps
