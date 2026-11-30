import uuid
from datetime import datetime
from sqlalchemy import Column, DateTime, ForeignKey, JSON, String, Integer, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from app.core.database import Base

def _uuid():
    return str(uuid.uuid4())

class AIInterviewSession(Base):
    __tablename__ = "ai_interview_sessions"

    id = Column(UUID(as_uuid=False), primary_key=True, default=_uuid)
    application_id = Column(UUID(as_uuid=False), ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, index=True)
    seeker_id = Column(UUID(as_uuid=False), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    job_id = Column(UUID(as_uuid=False), ForeignKey("job_postings.id", ondelete="CASCADE"), nullable=False, index=True)

    # Store the conversation history: [{"role": "bot", "content": "..."}, {"role": "user", "content": "..."}]
    chat_history = Column(JSON, default=list, nullable=False)

    mode = Column(String(20), default="voice_live", server_default="text", nullable=False)  # voice_live | text
    status = Column(String(20), default="in_progress")  # in_progress, completed, expired, failed
    score = Column(Integer, nullable=True)
    feedback = Column(Text, nullable=True)
    duration_seconds = Column(Integer, nullable=True)
    evaluation_report = Column(JSON, nullable=True)  # Detailed breakdown: technical, knowledge, confidence, english, strengths, gaps, etc.
    voice_metrics = Column(JSON, nullable=True)      # Live audio telemetry: wpm, filler_count, clarity, confidence, stress_level, tone
    cheat_flags = Column(JSON, nullable=True)        # Browser focus-loss / anti-cheat signals
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    application = relationship("Application")
    seeker = relationship("User", foreign_keys=[seeker_id])
    job = relationship("JobPosting")
