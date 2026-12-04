"""Run a script on a phone with no AI, and call the AI only to fix a step.

Flow per step:
  1. Wait (polling the UI tree) for the step's target to appear.
  2. Not in the UI tree? Ask OmniParser to find it on the screenshot, if set.
  3. Still not found and the step is optional (a popup)? Skip it.
  4. Otherwise the step failed: hand the failure to the repairer (Claude),
     which returns replacement steps. They are spliced in and the script
     version goes up, so the fix is kept for every later run.
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

import structlog

from . import matcher
from .device import DeviceIO
from .script import Script, Step, fill_variables

logger = structlog.get_logger()


class StepFailed(Exception):
    pass


class Locator(Protocol):
    async def locate(self, label: str, screenshot_b64: str, width: int, height: int) -> tuple[int, int] | None: ...


class Repairer(Protocol):
    async def repair(
        self, script: Script, index: int, error: str, elements: list[dict[str, Any]], screenshot_b64: str
    ) -> list[Step]: ...


@dataclass
class RunResult:
    success: bool
    steps_run: int
    error: str | None = None
    failed_step: int | None = None
    repairs: int = 0
    skipped: list[int] = field(default_factory=list)
    script: Script | None = None  # updated script when repairs happened
    log: list[dict[str, Any]] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return self.repairs > 0


class ScriptRunner:
    def __init__(
        self,
        device: DeviceIO,
        *,
        locator: Locator | None = None,
        repairer: Repairer | None = None,
        max_repairs: int = 3,
        poll_ms: int = 700,
        human_delay_ms: tuple[int, int] = (400, 1200),
        rng: random.Random | None = None,
        sleep=asyncio.sleep,
    ):
        self.device = device
        self.locator = locator
        self.repairer = repairer
        self.max_repairs = max_repairs
        self.poll_ms = poll_ms
        self.human_delay_ms = human_delay_ms
        self.rng = rng or random.Random()
        self.sleep = sleep

    # --------------------------------------------------------------

    async def run(self, script: Script, variables: dict[str, Any] | None = None) -> RunResult:
        steps = list(script.steps)
        result = RunResult(success=False, steps_run=0)
        i = 0
        while i < len(steps):
            step = steps[i]
            try:
                outcome = await self._run_step(step, variables)
                result.log.append({"index": i, "step": step.describe(), "outcome": outcome})
                if outcome == "skipped":
                    result.skipped.append(i)
                result.steps_run += 1
                i += 1
                await self._pause()
            except StepFailed as e:
                error = str(e)
                logger.warning("Script step failed", index=i, step=step.describe(), error=error)
                result.log.append({"index": i, "step": step.describe(), "outcome": "failed", "error": error})
                if not self.repairer or result.repairs >= self.max_repairs:
                    result.error, result.failed_step = error, i
                    break
                replacement = await self._repair(script, steps, i, error)
                if replacement is None:
                    result.error, result.failed_step = error, i
                    break
                result.repairs += 1
                steps[i : i + 1] = replacement
                result.log.append({"index": i, "outcome": "repaired", "new_steps": [s.to_dict() for s in replacement]})
        else:
            result.success = True

        if result.repairs:
            result.script = Script(
                name=script.name, task=script.task, package=script.package,
                steps=steps, version=script.version + 1,
            )
        return result

    async def _repair(self, script: Script, steps: list[Step], index: int, error: str) -> list[Step] | None:
        current = Script(name=script.name, task=script.task, package=script.package, steps=steps, version=script.version)
        try:
            elements = await self.device.ui_elements()
            shot, _, _ = await self.device.screenshot_b64()
            return await self.repairer.repair(current, index, error, elements, shot)
        except Exception as e:  # a failed repair must not crash the run
            logger.error("Repair failed", error=str(e))
            return None

    async def _pause(self) -> None:
        low, high = self.human_delay_ms
        await self.sleep(self.rng.randint(low, high) / 1000)

    # --------------------------------------------------------------

    async def _run_step(self, step: Step, variables: dict[str, Any] | None) -> str:
        width, height = await self.device.screen_size()
        a = step.action

        if a == "wait":
            await self.sleep(self._wait_ms(step) / 1000)
            return "ok"
        if a in ("back", "home", "enter"):
            await self.device.key(a)
            return "ok"
        if a == "launch":
            if not step.package:
                raise StepFailed("launch step has no package")
            await self.device.launch(step.package)
            return "ok"
        if a == "swipe":
            if not step.swipe or len(step.swipe) != 4:
                raise StepFailed("swipe step needs [x1, y1, x2, y2]")
            x1, y1, x2, y2 = step.swipe
            await self.device.swipe(
                int(x1 * width), int(y1 * height), int(x2 * width), int(y2 * height), step.duration_ms
            )
            return "ok"

        if a in ("tap", "long_press"):
            point = await self._resolve(step, variables, width, height)
            if point is None:
                return "skipped"
            if a == "tap":
                await self.device.tap(*point)
            else:
                await self.device.long_press(*point, step.duration_ms)
            return "ok"

        if a == "type":
            if step.target:
                point = await self._resolve(step, variables, width, height)
                if point is None:
                    return "skipped"
                await self.device.tap(*point)
                await self.sleep(0.3)
            text = fill_variables(step.text or "", variables)
            if "{{" in text:
                raise StepFailed(f"missing variable in text: {text}")
            await self.device.type_text(text)
            return "ok"

        raise StepFailed(f"unsupported action {a}")

    def _wait_ms(self, step: Step) -> int:
        w = step.wait_ms
        if isinstance(w, (list, tuple)) and len(w) == 2:
            return self.rng.randint(int(w[0]), int(w[1]))
        return int(w or 1000)

    async def _resolve(
        self, step: Step, variables: dict[str, Any] | None, width: int, height: int
    ) -> tuple[int, int] | None:
        """Pixel position to act on; None means skip (optional step)."""
        target = step.target
        if target and target.text and "{{" in target.text:
            target = replace(target, text=fill_variables(target.text, variables))

        if target and target.has_selector():
            attempts = max(1, step.timeout_ms // self.poll_ms + 1)
            for attempt in range(attempts):
                element = matcher.find(target, await self.device.ui_elements())
                if element:
                    return element["center"]["x"], element["center"]["y"]
                if attempt < attempts - 1:
                    await self.sleep(self.poll_ms / 1000)

            label = target.label or target.text or target.content_desc
            if self.locator and label:
                shot, _, _ = await self.device.screenshot_b64()
                found = await self.locator.locate(label, shot, width, height)
                if found:
                    logger.info("Found target with OmniParser", label=label)
                    return found
            if step.optional:
                return None
            raise StepFailed(f"element not found: {step.describe()}")

        if step.point and len(step.point) == 2:
            return int(step.point[0] * width), int(step.point[1] * height)
        if step.optional:
            return None
        raise StepFailed(f"{step.action} step has no target or point")
