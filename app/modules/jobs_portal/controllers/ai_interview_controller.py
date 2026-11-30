"""
AI Interview controller – business logic from routers/ai_interview.py
"""
from datetime import datetime
from typing import Optional
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import _user_role_str, is_super_admin_user
from app.modules.jobs_portal.models.ai_interview import AIInterviewSession
from app.modules.jobs_portal.models.application import Application
from app.modules.jobs_portal.models.job import JobPosting
from app.modules.jobs_portal.services.ai_interview_live_service import INTERVIEW_DURATION_SECONDS
from app.modules.jobs_portal.services.ai_interview_service import AIInterviewService
from app.shared.models.user import User


async def start_interview(application_id: str, seeker_id: str, job_id: str, db: AsyncSession) -> dict:
    try:
        session = await AIInterviewService.initialize_session(db, application_id, seeker_id, job_id, mode="text")
        first_question = await AIInterviewService.get_next_question(db, session.id)
        return {"session_id": session.id, "question": first_question}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


async def start_live_interview(
    application_id: str,
    user: User,
    db: AsyncSession,
    job_id: Optional[str] = None,
) -> dict:
    app_res = await db.execute(select(Application).where(Application.id == application_id))
    application = app_res.scalar_one_or_none()
    if not application:
        raise HTTPException(status_code=404, detail="Application not found")
    if str(application.seeker_id) != str(user.id):
        raise HTTPException(status_code=403, detail="Not authorized for this application")

    resolved_job_id = str(application.job_id)
    if job_id and str(job_id) != resolved_job_id:
        raise HTTPException(status_code=400, detail="Job mismatch for application")

    job_res = await db.execute(select(JobPosting).where(JobPosting.id == resolved_job_id))
    job = job_res.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if not job.ai_interview_enabled:
        raise HTTPException(status_code=400, detail="AI interview is not enabled for this job")

    prov_res = await db.execute(select(User).where(User.id == job.provider_id))
    provider = prov_res.scalar_one_or_none()
    company_name = provider.company_name if provider and provider.company_name else "Employer"

    session = await AIInterviewService.initialize_session(
        db,
        application_id=str(application.id),
        seeker_id=str(user.id),
        job_id=resolved_job_id,
        mode="voice_live",
    )
    return {
        "session_id": str(session.id),
        "application_id": str(application.id),
        "job_id": resolved_job_id,
        "job_title": job.title,
        "company_name": company_name,
        "max_duration_seconds": INTERVIEW_DURATION_SECONDS,
    }


async def respond_to_interview(session_id: str, answer: str, db: AsyncSession) -> dict:
    try:
        next_question = await AIInterviewService.get_next_question(db, session_id, answer)
        return {"question": next_question}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


async def add_cheat_flag(session_id: str, reason: str, user: User, db: AsyncSession) -> dict:
    res = await db.execute(select(AIInterviewSession).where(AIInterviewSession.id == session_id))
    session = res.scalar_one_or_none()
    if not session or str(session.seeker_id) != str(user.id):
        raise HTTPException(status_code=404, detail="Session not found")
    flags = list(session.cheat_flags or [])
    flags.append({"reason": (reason or "focus_loss")[:120], "at": datetime.utcnow().isoformat()})
    session.cheat_flags = flags
    await db.commit()
    return {"ok": True, "count": len(flags)}


async def get_interview_result(session_id: str, db: AsyncSession, user: Optional[User] = None) -> dict:
    result = await db.execute(select(AIInterviewSession).where(AIInterviewSession.id == session_id))
    session = result.scalar_one_or_none()
    if not session:
        result = await db.execute(
            select(AIInterviewSession)
            .where(AIInterviewSession.application_id == session_id)
            .order_by(AIInterviewSession.created_at.desc())
            .limit(1)
        )
        session = result.scalar_one_or_none()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    if user is not None and not is_super_admin_user(user) and _user_role_str(user) != "supervisor":
        if str(session.seeker_id) != str(user.id):
            job_res = await db.execute(select(JobPosting).where(JobPosting.id == session.job_id))
            job = job_res.scalar_one_or_none()
            if not job or str(job.provider_id) != str(user.id):
                raise HTTPException(status_code=403, detail="Not authorized to view this interview result")

    return {
        "session_id": str(session.id),
        "application_id": str(session.application_id),
        "job_id": str(session.job_id),
        "mode": session.mode,
        "status": session.status,
        "score": session.score,
        "feedback": session.feedback,
        "duration_seconds": session.duration_seconds,
        "evaluation_report": session.evaluation_report,
        "voice_metrics": session.voice_metrics,
        "cheat_flags": session.cheat_flags or [],
        "transcript": session.chat_history or [],
        "created_at": session.created_at,
        "completed_at": session.completed_at,
    }
