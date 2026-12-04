"""Record scripts with the AI agent, run them without it, repair with it."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

import structlog
from adbutils import adb
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from uuid6 import uuid7

from src.agent.agent import AgentConfig, MobileDroidAgent
from src.agent.llm_clients import create_llm_client
from src.automation import recorder
from src.automation.device import AdbDeviceIO
from src.automation.omniparser import OmniParserLocator
from src.automation.repair import LLMRepairer
from src.automation.runner import RunResult, ScriptRunner
from src.automation.script import Script, missing_variables
from src.config import settings
from src.models.automation_script import AutomationScript
from src.services.integration_service import IntegrationService

logger = structlog.get_logger()


def _device_host(profile_id: str) -> str:
    return f"mobiledroid-{profile_id}"


def to_script(row: AutomationScript) -> Script:
    return Script.from_dict(
        {"name": row.name, "task": row.task, "package": row.package, "version": row.version, "steps": row.steps}
    )


class AutomationService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _llm_config(self):
        integrations = IntegrationService(self.db)
        config = await integrations.get_automation_config() or await integrations.get_chat_config()
        if not config or not config.api_key:
            raise ValueError("No AI provider with an API key is configured")
        return config

    # ------------------------------------------------------------------

    async def record(self, profile_id: str, task: str, name: str, max_steps: int = 40) -> tuple[AutomationScript | None, dict[str, Any]]:
        """Have the AI agent do the task once and save what it did as a script."""
        cfg = await self._llm_config()
        agent = await MobileDroidAgent.connect(
            host=_device_host(profile_id),
            port=5555,
            api_key=cfg.api_key,
            config=AgentConfig(
                max_steps=max_steps,
                llm_model=cfg.model_name,
                llm_provider=cfg.provider_name,
                temperature=cfg.temperature,
            ),
            provider_name=cfg.provider_name,
        )
        result = await agent.execute_task(task)
        info = {
            "agent_success": result.success,
            "agent_result": result.result,
            "agent_error": result.error,
            "agent_steps": len(result.steps),
            "ai_tokens_used": result.total_tokens,
        }
        if not result.success:
            return None, info

        script = recorder.record(name, task, result.steps, package=recorder.guess_package(result.steps))
        row = AutomationScript(
            id=str(uuid7()),
            name=name,
            task=task,
            package=script.package,
            steps=[s.to_dict() for s in script.steps],
            version=1,
            recorded_on_profile_id=profile_id,
            ai_tokens_used=result.total_tokens,
        )
        self.db.add(row)
        await self.db.flush()
        info["script_steps"] = len(script.steps)
        logger.info("Recorded script", script_id=row.id, steps=len(script.steps))
        return row, info

    async def run(
        self,
        row: AutomationScript,
        profile_id: str,
        variables: dict[str, Any] | None = None,
        allow_repair: bool = True,
    ) -> RunResult:
        """Run a saved script on a phone; Claude fixes a step only if it breaks."""
        script = to_script(row)
        missing = missing_variables(script, variables)
        if missing:
            raise ValueError(f"Missing variables: {', '.join(missing)}")

        address = f"{_device_host(profile_id)}:5555"
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, lambda: adb.connect(address, timeout=10))
        device = adb.device(serial=address)
        io = AdbDeviceIO(device)

        repairer = None
        if allow_repair:
            try:
                cfg = await self._llm_config()
                repairer = LLMRepairer(
                    create_llm_client(cfg.provider_name, cfg.api_key, cfg.model_name),
                    model=cfg.model_name,
                    screen_size=await io.screen_size(),
                )
            except ValueError:
                logger.warning("No AI configured: script runs without repair")

        locator = OmniParserLocator(settings.omniparser_url) if settings.omniparser_url else None
        runner = ScriptRunner(io, locator=locator, repairer=repairer)
        result = await runner.run(script, variables)

        row.run_count += 1
        row.last_run_at = datetime.utcnow()
        if result.success:
            row.success_count += 1
            row.last_error = None
        else:
            row.last_error = result.error
        if result.script is not None:
            # Keep the repaired steps for every future run.
            row.steps = [s.to_dict() for s in result.script.steps]
            row.version = result.script.version
            row.repair_count += result.repairs
        if repairer:
            row.ai_tokens_used += repairer.tokens_used
        await self.db.flush()
        return result

    async def list(self) -> list[AutomationScript]:
        rows = await self.db.execute(select(AutomationScript).order_by(AutomationScript.created_at.desc()))
        return list(rows.scalars().all())

    async def get(self, script_id: str) -> AutomationScript | None:
        return await self.db.get(AutomationScript, script_id)
