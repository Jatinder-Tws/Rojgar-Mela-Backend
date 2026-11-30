import json
import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.modules.jobs_portal.models.ai_interview import AIInterviewSession
from app.modules.jobs_portal.models.application import Application, ApplicationStatus
from app.modules.jobs_portal.models.job import JobPosting
from app.modules.jobs_portal.models.portfolio import Portfolio
from app.modules.jobs_portal.models.resume import Resume
from app.shared.models.user import User
from app.modules.jobs_portal.services.ai_coach_live_service import compute_realtime_analytics
from app.modules.jobs_portal.services.ai_service import get_ai

logger = logging.getLogger(__name__)


def _clamp_score(val: Any, default: int = 0) -> int:
    try:
        return max(0, min(100, int(round(float(val)))))
    except (ValueError, TypeError):
        return default


def _extract_json_block(response_raw: str) -> Dict[str, Any]:
    text = (response_raw or "").strip()
    json_match = re.search(r'```(?:json)?\s*([\s\S]*?)```', text)
    if json_match:
        text = json_match.group(1)
    else:
        start_idx = text.find('{')
        end_idx = text.rfind('}')
        if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
            text = text[start_idx:end_idx + 1]
    return json.loads(text.strip())


async def _load_candidate_summary(db: AsyncSession, seeker_id: str) -> str:
    res_user = await db.execute(select(User).where(User.id == seeker_id))
    seeker = res_user.scalar_one_or_none()
    res_port = await db.execute(select(Portfolio).where(Portfolio.user_id == seeker_id))
    portfolio = res_port.scalar_one_or_none()
    res_resume = await db.execute(
        select(Resume).where(Resume.user_id == seeker_id).order_by(Resume.created_at.desc()).limit(1)
    )
    resume = res_resume.scalar_one_or_none()

    parts = []
    if seeker:
        parts.append(f"Name: {seeker.first_name or ''} {seeker.last_name or ''}".strip())
        if seeker.job_role:
            parts.append(f"Target Role: {seeker.job_role}")
        if seeker.experience:
            parts.append(f"Declared Experience: {seeker.experience}")
    if portfolio:
        if portfolio.total_experience_years is not None:
            parts.append(f"Total Experience Years: {portfolio.total_experience_years}")
        if portfolio.skills:
            parts.append(f"Skills: {portfolio.skills}")
        if portfolio.work_experiences:
            parts.append(f"Work Experiences: {str(portfolio.work_experiences)[:600]}")
        if portfolio.projects:
            parts.append(f"Projects: {str(portfolio.projects)[:600]}")
    if resume and resume.parsed_text:
        parts.append(f"Resume Summary: {resume.parsed_text.strip()[:700]}")
    return "\n".join(parts)


class AIInterviewService:
    @staticmethod
    async def initialize_session(
        db: AsyncSession,
        application_id: str,
        seeker_id: str,
        job_id: str,
        mode: str = "text",
    ) -> AIInterviewSession:
        session = AIInterviewSession(
            application_id=application_id,
            seeker_id=seeker_id,
            job_id=job_id,
            mode=mode,
            started_at=datetime.utcnow(),
            chat_history=[],
        )
        db.add(session)
        await db.commit()
        await db.refresh(session)
        return session

    @staticmethod
    async def get_next_question(db: AsyncSession, session_id: str, user_answer: Optional[str] = None) -> str:
        res = await db.execute(select(AIInterviewSession).where(AIInterviewSession.id == session_id))
        session = res.scalar_one_or_none()
        if not session:
            return "Session not found."

        res = await db.execute(select(JobPosting).where(JobPosting.id == session.job_id))
        job = res.scalar_one_or_none()

        candidate_summary = await _load_candidate_summary(db, str(session.seeker_id))
        ai = get_ai()

        context = f"""
        Job Title: {job.title if job else 'Open Role'}
        Required Skills: {job.required_skills if job else []}
        Job Description: {(job.description or '')[:1500] if job else ''}
        Required Experience: {job.experience_required if job else 'Not specified'}
        Candidate Profile:
        {candidate_summary}
        """

        history = list(session.chat_history or [])
        if user_answer:
            history.append({"role": "user", "content": user_answer})

        history_text = "\n".join([f"{m['role'].capitalize()}: {m['content']}" for m in history])

        system_prompt = f"""
        You are a warm, sharp human technical interviewer. Conduct a realistic, conversational interview for:
        {context}

        Guidelines:
        1. Ask one clear question at a time, reacting naturally to the candidate's previous answer.
        2. Ground your questions in BOTH the job description / required skills AND the candidate's actual projects, skills, and work experience.
        3. Cover background, project deep-dive, technical scenarios, and behavioral fit.
        4. ANTI-CHEAT: If the candidate's answer sounds like a textbook definition or overly formal (like an AI generated it), challenge them gently for a specific, messy real-world example.
        5. After ~6-8 meaningful exchanges, wrap up warmly and end with: "Thank you for your time today. This concludes the interview."

        Return the response ONLY as a valid JSON object:
        {{
          "message": "The text of your question or wrap-up message"
        }}
        """
        
        user_prompt = f"Interview History:\n{history_text}\n\nCandidate's last response: {user_answer if user_answer else 'N/A'}\n\nGenerate the next message."
        
        try:
            response_raw = await ai.chat_completion(system_prompt, user_prompt)
            
            import re
            
            # Find JSON block using regex if it's wrapped in markdown
            json_match = re.search(r'```(?:json)?\s*([\s\S]*?)```', response_raw)
            if json_match:
                response_raw = json_match.group(1)
            else:
                # Fallback: extract substring from first { to last }
                start_idx = response_raw.find('{')
                end_idx = response_raw.rfind('}')
                if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
                    response_raw = response_raw[start_idx:end_idx+1]
                    
            response_raw = response_raw.strip()
            
            try:
                data = json.loads(response_raw)
                message = data.get("message", response_raw)
            except json.JSONDecodeError:
                message = response_raw
                
            history.append({"role": "bot", "content": message})
            session.chat_history = history
            
            # Check for wrap up using regex to catch "concludes the interview", "concludes our interview", etc.
            if re.search(r"concludes?\s+(?:the|our|this|your)?\s*interview", message.lower()) or ("concludes" in message.lower() and "interview" in message.lower()) or "thank you for your time" in message.lower():
                session.status = "completed"
                session.completed_at = datetime.utcnow()
                if session.started_at:
                    session.duration_seconds = max(1, int((session.completed_at - session.started_at).total_seconds()))
                await AIInterviewService.evaluate_and_shortlist(db, session)

            await db.commit()
            return message
        except Exception as e:
            logger.error(f"AI Interview Error: {e}")
            return "Could you please elaborate on your experience relevant to this role?"

    @staticmethod
    async def evaluate_and_shortlist(
        db: AsyncSession,
        session: AIInterviewSession,
        voice_metrics: Optional[Dict[str, Any]] = None,
        duration_seconds: Optional[int] = None,
        cheat_flags: Optional[List[Dict[str, Any]]] = None,
    ):
        ai = get_ai()
        res = await db.execute(select(JobPosting).where(JobPosting.id == session.job_id))
        job = res.scalar_one_or_none()
        candidate_summary = await _load_candidate_summary(db, str(session.seeker_id))

        history = list(session.chat_history or [])
        history_text = "\n".join([f"{m.get('role', 'user').capitalize()}: {m.get('content', '')}" for m in history])

        if voice_metrics is None:
            voice_metrics = compute_realtime_analytics(
                history,
                job.title if job else "Role",
                ", ".join(job.required_skills) if job and isinstance(job.required_skills, list) else "",
            )

        effective_flags = cheat_flags if cheat_flags is not None else (session.cheat_flags or [])

        system_prompt = f"""
        You are an expert hiring panelist and communication assessor evaluating a job interview transcript.

        JOB CONTEXT:
        - Job Title: {job.title if job else 'Role'}
        - Required Skills: {job.required_skills if job else []}
        - Experience Required: {job.experience_required if job else 'N/A'}
        - Job Description: {(job.description or '')[:1500] if job else ''}

        CANDIDATE PROFILE:
        {candidate_summary}

        VOICE / DELIVERY TELEMETRY:
        - Speech Clarity: {voice_metrics.get('speech_clarity', 'N/A')}
        - Confidence Signal: {voice_metrics.get('confidence', 'N/A')}
        - Tone: {voice_metrics.get('tone', 'N/A')}
        - Speaking Pace (WPM): {voice_metrics.get('wpm', 'N/A')}
        - Filler Words Count: {voice_metrics.get('filler_count', 0)}
        - Vocabulary Diversity: {voice_metrics.get('vocabulary_diversity', 'N/A')}
        - Browser Tab/Focus Flags Count: {len(effective_flags)}

        EVALUATION REQUIREMENTS:
        Assess the candidate honestly and thoroughly across all dimensions (0-100 each):
        1. technical_skills: Technical accuracy, depth, and problem-solving relevant to the JD.
        2. domain_knowledge: Conceptual understanding of the job role, tools, and industry domain.
        3. confidence_level: Composure, decisiveness, clarity under follow-ups, and hesitation/filler signals.
        4. english_communication: English fluency, grammar, articulation, vocabulary, and coherence.
        5. practical_experience: Real-world depth on their past projects, ownership, and hands-on work.

        CRITICAL ANTI-CHEAT INSTRUCTION:
        Analyze both transcript tone and focus-loss count ({len(effective_flags)}). If responses show clear signs of AI-generated scripts or repeated tab switching, flag cheat_risk as "Medium" or "High", mention it in anti_cheat_notes, and penalize overall_score appropriately.

        Return ONLY a valid JSON object matching this exact schema:
        {{
          "overall_score": 0,
          "recommendation": "Strong Hire | Shortlist | Hold | Reject",
          "dimensions": {{
            "technical_skills": {{"score": 0, "summary": "string"}},
            "domain_knowledge": {{"score": 0, "summary": "string"}},
            "confidence_level": {{"score": 0, "summary": "string"}},
            "english_communication": {{"score": 0, "summary": "string"}},
            "practical_experience": {{"score": 0, "summary": "string"}}
          }},
          "feedback": "Comprehensive executive evaluation summary for the hiring team and admin.",
          "strengths": ["string"],
          "gaps": ["string"],
          "project_discussion_notes": "Summary of how well the candidate explained their projects and experience.",
          "cheat_risk": "Low | Medium | High",
          "anti_cheat_notes": "string"
        }}
        """

        application = None
        try:
            res_app = await db.execute(select(Application).where(Application.id == session.application_id))
            application = res_app.scalar_one_or_none()
        except Exception as e:
            logger.error(f"Error fetching application: {e}")

        try:
            response_raw = await ai.chat_completion(system_prompt, f"Transcript:\n{history_text}")

            try:
                data = _extract_json_block(response_raw)
            except json.JSONDecodeError as json_err:
                logger.warning(f"Failed to parse AI JSON: {json_err}. Attempting regex fallback.")
                data = {}
                score_match = re.search(r'"(?:overall_score|score)"\s*:\s*(\d+)', response_raw)
                if score_match:
                    data['overall_score'] = int(score_match.group(1))
                fb_match = re.search(r'"feedback"\s*:\s*"(.*?)"', response_raw, re.DOTALL)
                if fb_match:
                    data['feedback'] = fb_match.group(1).replace('\n', ' ')

            raw_dims = data.get("dimensions") if isinstance(data.get("dimensions"), dict) else {}

            def _dim(key: str, fallback_score: int, fallback_text: str) -> Dict[str, Any]:
                entry = raw_dims.get(key)
                if isinstance(entry, dict):
                    return {
                        "score": _clamp_score(entry.get("score"), fallback_score),
                        "summary": str(entry.get("summary") or fallback_text),
                    }
                return {"score": fallback_score, "summary": fallback_text}

            dimensions = {
                "technical_skills": _dim("technical_skills", _clamp_score(voice_metrics.get("concept_coverage"), 65), "Assessed from technical answers."),
                "domain_knowledge": _dim("domain_knowledge", _clamp_score(voice_metrics.get("answer_completeness"), 65), "Assessed against job requirements."),
                "confidence_level": _dim("confidence_level", _clamp_score(voice_metrics.get("confidence"), 70), "Derived from delivery, pace, and composure."),
                "english_communication": _dim("english_communication", _clamp_score(voice_metrics.get("speech_clarity"), 70), "Derived from fluency, clarity, and vocabulary."),
                "practical_experience": _dim("practical_experience", _clamp_score(voice_metrics.get("star_method_score"), 65), "Derived from project and experience examples."),
            }

            overall_raw = data.get("overall_score", data.get("score"))
            if overall_raw is None:
                overall_score = int(round(sum(d["score"] for d in dimensions.values()) / len(dimensions)))
            else:
                overall_score = _clamp_score(overall_raw, 0)

            feedback_str = str(data.get("feedback") or "No detailed feedback provided.")
            strengths = data.get("strengths") if isinstance(data.get("strengths"), list) else []
            gaps = data.get("gaps") if isinstance(data.get("gaps"), list) else []
            recommendation = str(
                data.get("recommendation")
                or ("Shortlist" if overall_score >= 70 else ("Hold" if overall_score >= 55 else "Reject"))
            )
            project_notes = str(data.get("project_discussion_notes") or "")
            cheat_risk = str(data.get("cheat_risk") or ("Medium" if len(effective_flags) >= 2 else "Low"))
            anti_cheat_notes = str(
                data.get("anti_cheat_notes")
                or ("No suspicious activity detected." if not effective_flags else f"{len(effective_flags)} window focus loss event(s) recorded.")
            )

            report = {
                "overall_score": overall_score,
                "recommendation": recommendation,
                "dimensions": dimensions,
                "feedback": feedback_str,
                "strengths": [str(s) for s in strengths[:6]],
                "gaps": [str(g) for g in gaps[:6]],
                "project_discussion_notes": project_notes,
                "cheat_risk": cheat_risk,
                "anti_cheat_notes": anti_cheat_notes,
                "duration_seconds": duration_seconds or session.duration_seconds,
                "mode": session.mode,
            }

            session.score = overall_score
            session.feedback = feedback_str
            session.evaluation_report = report
            session.voice_metrics = voice_metrics
            if duration_seconds is not None:
                session.duration_seconds = duration_seconds
            session.completed_at = session.completed_at or datetime.utcnow()

            if application:
                threshold = 70
                if job and hasattr(job, "selection_threshold") and job.selection_threshold is not None:
                    try:
                        threshold = int(job.selection_threshold)
                    except (ValueError, TypeError):
                        threshold = 70

                passed = overall_score >= threshold
                application.status = ApplicationStatus.shortlisted if passed else ApplicationStatus.rejected
                application.ai_feedback = {
                    "interview_score": overall_score,
                    "interview_feedback": feedback_str,
                    "result": "Passed" if passed else "Failed",
                    "session_id": str(session.id),
                    "mode": session.mode,
                    "duration_seconds": session.duration_seconds,
                    "recommendation": recommendation,
                    "dimensions": dimensions,
                    "strengths": report["strengths"],
                    "gaps": report["gaps"],
                    "project_discussion_notes": project_notes,
                    "cheat_risk": cheat_risk,
                    "anti_cheat_notes": anti_cheat_notes,
                    "voice_metrics": voice_metrics,
                }

                if not passed:
                    application.rejection_reason = "Did not meet the AI interview score threshold."
                else:
                    application.rejection_reason = None

                logger.info(f"Application {application.id} {application.status.value} by AI with score {session.score}")

            await db.commit()
        except Exception as e:
            import traceback
            error_details = traceback.format_exc()
            logger.error(f"Evaluation Error: {e}\n{error_details}")
            session.status = "failed"
            session.score = 0
            session.feedback = f"AI Evaluation Failed: {str(e)}"

            if application:
                application.status = ApplicationStatus.rejected
                application.rejection_reason = "AI Interview evaluation failed."
                application.ai_feedback = {
                    "interview_score": 0,
                    "interview_feedback": f"AI Evaluation Failed due to processing error: {str(e)}",
                    "error_details": str(e),
                    "result": "Failed",
                    "session_id": str(session.id),
                }
            await db.commit()
