"""Automation scripts: record with AI, run without it, repair on failure."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from src.automation.script import Script
from src.db import get_db
from src.models.automation_script import AutomationScript
from src.services.automation_service import AutomationService

router = APIRouter(prefix="/scripts", tags=["scripts"])


class RecordRequest(BaseModel):
    profile_id: str
    task: str = Field(..., min_length=3, description="What the AI should do once, e.g. 'Open Instagram and like the first post'")
    name: str = Field(..., min_length=1, max_length=255)
    max_steps: int = Field(default=40, ge=1, le=100)


class RunRequest(BaseModel):
    profile_id: str
    variables: dict[str, Any] | None = Field(default=None, description="Values for {{placeholders}} in the script")
    allow_repair: bool = True


class UpdateRequest(BaseModel):
    name: str | None = None
    steps: list[dict[str, Any]] | None = None


def _out(row: AutomationScript) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "task": row.task,
        "package": row.package,
        "version": row.version,
        "steps": row.steps,
        "run_count": row.run_count,
        "success_count": row.success_count,
        "repair_count": row.repair_count,
        "ai_tokens_used": row.ai_tokens_used,
        "last_run_at": row.last_run_at,
        "last_error": row.last_error,
        "recorded_on_profile_id": row.recorded_on_profile_id,
    }


@router.post("/record")
async def record_script(body: RecordRequest, db: AsyncSession = Depends(get_db)):
    """The AI does the task once on the phone; what it did becomes a script."""
    try:
        row, info = await AutomationService(db).record(body.profile_id, body.task, body.name, body.max_steps)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if row is None:
        raise HTTPException(status_code=422, detail={"message": "The AI could not finish the task", **info})
    await db.commit()
    return {"script": _out(row), "recording": info}


@router.get("")
async def list_scripts(db: AsyncSession = Depends(get_db)):
    return [_out(r) for r in await AutomationService(db).list()]


@router.get("/{script_id}")
async def get_script(script_id: str, db: AsyncSession = Depends(get_db)):
    row = await AutomationService(db).get(script_id)
    if not row:
        raise HTTPException(status_code=404, detail="Script not found")
    return _out(row)


@router.put("/{script_id}")
async def update_script(script_id: str, body: UpdateRequest, db: AsyncSession = Depends(get_db)):
    """Edit a script by hand, e.g. turn a typed caption into {{caption}}."""
    row = await AutomationService(db).get(script_id)
    if not row:
        raise HTTPException(status_code=404, detail="Script not found")
    if body.steps is not None:
        try:
            script = Script.from_dict({"name": row.name, "task": row.task, "steps": body.steps})
        except (ValueError, TypeError) as e:
            raise HTTPException(status_code=400, detail=f"Invalid steps: {e}")
        row.steps = [s.to_dict() for s in script.steps]
        row.version += 1
    if body.name:
        row.name = body.name
    await db.commit()
    return _out(row)


@router.post("/{script_id}/run")
async def run_script(script_id: str, body: RunRequest, db: AsyncSession = Depends(get_db)):
    """Run on a phone without AI. If a step breaks, the AI fixes just that step."""
    service = AutomationService(db)
    row = await service.get(script_id)
    if not row:
        raise HTTPException(status_code=404, detail="Script not found")
    try:
        result = await service.run(row, body.profile_id, body.variables, body.allow_repair)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    await db.commit()
    return {
        "success": result.success,
        "steps_run": result.steps_run,
        "repairs": result.repairs,
        "skipped": result.skipped,
        "error": result.error,
        "failed_step": result.failed_step,
        "version": row.version,
        "log": result.log,
    }


@router.delete("/{script_id}")
async def delete_script(script_id: str, db: AsyncSession = Depends(get_db)):
    row = await AutomationService(db).get(script_id)
    if not row:
        raise HTTPException(status_code=404, detail="Script not found")
    await db.delete(row)
    await db.commit()
    return {"deleted": script_id}
