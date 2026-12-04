"""Automation script format (MobileDroid's RPA flows).

A script is a list of steps, like GeeLark's RPA blocks. Steps find buttons
the way Appium/Maestro do, by what Android's UI tree says they are (resource
ID, text, content description), not by screen position, so a script keeps
working when the layout shifts. Scripts are plain JSON so the AI can write
and repair them.

Example step:

    {"action": "tap",
     "target": {"resource_id": "com.instagram.android:id/creation_tab",
                "label": "New post button"},
     "point": [0.5, 0.95],
     "timeout_ms": 8000}

Text can contain ``{{variables}}`` filled in at run time, e.g. a caption.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

ACTIONS = {"tap", "long_press", "type", "swipe", "back", "home", "enter", "wait", "launch"}
TARGET_KEYS = ("resource_id", "text", "content_desc")

_VAR = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")


@dataclass
class Target:
    """How to find an element in the UI tree."""

    resource_id: str | None = None
    text: str | None = None
    content_desc: str | None = None
    class_name: str | None = None
    # Nth match (0-based) when several elements match the same selector.
    index: int = 0
    # Human description: used by OmniParser and by the AI when repairing.
    label: str | None = None

    def has_selector(self) -> bool:
        return any(getattr(self, k) for k in TARGET_KEYS)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "Target | None":
        if not data:
            return None
        return cls(
            resource_id=data.get("resource_id") or None,
            text=data.get("text") or None,
            content_desc=data.get("content_desc") or None,
            class_name=data.get("class_name") or data.get("class") or None,
            index=int(data.get("index") or 0),
            label=data.get("label") or None,
        )

    def to_dict(self) -> dict[str, Any]:
        out = {k: v for k, v in asdict(self).items() if k != "index" and v not in (None, "")}
        if self.index:
            out["index"] = self.index
        return out


@dataclass
class Step:
    action: str
    target: Target | None = None
    # Fallback position as screen fractions [x, y], used only when the step
    # has no selector (e.g. tapping a blank area).
    point: list[float] | None = None
    text: str | None = None
    swipe: list[float] | None = None  # [x1, y1, x2, y2] fractions
    duration_ms: int = 300
    # Fixed wait (int) or random range [min, max] in milliseconds.
    wait_ms: int | list[int] | None = None
    timeout_ms: int = 8000
    # Skip instead of failing when the target never appears (popups).
    optional: bool = False
    package: str | None = None  # for "launch"
    note: str | None = None

    def __post_init__(self) -> None:
        if self.action not in ACTIONS:
            raise ValueError(f"Unknown step action: {self.action}")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Step":
        return cls(
            action=str(data.get("action", "")).lower(),
            target=Target.from_dict(data.get("target")),
            point=data.get("point"),
            text=data.get("text"),
            swipe=data.get("swipe"),
            duration_ms=int(data.get("duration_ms") or 300),
            wait_ms=data.get("wait_ms"),
            timeout_ms=int(data.get("timeout_ms") or 8000),
            optional=bool(data.get("optional", False)),
            package=data.get("package"),
            note=data.get("note"),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"action": self.action}
        if self.target:
            out["target"] = self.target.to_dict()
        for key in ("point", "text", "swipe", "wait_ms", "package", "note"):
            value = getattr(self, key)
            if value not in (None, ""):
                out[key] = value
        if self.action in ("swipe", "long_press") and self.duration_ms != 300:
            out["duration_ms"] = self.duration_ms
        if self.timeout_ms != 8000:
            out["timeout_ms"] = self.timeout_ms
        if self.optional:
            out["optional"] = True
        return out

    def describe(self) -> str:
        what = ""
        if self.target:
            what = self.target.label or self.target.text or self.target.content_desc or self.target.resource_id or ""
        return f"{self.action} {what}".strip()


@dataclass
class Script:
    name: str
    task: str
    steps: list[Step] = field(default_factory=list)
    package: str | None = None
    version: int = 1

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Script":
        return cls(
            name=data.get("name", "script"),
            task=data.get("task", ""),
            steps=[Step.from_dict(s) for s in data.get("steps", [])],
            package=data.get("package"),
            version=int(data.get("version") or 1),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "task": self.task,
            "package": self.package,
            "version": self.version,
            "steps": [s.to_dict() for s in self.steps],
        }


def fill_variables(text: str | None, variables: dict[str, Any] | None) -> str | None:
    """Replace {{name}} with variables[name]; unknown names are left as-is."""
    if text is None or not variables:
        return text
    return _VAR.sub(lambda m: str(variables.get(m.group(1), m.group(0))), text)


def missing_variables(script: Script, variables: dict[str, Any] | None) -> list[str]:
    names: set[str] = set()
    for step in script.steps:
        for value in (step.text, step.target.text if step.target else None):
            if value:
                names.update(_VAR.findall(value))
    return sorted(n for n in names if not variables or n not in variables)
