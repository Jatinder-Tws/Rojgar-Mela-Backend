from app.modules.jobs_portal.services.ai_interview_live_service import (
    INTERVIEW_DURATION_SECONDS,
    WRAPUP_WARNING_SECONDS,
    build_live_job_interview_instruction,
    is_job_interview_wrapup,
)
from app.modules.jobs_portal.services.ai_interview_service import _clamp_score, _extract_json_block


def test_interview_duration_is_20_minutes():
    assert INTERVIEW_DURATION_SECONDS == 20 * 60
    assert WRAPUP_WARNING_SECONDS == 18 * 60


def test_wrapup_detection_requires_conversation_depth():
    short_turns = [
        {"role": "bot", "content": "Hello! This concludes our interview."},
        {"role": "user", "content": "Hi"},
    ]
    assert is_job_interview_wrapup(short_turns) is False

    full_turns = [
        {"role": "bot", "content": "Welcome! Tell me about yourself."},
        {"role": "user", "content": "I have 3 years in React and Python."},
        {"role": "bot", "content": "Tell me about your e-commerce project."},
        {"role": "user", "content": "I built the checkout pipeline and API caching."},
        {"role": "bot", "content": "How did you handle failures?"},
        {"role": "user", "content": "With idempotency keys and retries."},
        {"role": "bot", "content": "Thank you for your time today. This concludes our interview."},
    ]
    assert is_job_interview_wrapup(full_turns) is True


def test_system_instruction_embeds_jd_and_candidate_projects():
    prompt = build_live_job_interview_instruction(
        {
            "candidate_name": "Rahul Sharma",
            "job_title": "Backend Engineer",
            "job_industry": "IT",
            "job_experience": "2-4 years",
            "job_skills": "Python, FastAPI, PostgreSQL",
            "job_description": "Build scalable REST APIs and microservices.",
            "responsibilities": "Design APIs",
            "qualifications": "B.Tech",
            "candidate_role": "Python Developer",
            "candidate_experience": "3 years total experience",
            "candidate_skills": "Python, FastAPI, Redis",
            "candidate_projects": "Rojgar Mela Job Engine - Built matching APIs",
            "candidate_education": "B.Tech CSE",
            "resume_snippet": "Worked on FastAPI services.",
        }
    )
    assert "Rahul Sharma" in prompt
    assert "Backend Engineer" in prompt
    assert "Python, FastAPI, PostgreSQL" in prompt
    assert "Rojgar Mela Job Engine" in prompt
    assert "NEVER COACH OR GIVE ANSWERS" in prompt


def test_score_clamp_and_json_extract():
    assert _clamp_score(120) == 100
    assert _clamp_score(-5) == 0
    assert _clamp_score("84.6") == 85
    assert _clamp_score("bad", 50) == 50

    parsed = _extract_json_block('```json\n{"overall_score": 88, "recommendation": "Shortlist"}\n```')
    assert parsed["overall_score"] == 88
    assert parsed["recommendation"] == "Shortlist"
