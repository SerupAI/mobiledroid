"""Turn a successful AI agent run into a script.

The agent decides each tap by looking at the screen; the recorder keeps what
it tapped, not where: each tap's pixel is matched to the UI element under it,
and that element's ID / description / text becomes the step's selector. The
pixel is kept only as a fallback for taps on unlabeled areas.
"""

from __future__ import annotations

from typing import Any, Iterable

from src.agent.actions import ActionType
from src.agent.agent import AgentStep

from . import matcher
from .script import Script, Step


def _fraction(value: float, size: int) -> float:
    return round(max(0.0, min(1.0, value / size)), 4) if size else 0.0


def step_from_agent(agent_step: AgentStep) -> Step | None:
    action = agent_step.action
    result = agent_step.result or {}
    note = (action.reasoning or "")[:200] or None
    elements = agent_step.ui_elements or []
    width, height = agent_step.screen_size or (0, 0)

    if result.get("error") or result.get("success") is False:
        return None  # the action itself failed; don't replay it

    t = action.type
    if t in (ActionType.TAP, ActionType.DOUBLE_TAP):
        x, y = result.get("x"), result.get("y")
        if x is None or y is None:
            return None
        kind = "long_press" if result.get("type") == "long_press" else "tap"
        step = Step(action=kind, point=[_fraction(x, width), _fraction(y, height)], note=note)
        if kind == "long_press" and result.get("duration"):
            step.duration_ms = int(result["duration"])
        element = matcher.element_at(int(x), int(y), elements)
        if element:
            step.target = matcher.target_for(element, elements)
        return step
    if t == ActionType.TYPE:
        return Step(action="type", text=action.params.get("text", ""), note=note)
    if t == ActionType.SWIPE:
        p = action.params
        return Step(
            action="swipe",
            swipe=[float(p.get("x1", 0)), float(p.get("y1", 0)), float(p.get("x2", 0)), float(p.get("y2", 0))],
            duration_ms=int(p.get("duration", 300)),
            note=note,
        )
    if t in (ActionType.BACK, ActionType.HOME, ActionType.ENTER):
        return Step(action=t.value, note=note)
    if t == ActionType.WAIT:
        ms = int(action.params.get("duration", 1000))
        return Step(action="wait", wait_ms=[ms, int(ms * 1.5)], note=note)
    return None  # DONE / FAIL


def record(
    name: str,
    task: str,
    agent_steps: Iterable[AgentStep],
    package: str | None = None,
) -> Script:
    steps = [s for s in (step_from_agent(a) for a in agent_steps) if s is not None]
    return Script(name=name, task=task, steps=steps, package=package)


def guess_package(agent_steps: Iterable[AgentStep]) -> str | None:
    """Most common app package seen in the recorded steps' resource IDs."""
    counts: dict[str, int] = {}
    for a in agent_steps:
        for e in a.ui_elements or []:
            rid: str = e.get("resource_id") or ""
            if ":id/" in rid:
                pkg = rid.split(":id/")[0]
                if not pkg.startswith(("android", "com.android.systemui")):
                    counts[pkg] = counts.get(pkg, 0) + 1
    return max(counts, key=counts.get) if counts else None
