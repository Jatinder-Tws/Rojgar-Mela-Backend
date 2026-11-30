from typing import Optional
from fastapi import APIRouter, Depends, Body
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import require_authenticated, require_seeker
from app.modules.jobs_portal.controllers.ai_interview_controller import (
    add_cheat_flag as ctrl_add_cheat_flag,
    get_interview_result as ctrl_get_interview_result,
    respond_to_interview as ctrl_respond_to_interview,
    start_interview as ctrl_start_interview,
    start_live_interview as ctrl_start_live_interview,
)
from app.shared.models.user import User

router = APIRouter(prefix="/interviews/ai", tags=["AI Interview"])


@router.post("/live/start")
async def start_live_interview(
    application_id: str = Body(...),
    job_id: Optional[str] = Body(None),
    user: User = Depends(require_seeker),
    db: AsyncSession = Depends(get_db),
):
    return await ctrl_start_live_interview(application_id, user, db, job_id=job_id)


@router.post("/start")
async def start_interview(
    application_id: str = Body(...),
    seeker_id: str = Body(...),
    job_id: str = Body(...),
    db: AsyncSession = Depends(get_db),
):
    return await ctrl_start_interview(application_id, seeker_id, job_id, db)


@router.post("/respond")
async def respond_to_interview(
    session_id: str = Body(...),
    answer: str = Body(...),
    db: AsyncSession = Depends(get_db),
):
    return await ctrl_respond_to_interview(session_id, answer, db)


@router.post("/{session_id}/cheat-flag")
async def flag_interview_cheat(
    session_id: str,
    reason: str = Body("focus_loss", embed=True),
    user: User = Depends(require_seeker),
    db: AsyncSession = Depends(get_db),
):
    return await ctrl_add_cheat_flag(session_id, reason, user, db)


@router.get("/result/{session_id}")
async def get_interview_result(
    session_id: str,
    user: User = Depends(require_authenticated),
    db: AsyncSession = Depends(get_db),
):
    return await ctrl_get_interview_result(session_id, db, user=user)
