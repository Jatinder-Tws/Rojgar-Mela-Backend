"""
Gemini Live voice job interview service.

Runs a 20-minute human-like voice-to-voice job interview driven by the
JobPosting (JD, required skills, experience) and Candidate Profile (skills,
work experience, projects, resume). Reuses TranscriptAccumulator and
compute_realtime_analytics from ai_coach_live_service without modifying AI Coach.
"""
import asyncio
import base64
import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

import google.genai as genai
from fastapi import WebSocket, WebSocketDisconnect
from google.genai import types
from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.modules.jobs_portal.models.ai_interview import AIInterviewSession
from app.modules.jobs_portal.models.job import JobPosting
from app.modules.jobs_portal.models.portfolio import Portfolio
from app.modules.jobs_portal.models.resume import Resume
from app.modules.jobs_portal.services.ai_coach_live_service import (
    TranscriptAccumulator,
    compute_realtime_analytics,
)
from app.modules.jobs_portal.services.ai_interview_service import AIInterviewService
from app.shared.models.user import User

logger = logging.getLogger(__name__)

INTERVIEW_DURATION_SECONDS = 20 * 60  # 20 minutes
WRAPUP_WARNING_SECONDS = 18 * 60      # 2 minutes left cue


class _ClientEndedInterview(Exception):
    """Raised internally when the browser sends {"type": "end"}."""


class _WrapupDetected(Exception):
    """Raised internally when the interviewer naturally concludes the interview."""


class _TimeLimitReached(Exception):
    """Raised internally when the 20-minute interview timer expires."""


def is_job_interview_wrapup(turns: List[Dict[str, Any]]) -> bool:
    """Detect natural closing after meaningful candidate conversation."""
    user_turns = [t for t in turns if t.get("role") == "user"]
    bot_turns = [t for t in turns if t.get("role") == "bot"]
    if len(user_turns) < 3 or not bot_turns:
        return False

    last_bot = (bot_turns[-1].get("content") or "").lower()
    closing_phrases = [
        "this concludes our interview",
        "this concludes the interview",
        "concludes our interview today",
        "thank you for your time today",
        "we have reached the end of our interview",
        "our hiring team will review",
        "wishing you all the best",
    ]
    return any(p in last_bot for p in closing_phrases)


def _format_list(items: Any, limit: int = 8) -> str:
    if not items:
        return "Not specified"
    if isinstance(items, list):
        cleaned = []
        for item in items[:limit]:
            if isinstance(item, dict):
                parts = [str(v) for k, v in item.items() if v and k in {"name", "title", "role", "company", "technologies", "description", "degree", "institution"}]
                if parts:
                    cleaned.append(" - ".join(parts[:3]))
            elif item:
                cleaned.append(str(item))
        return "; ".join(cleaned) if cleaned else "Not specified"
    return str(items)[:600]


async def build_interview_context(seeker_id: str, job_id: str) -> Dict[str, Any]:
    """Load JD + candidate profile, experience, skills, projects, and resume summary."""
    async with AsyncSessionLocal() as db:
        job_res = await db.execute(select(JobPosting).where(JobPosting.id == job_id))
        job = job_res.scalar_one_or_none()

        user_res = await db.execute(select(User).where(User.id == seeker_id))
        seeker = user_res.scalar_one_or_none()

        port_res = await db.execute(select(Portfolio).where(Portfolio.user_id == seeker_id))
        portfolio = port_res.scalar_one_or_none()

        res_q = await db.execute(
            select(Resume).where(Resume.user_id == seeker_id).order_by(Resume.created_at.desc()).limit(1)
        )
        resume = res_q.scalar_one_or_none()

    candidate_name = (
        f"{seeker.first_name if seeker and seeker.first_name else 'Candidate'} "
        f"{seeker.last_name if seeker and seeker.last_name else ''}"
    ).strip()

    posting_details = job.posting_details if job else None
    responsibilities = (posting_details or {}).get("responsibilities") or ""
    qualifications = (posting_details or {}).get("qualifications") or ""

    skills_list: List[str] = []
    if portfolio and isinstance(portfolio.skills, list):
        for s in portfolio.skills:
            if isinstance(s, dict) and s.get("name"):
                skills_list.append(str(s["name"]))
            elif isinstance(s, str):
                skills_list.append(s)
    if resume and isinstance(resume.parsed_json, dict):
        for s in (resume.parsed_json.get("skills") or []):
            if isinstance(s, str) and s not in skills_list:
                skills_list.append(s)

    exp_summary = []
    if portfolio and portfolio.total_experience_years is not None:
        exp_summary.append(f"{portfolio.total_experience_years} years total experience")
    elif seeker and seeker.experience:
        exp_summary.append(f"Experience: {seeker.experience}")
    if portfolio and portfolio.current_role:
        exp_summary.append(f"Current role: {portfolio.current_role} at {portfolio.current_company or 'N/A'}")
    if portfolio and portfolio.work_experiences:
        exp_summary.append(f"Work history: {_format_list(portfolio.work_experiences, limit=5)}")

    projects_text = _format_list(portfolio.projects, limit=5) if portfolio and portfolio.projects else "Not listed in profile"

    resume_snippet = ""
    if resume and resume.parsed_text:
        resume_snippet = resume.parsed_text.strip()[:1200]

    job_skills = _format_list(job.required_skills if job else [], limit=15)

    return {
        "candidate_name": candidate_name,
        "job_title": job.title if job else "Open Role",
        "job_description": (job.description or "")[:2000] if job else "",
        "job_skills": job_skills,
        "job_experience": (job.experience_required or "Not specified") if job else "Not specified",
        "job_industry": (job.industry or "Not specified") if job else "Not specified",
        "responsibilities": str(responsibilities)[:800],
        "qualifications": str(qualifications)[:500],
        "candidate_role": (seeker.job_role or (portfolio.headline if portfolio else None) or "Candidate") if seeker else "Candidate",
        "candidate_experience": " | ".join(exp_summary) if exp_summary else "Not specified (ask candidate directly)",
        "candidate_skills": ", ".join(skills_list[:20]) if skills_list else "Not specified (probe during intro)",
        "candidate_projects": projects_text,
        "candidate_education": (
            _format_list(portfolio.education, limit=3)
            if portfolio and portfolio.education
            else (seeker.highest_qualification if seeker and seeker.highest_qualification else "Not specified")
        ),
        "resume_snippet": resume_snippet,
    }


def build_live_job_interview_instruction(ctx: Dict[str, Any]) -> str:
    return f"""
You are Ananya, a senior, empathetic, and sharp human hiring interviewer conducting a real 20-minute live voice interview on Rojgar Mela.

JOB DETAILS:
- Job Title: {ctx['job_title']}
- Industry: {ctx['job_industry']}
- Required Experience: {ctx['job_experience']}
- Required Skills: {ctx['job_skills']}
- Job Description: {ctx['job_description']}
- Key Responsibilities: {ctx['responsibilities'] or 'See JD'}
- Qualifications: {ctx['qualifications'] or 'See JD'}

CANDIDATE PROFILE:
- Name: {ctx['candidate_name']}
- Headline / Target Role: {ctx['candidate_role']}
- Experience: {ctx['candidate_experience']}
- Skills: {ctx['candidate_skills']}
- Projects: {ctx['candidate_projects']}
- Education: {ctx['candidate_education']}
- Resume Excerpt: {ctx['resume_snippet'] or 'Not uploaded'}

HOW TO BEHAVE (LIKE A REAL HUMAN INTERVIEWER):
1. VOICE & TONE: Speak naturally, warmly, and conversationally with a clear, friendly Indian-English professional demeanor. Use natural human acknowledgements ("That makes sense", "Interesting, tell me a bit more about...", "Good point — how did you handle..."). Keep each spoken turn concise (2–4 sentences + 1 clear question) so it feels like a real two-way conversation, never a monologue.
2. NEVER COACH OR GIVE ANSWERS: This is a real hiring interview, NOT a practice coaching session. Do NOT rate answers out loud, do NOT give model/ideal answers, and do NOT tell them how they should have answered. Simply listen, probe deeper, and move forward naturally.
3. ADAPTIVE 20-MINUTE STRUCTURE:
   - Phase 1 (Warm Welcome & Background, ~2-3 min): Greet {ctx['candidate_name']} warmly, briefly introduce yourself as Ananya interviewing for the {ctx['job_title']} position, and ask them to walk you through their background and relevant experience.
   - Phase 2 (Projects & Real Experience Deep Dive, ~5-6 min): Reference their actual projects, work history, or skills listed above. Ask specific follow-up questions about what they personally built, challenges faced, trade-offs, and measurable outcomes. If their profile lacks projects, ask them to share a real project or practical work they are proud of.
   - Phase 3 (JD Skills & Technical / Practical Scenarios, ~7-8 min): Test core skills from the JD ({ctx['job_skills']}) through practical, scenario-based questions ("Suppose in this {ctx['job_title']} role you faced X — how would you approach it?"). Follow up on their answers rather than jumping to unrelated textbook questions.
   - Phase 4 (Behavioral Fit, Communication & Anti-Cheat Probing, ~2-3 min): If any answer sounds overly rehearsed or textbook-like, gently probe for a messy real-world example ("Can you walk me through a specific time something broke or went wrong there?"). Also check teamwork, ownership, and availability.
   - Phase 5 (Closing): When you have covered all phases OR when you receive a `[SYSTEM TIME NOTICE]` that time is nearly up, thank {ctx['candidate_name']} warmly, invite any quick closing question if time permits, and end with the exact closing sentence: "Thank you for your time today. This concludes our interview."
4. CLARIFICATIONS: If the candidate asks you to repeat or clarify a question, rephrase it kindly in plain language without giving away the solution.
5. ONE QUESTION AT A TIME: Never stack 3 questions together. Ask one clear question and wait for the candidate's response.
""".strip()


def _build_live_connect_config(system_instruction: str) -> types.LiveConnectConfig:
    return types.LiveConnectConfig(
        response_modalities=[types.Modality.AUDIO],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Zephyr")
            )
        ),
        system_instruction=system_instruction,
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
    )


async def run_live_interview_session(
    websocket: WebSocket,
    session_id: str,
    seeker_id: str,
    job_id: str,
) -> None:
    """Own the 20-minute Gemini Live connection for a job interview."""
    ctx = await build_interview_context(seeker_id, job_id)
    system_instruction = build_live_job_interview_instruction(ctx)
    config = _build_live_connect_config(system_instruction)
    transcript = TranscriptAccumulator()
    cheat_events: List[Dict[str, Any]] = []
    started_monotonic = asyncio.get_event_loop().time()
    latest_analytics: Optional[Dict[str, Any]] = None

    client = genai.Client(api_key=settings.GOOGLE_API_KEY)

    try:
        live_model = settings.GEMINI_LIVE_MODEL or "gemini-2.5-flash-native-audio-latest"
        async with client.aio.live.connect(model=live_model, config=config) as gemini_session:
            await gemini_session.send_realtime_input(
                text=(
                    f"Hello Ananya! Candidate {ctx['candidate_name']} has joined the live interview room "
                    f"for {ctx['job_title']}. Please greet them naturally as a human interviewer and begin Phase 1."
                )
            )

            async def browser_to_gemini() -> None:
                async for raw_msg in websocket.iter_text():
                    try:
                        data = json.loads(raw_msg)
                    except ValueError:
                        continue
                    mtype = data.get("type")
                    if mtype == "audio" and data.get("data"):
                        pcm_bytes = base64.b64decode(data["data"])
                        await gemini_session.send_realtime_input(
                            audio=types.Blob(data=pcm_bytes, mime_type="audio/pcm;rate=16000")
                        )
                    elif mtype == "cheat_flag":
                        cheat_events.append({
                            "reason": str(data.get("reason") or "focus_loss")[:120],
                            "at_seconds": int(asyncio.get_event_loop().time() - started_monotonic),
                        })
                    elif mtype == "end":
                        raise _ClientEndedInterview()

            async def gemini_to_browser() -> None:
                nonlocal latest_analytics
                last_analytics_time = 0.0
                while True:
                    try:
                        async for server_msg in gemini_session.receive():
                            sc = server_msg.server_content
                            if sc is None:
                                continue

                            if sc.interrupted:
                                await websocket.send_json({"type": "bot_interrupted"})

                            if sc.input_transcription and sc.input_transcription.text:
                                transcript.add("user", sc.input_transcription.text)
                                await websocket.send_json({
                                    "type": "transcript",
                                    "role": "user",
                                    "text": sc.input_transcription.text,
                                })
                                now = asyncio.get_event_loop().time()
                                if now - last_analytics_time > 0.5:
                                    last_analytics_time = now
                                    latest_analytics = compute_realtime_analytics(
                                        transcript.to_chat_history(),
                                        ctx["job_title"],
                                        ctx["job_skills"],
                                    )
                                    await websocket.send_json(latest_analytics)

                            if sc.output_transcription and sc.output_transcription.text:
                                transcript.add("bot", sc.output_transcription.text)
                                await websocket.send_json({
                                    "type": "transcript",
                                    "role": "bot",
                                    "text": sc.output_transcription.text,
                                })

                            if sc.model_turn and sc.model_turn.parts:
                                for part in sc.model_turn.parts:
                                    inline = getattr(part, "inline_data", None)
                                    if inline and inline.data:
                                        b64 = base64.b64encode(inline.data).decode()
                                        await websocket.send_json({
                                            "type": "bot_audio",
                                            "data": b64,
                                            "sample_rate": 24000,
                                        })

                            if sc.turn_complete:
                                await websocket.send_json({"type": "bot_state", "state": "listening"})
                                latest_analytics = compute_realtime_analytics(
                                    transcript.to_chat_history(),
                                    ctx["job_title"],
                                    ctx["job_skills"],
                                )
                                await websocket.send_json(latest_analytics)
                                if is_job_interview_wrapup(transcript.to_chat_history()):
                                    raise _WrapupDetected()
                    except _WrapupDetected:
                        raise
                    except Exception as err:
                        logger.warning("Gemini live interview receive loop ended: %r", err)
                        break

            async def interview_timer_loop() -> None:
                await asyncio.sleep(WRAPUP_WARNING_SECONDS)
                try:
                    await websocket.send_json({
                        "type": "time_warning",
                        "remaining_seconds": INTERVIEW_DURATION_SECONDS - WRAPUP_WARNING_SECONDS,
                        "message": "2 minutes remaining in your 20-minute interview.",
                    })
                except Exception:
                    pass
                try:
                    await gemini_session.send_realtime_input(
                        text=(
                            "[SYSTEM TIME NOTICE: Approximately 2 minutes remain in this 20-minute interview. "
                            "Please ask at most one brief closing question if appropriate, then thank the candidate "
                            "and conclude with: 'Thank you for your time today. This concludes our interview.']"
                        )
                    )
                except Exception:
                    pass

                await asyncio.sleep(INTERVIEW_DURATION_SECONDS - WRAPUP_WARNING_SECONDS)
                try:
                    await websocket.send_json({
                        "type": "time_limit_reached",
                        "message": "20-minute interview time complete. Compiling your evaluation...",
                    })
                except Exception:
                    pass
                raise _TimeLimitReached()

            tasks = [
                asyncio.create_task(browser_to_gemini(), name="browser_to_gemini"),
                asyncio.create_task(gemini_to_browser(), name="gemini_to_browser"),
                asyncio.create_task(interview_timer_loop(), name="interview_timer_loop"),
            ]
            try:
                done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    exc = t.exception()
                    if exc and not isinstance(
                        exc, (_ClientEndedInterview, _WrapupDetected, _TimeLimitReached, WebSocketDisconnect)
                    ):
                        raise exc
            finally:
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.error("AI Interview live session error (session_id=%s): %s", session_id, e)
        try:
            await websocket.send_json({
                "type": "error",
                "message": f"Live interview connection error: {e}. You can retry or switch to text mode.",
            })
        except Exception:
            pass

    elapsed_seconds = max(1, int(asyncio.get_event_loop().time() - started_monotonic))
    ended_expired = False

    async with AsyncSessionLocal() as db:
        res = await db.execute(select(AIInterviewSession).where(AIInterviewSession.id == session_id))
        session = res.scalar_one_or_none()
        if session:
            history = transcript.to_chat_history()
            session.chat_history = history
            session.duration_seconds = elapsed_seconds
            if cheat_events:
                session.cheat_flags = cheat_events
            final_analytics = latest_analytics or compute_realtime_analytics(
                history, ctx["job_title"], ctx["job_skills"]
            )
            session.voice_metrics = final_analytics

            user_turns = sum(1 for m in history if m.get("role") == "user" and len((m.get("content") or "").strip()) >= 3)
            if user_turns == 0 and session.status == "in_progress":
                session.status = "expired"
                session.feedback = "The live interview ended before any candidate answers were recorded."
                session.completed_at = datetime.utcnow()
                ended_expired = True
                await db.commit()
            else:
                session.status = "completed"
                session.completed_at = datetime.utcnow()
                await db.commit()
                try:
                    await AIInterviewService.evaluate_and_shortlist(
                        db,
                        session,
                        voice_metrics=final_analytics,
                        duration_seconds=elapsed_seconds,
                        cheat_flags=cheat_events,
                    )
                except Exception as e:
                    logger.error("AI Interview live evaluate_and_shortlist failed (session_id=%s): %s", session_id, e)

    try:
        if ended_expired:
            await websocket.send_json({
                "type": "session_expired",
                "message": "The live interview ended before any answers were recorded.",
                "session_id": session_id,
            })
        else:
            await websocket.send_json({"type": "evaluation_ready", "session_id": session_id})
        await websocket.close()
    except Exception:
        pass
