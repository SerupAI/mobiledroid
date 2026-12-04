"""What the runner needs from a phone, and the ADB implementation of it.

Keeping this small interface separate lets the runner be tested without a
phone and lets a real (USB) phone plug in later the same way.
"""

from __future__ import annotations

import asyncio
from typing import Any, Protocol

from adbutils import AdbDevice

from src.agent.vision import VisionService


class DeviceIO(Protocol):
    async def ui_elements(self) -> list[dict[str, Any]]: ...
    async def screenshot_b64(self) -> tuple[str, int, int]: ...
    async def screen_size(self) -> tuple[int, int]: ...
    async def tap(self, x: int, y: int) -> None: ...
    async def long_press(self, x: int, y: int, duration_ms: int) -> None: ...
    async def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int) -> None: ...
    async def type_text(self, text: str) -> None: ...
    async def key(self, name: str) -> None: ...
    async def launch(self, package: str) -> None: ...


def _input_text_arg(text: str) -> str:
    """Escape text for `input text`: spaces become %s, then shell-quote."""
    return "'" + text.replace(" ", "%s").replace("'", "'\\''") + "'"


class AdbDeviceIO:
    """DeviceIO over an adbutils device (container or real phone)."""

    def __init__(self, device: AdbDevice):
        self.device = device
        self.vision = VisionService(device)
        self._size: tuple[int, int] | None = None

    async def _shell(self, cmd: str) -> str:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, lambda: self.device.shell(cmd))

    async def ui_elements(self) -> list[dict[str, Any]]:
        return await self.vision.get_ui_hierarchy_parsed()

    async def screenshot_b64(self) -> tuple[str, int, int]:
        return await self.vision.capture_screenshot_base64()

    async def screen_size(self) -> tuple[int, int]:
        if not self._size:
            self._size = await self.vision.get_screen_size()
        return self._size

    async def tap(self, x: int, y: int) -> None:
        await self._shell(f"input tap {x} {y}")

    async def long_press(self, x: int, y: int, duration_ms: int) -> None:
        await self._shell(f"input touchscreen swipe {x} {y} {x} {y} {duration_ms}")

    async def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int) -> None:
        await self._shell(f"input swipe {x1} {y1} {x2} {y2} {duration_ms}")

    async def type_text(self, text: str) -> None:
        await self._shell(f"input text {_input_text_arg(text)}")

    async def key(self, name: str) -> None:
        await self._shell(f"input keyevent KEYCODE_{name.upper()}")

    async def launch(self, package: str) -> None:
        await self._shell(f"monkey -p {package} -c android.intent.category.LAUNCHER 1")
