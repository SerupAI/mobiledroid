"""Find a script target among the UI elements Android reports.

Elements are the dicts produced by VisionService.get_ui_hierarchy_parsed():
``{"text", "content_desc", "resource_id", "class", "bounds": {left, top,
right, bottom}, "center": {x, y}}`` with pixel coordinates.
"""

from __future__ import annotations

from typing import Any

from .script import Target


def _norm(value: str | None) -> str:
    return (value or "").strip().casefold()


def matches(target: Target, element: dict[str, Any]) -> bool:
    """Every selector field the target sets must match the element."""
    if target.resource_id and element.get("resource_id") != target.resource_id:
        return False
    if target.content_desc and _norm(element.get("content_desc")) != _norm(target.content_desc):
        return False
    if target.text and _norm(element.get("text")) != _norm(target.text):
        return False
    return True


def find(target: Target, elements: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the target's element, or None.

    Among several matches, elements of the recorded class are preferred, then
    the Nth match (``target.index``) in screen order.
    """
    if not target.has_selector():
        return None
    found = [e for e in elements if matches(target, e)]
    if not found:
        return None
    if target.class_name:
        same_class = [e for e in found if e.get("class") == target.class_name]
        found = same_class or found
    found.sort(key=lambda e: (e["bounds"]["top"], e["bounds"]["left"]))
    return found[min(target.index, len(found) - 1)]


def element_at(x: int, y: int, elements: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The smallest identifiable element containing pixel (x, y)."""
    hits = [
        e for e in elements
        if e.get("bounds")
        and e["bounds"]["left"] <= x <= e["bounds"]["right"]
        and e["bounds"]["top"] <= y <= e["bounds"]["bottom"]
        and (e.get("resource_id") or e.get("content_desc") or e.get("text"))
    ]
    if not hits:
        return None
    return min(
        hits,
        key=lambda e: (e["bounds"]["right"] - e["bounds"]["left"]) * (e["bounds"]["bottom"] - e["bounds"]["top"]),
    )


def target_for(element: dict[str, Any], elements: list[dict[str, Any]], label: str | None = None) -> Target:
    """Build the most stable selector for an element.

    Resource IDs survive translation and copy changes, so they come first;
    text is added only when the ID alone is ambiguous. Without an ID, the
    content description (icons) then the visible text are used.
    """
    rid = element.get("resource_id") or None
    desc = element.get("content_desc") or None
    text = element.get("text") or None

    if rid:
        target = Target(resource_id=rid)
        if len([e for e in elements if e.get("resource_id") == rid]) > 1:
            if desc:
                target.content_desc = desc
            elif text:
                target.text = text
    elif desc:
        target = Target(content_desc=desc)
    else:
        target = Target(text=text)

    target.class_name = element.get("class") or None
    same = sorted(
        (e for e in elements if matches(target, e)),
        key=lambda e: (e["bounds"]["top"], e["bounds"]["left"]),
    )
    target.index = next((i for i, e in enumerate(same) if e is element), 0)
    target.label = label or text or desc or rid
    return target
