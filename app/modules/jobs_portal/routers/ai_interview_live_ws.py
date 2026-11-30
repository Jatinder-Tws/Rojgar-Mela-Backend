"""
Gemini Live voice job interview WebSocket route.

Mirrors ai_coach_live_ws.py: authenticates via query-param JWT, verifies
seeker role and session ownership, releases the short-lived DB session before
the 20-minute live call begins, then delegates to ai_interview_live_service.
"""
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.core.dependencies import _user_role_str, get_current_user_ws
from app.modules.jobs_portal.models.ai_interview import AIInterviewSession
from app.modules.jobs_portal.services.ai_interview_live_service import (
    INTERVIEW_DURATION_SECONDS,
    run_live_interview_session,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ws/ai-interview-live", tags=["AI Interview Live"])

WS_AUTH_FAILED = 4001
WS_SESSION_NOT_FOUND = 4004


@router.websocket("/{session_id}")
async def ai_interview_live_ws(websocket: WebSocket, session_id: str):
    async with AsyncSessionLocal() as db:
        user = await get_current_user_ws(websocket, db)
        if user is None:
            await websocket.close(code=WS_AUTH_FAILED)
            return

        if _user_role_str(user) != "seeker":
            await websocket.close(code=WS_AUTH_FAILED)
            return

        res = await db.execute(select(AIInterviewSession).where(AIInterviewSession.id == session_id))
        session = res.scalar_one_or_none()
        if not session or str(session.seeker_id) != str(user.id):
            await websocket.close(code=WS_SESSION_NOT_FOUND)
            return

        seeker_id = str(session.seeker_id)
        job_id = str(session.job_id)

    await websocket.accept()
    await websocket.send_json({
        "type": "session_started",
        "session_id": session_id,
        "max_duration_seconds": INTERVIEW_DURATION_SECONDS,
    })

    try:
        await run_live_interview_session(
            websocket=websocket,
            session_id=session_id,
            seeker_id=seeker_id,
            job_id=job_id,
        )
    except WebSocketDisconnect:
        logger.info("AI Interview live WS disconnected (session_id=%s, user_id=%s)", session_id, user.id)
