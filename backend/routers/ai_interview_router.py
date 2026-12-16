"""AI Interview Router — REST and WebSocket endpoints backed by the LangGraph agent."""

import asyncio
import base64
import json
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Literal, Optional

from beanie import PydanticObjectId
from fastapi import APIRouter, Depends, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from backend.ai import service as ai_service
from backend.ai.locks import SessionLockTimeoutError, get_session_lock as _get_session_lock
from backend.ai.live_voice import (
    LiveQuotaError,
    LiveUnavailableError,
    connect_live_session,
    live_is_available,
    encode_live_audio_chunk,
    send_live_activity_start,
    send_live_audio,
    send_live_audio_stream_end,
    send_live_text,
)
from backend.ai.prompts import build_scoring_prompt, build_system_prompt, fallback_score, get_company_profile, get_topic_pool
from backend.ai.resume_context import build_custom_skills_context
from backend.ai.state import create_initial_state
from backend.auth.dependencies import get_current_user
from backend.auth.jwt_handler import verify_access_token
from backend.core import gemini_service
from backend.models import (
    AIInterviewMessage,
    AIInterviewSession,
    BehavioralStory,
    CandidateMemory,
    LoopSession,
    User,
)
from backend.services.interview_export import (
    render_hiring_packet_markdown,
    render_hiring_packet_pdf,
    render_interview_markdown,
    render_interview_pdf,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ai-interview", tags=["AI Interview"])
ws_router = APIRouter(tags=["AI Interview WebSocket"])

VALID_ROUND_TYPES = ("hr", "technical", "behavioral", "dsa", "system_design", "resume_grill")


# ─── Schemas ──────────────────────────────────────────────────────────────────

class StartRequest(BaseModel):
    round_type: str  # hr | technical | behavioral | dsa | system_design | resume_grill
    target_company: Optional[str] = None
    target_role: Optional[str] = None
    difficulty: Optional[str] = None
    max_questions: int = Field(default=5, ge=1, le=20)
    mode: Literal["questions", "timed"] = "questions"
    duration_mins: Optional[int] = Field(default=None, ge=5, le=90)
    use_resume: bool = True
    resume_id: Optional[str] = None
    experience_level: Literal["student_intern", "fresher", "mid", "senior"] = "fresher"
    custom_skills: Optional[list[str]] = None
    job_description: Optional[str] = Field(default=None, max_length=4000)


class RespondRequest(BaseModel):
    session_id: str
    answer: str = ""
    command: Literal["answer", "hint", "skip_topic", "pause"] = "answer"
    delivery_metrics: Optional[dict[str, Any]] = None
    code_snapshot: Optional[str] = Field(default=None, max_length=8000)
    code_language: Optional[str] = Field(default=None, max_length=30)
    diagram_snapshot: Optional[dict[str, Any]] = None
    expected_turn: Optional[int] = Field(default=None, ge=0)


class CommandRequest(BaseModel):
    session_id: str
    command: Literal["hint", "skip_topic", "pause"]
    code_snapshot: Optional[str] = Field(default=None, max_length=8000)
    code_language: Optional[str] = Field(default=None, max_length=30)
    diagram_snapshot: Optional[dict[str, Any]] = None
    expected_turn: Optional[int] = Field(default=None, ge=0)


class EndRequest(BaseModel):
    session_id: str


class RewriteAnswerRequest(BaseModel):
    question: str
    user_answer: Optional[str] = None
    topic: Optional[str] = None
    difficulty: Optional[str] = None
    feedback: Optional[str] = None


class RetryQuestionRequest(BaseModel):
    question: str
    new_answer: str
    topic: Optional[str] = None
    difficulty: Optional[str] = None
    previous_score: Optional[float] = None


class LoopStartRequest(BaseModel):
    rounds: list[str] = Field(min_length=1, max_length=6)
    target_company: Optional[str] = None
    target_role: Optional[str] = None
    experience_level: Literal["student_intern", "fresher", "mid", "senior"] = "fresher"
    resume_id: Optional[str] = None
    job_description: Optional[str] = Field(default=None, max_length=4000)
    use_resume: bool = True
    max_questions: int = Field(default=5, ge=1, le=20)


# ─── Shared Session Helpers ───────────────────────────────────────────────────

def _reconstruct_state_from_session(
    session: AIInterviewSession,
    last_question: str,
) -> dict[str, Any]:
    """Fallback state builder if a legacy session has no saved agent_state."""
    profile = get_company_profile(session.target_company)
    pool = get_topic_pool(session.target_company, session.round_type)
    state = create_initial_state(
        session_id=str(session.id),
        round_type=session.round_type,
        topic_pool=pool,
        target_company=session.target_company,
        target_role=session.target_role,
        difficulty=session.difficulty,
        company_difficulty=profile.get("difficulty") if profile else None,
        max_questions=getattr(session, "max_questions", 5) or 5,
        mode=getattr(session, "mode", "questions") or "questions",
        duration_mins=getattr(session, "duration_mins", None),
        deadline_ts=getattr(session, "deadline_ts", None),
        experience_level=getattr(session, "experience_level", "fresher") or "fresher",
        job_description=getattr(session, "job_description", None),
    )
    state["question_num"] = max(1, session.total_questions or 1)
    state["current_question"] = last_question
    state["asked_per_topic"] = {state["topic"]: 1}
    return dict(state)


def _sanitize_delivery_metrics(raw: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Normalize optional client-side speech/camera delivery telemetry safely."""
    if not isinstance(raw, dict) or not raw:
        return None
    cleaned: dict[str, Any] = {}
    for key in ("wpm", "filler_count", "pause_count", "word_count"):
        val = raw.get(key)
        if isinstance(val, (int, float)) and val >= 0:
            cleaned[key] = int(round(val))
    for key in ("avg_pause_secs", "composure_score"):
        val = raw.get(key)
        if isinstance(val, (int, float)) and val >= 0:
            cleaned[key] = round(float(val), 1)
    for key in ("transport", "live_latency_ms", "barge_in_count", "pause_timestamps", "turn_started_ts"):
        val = raw.get(key)
        if key == "transport" and isinstance(val, str):
            cleaned[key] = val[:30]
        elif key in ("live_latency_ms", "barge_in_count", "turn_started_ts") and isinstance(val, (int, float)):
            cleaned[key] = val
        elif key == "pause_timestamps" and isinstance(val, list):
            cleaned[key] = [float(item) for item in val if isinstance(item, (int, float))][:50]
    if not cleaned:
        return None
    if "composure_score" in cleaned:
        cleaned["composure_score"] = max(0.0, min(100.0, cleaned["composure_score"]))
    return cleaned


def _compute_delivery_summary(answers: list[AIInterviewMessage], content_avg: float) -> Optional[dict[str, Any]]:
    """Aggregate per-turn delivery telemetry into Content vs. Delivery report metrics."""
    samples = [a.delivery_metrics for a in answers if isinstance(getattr(a, "delivery_metrics", None), dict) and a.delivery_metrics]
    if not samples:
        return None

    wpms = [float(s["wpm"]) for s in samples if isinstance(s.get("wpm"), (int, float)) and s["wpm"] > 0]
    pauses = [float(s["avg_pause_secs"]) for s in samples if isinstance(s.get("avg_pause_secs"), (int, float))]
    composures = [float(s["composure_score"]) for s in samples if isinstance(s.get("composure_score"), (int, float))]
    total_fillers = sum(int(s.get("filler_count") or 0) for s in samples)
    total_words = sum(int(s.get("word_count") or 0) for s in samples)

    avg_wpm = round(sum(wpms) / len(wpms), 1) if wpms else 0.0
    avg_pause = round(sum(pauses) / len(pauses), 1) if pauses else 0.0
    avg_composure = round(sum(composures) / len(composures), 1) if composures else None

    # Delivery score: pace around 120-160 WPM + low filler rate + controlled pauses (+ composure if enabled)
    wpm_score = 100.0
    if avg_wpm > 0:
        if 120 <= avg_wpm <= 160:
            wpm_score = 100.0
        elif avg_wpm < 120:
            wpm_score = max(45.0, 100.0 - (120.0 - avg_wpm) * 0.7)
        else:
            wpm_score = max(45.0, 100.0 - (avg_wpm - 160.0) * 0.6)
    else:
        wpm_score = 72.0

    filler_rate = (total_fillers / max(total_words, len(samples) * 20)) * 100.0
    filler_score = max(35.0, 100.0 - filler_rate * 7.5)
    pause_score = max(40.0, 100.0 - avg_pause * 9.0)

    if avg_composure is not None:
        delivery_score = round(wpm_score * 0.35 + filler_score * 0.3 + pause_score * 0.15 + avg_composure * 0.2, 1)
    else:
        delivery_score = round(wpm_score * 0.4 + filler_score * 0.35 + pause_score * 0.25, 1)

    return {
        "sample_count": len(samples),
        "content_score": round(float(content_avg or 0), 1),
        "delivery_score": delivery_score,
        "avg_wpm": avg_wpm,
        "total_fillers": total_fillers,
        "avg_pause_secs": avg_pause,
        "avg_composure_score": avg_composure,
    }


async def _process_answer_turn(
    session: AIInterviewSession,
    answer: str,
    transport: str = "rest",
    on_event: Optional[Callable[[dict[str, Any]], Awaitable[None]]] = None,
    stream: bool = False,
    delivery_metrics: Optional[dict[str, Any]] = None,
    code_snapshot: Optional[str] = None,
    code_language: Optional[str] = None,
    diagram_snapshot: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Run one LangGraph turn and persist candidate answer + next question to MongoDB."""
    clean_answer = (answer or "").strip()
    if not clean_answer:
        raise ValueError("Answer cannot be empty")

    last_q = await AIInterviewMessage.find(
        AIInterviewMessage.session_id == str(session.id),
        AIInterviewMessage.role == "interviewer",
    ).sort(-AIInterviewMessage.created_at).first_or_none()

    if not last_q:
        raise ValueError("No question to answer")

    state = (
        session.agent_state
        or await ai_service.get_checkpoint_state(str(session.id))
        or _reconstruct_state_from_session(session, last_q.content)
    )
    topic_answered = state.get("topic") or session.current_topic
    diff_answered = state.get("difficulty") or session.difficulty

    result = await ai_service.next_turn(
        state=state,
        answer=clean_answer,
        transport=transport,
        on_event=on_event,
        stream=stream,
        code_snapshot=code_snapshot,
        code_language=code_language,
        diagram_snapshot=diagram_snapshot,
        session_id=str(session.id),
        command="answer",
    )

    clean_delivery = _sanitize_delivery_metrics(delivery_metrics)

    answer_msg = AIInterviewMessage(
        session_id=str(session.id),
        role="candidate",
        content=clean_answer,
        score=result.get("score", 0),
        feedback=result.get("feedback", ""),
        strengths=json.dumps(result.get("strengths", [])),
        improvements=json.dumps(result.get("improvements", [])),
        topic=topic_answered,
        difficulty=diff_answered,
        delivery_metrics=clean_delivery,
    )
    await answer_msg.insert()

    if not result["should_end"] and result.get("next_question"):
        next_msg = AIInterviewMessage(
            session_id=str(session.id),
            role="interviewer",
            content=result["next_question"],
            topic=result["topic"],
            difficulty=result["difficulty"],
            action=result["action"],
        )
        await next_msg.insert()
        session.total_questions = result["question_number"]

    session.agent_state = result["state"]
    session.difficulty = result["difficulty"]
    session.current_topic = result["topic"]
    session.difficulty_history = result["state"].get("difficulty_history", [])
    await session.save()

    return {
        "score": result.get("score", 0),
        "feedback": result.get("feedback", ""),
        "strengths": result.get("strengths", []),
        "improvements": result.get("improvements", []),
        "company_fit": result.get("company_fit", ""),
        "next_question": result.get("next_question", ""),
        "question_number": result.get("question_number", session.total_questions),
        "source": result.get("source", "fallback"),
        "eval_source": result.get("eval_source", "fallback"),
        "critic_type": result.get("critic_type"),
        "critic_details": result.get("critic_details"),
        "design_pillars_covered": result.get("design_pillars_covered", []),
        "probe_hint": result.get("probe_hint"),
        "difficulty": result.get("difficulty", "medium"),
        "topic": result.get("topic", ""),
        "action": result.get("action", "ask_same"),
        "action_reason": result.get("action_reason", ""),
        "streak": result.get("streak", {"good": 0, "weak": 0}),
        "should_end": bool(result.get("should_end", False)),
    }


async def _process_command_turn(
    session: AIInterviewSession,
    command: Literal["hint", "skip_topic", "pause"],
    transport: str = "rest",
    on_event: Optional[Callable[[dict[str, Any]], Awaitable[None]]] = None,
    stream: bool = False,
    code_snapshot: Optional[str] = None,
    code_language: Optional[str] = None,
    diagram_snapshot: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Handle mid-turn candidate commands ('hint', 'skip_topic', 'pause') via LangGraph interrupt()."""
    last_q = await AIInterviewMessage.find(
        AIInterviewMessage.session_id == str(session.id),
        AIInterviewMessage.role == "interviewer",
    ).sort(-AIInterviewMessage.created_at).first_or_none()

    if not last_q:
        raise ValueError("No active question for command")

    state = (
        session.agent_state
        or await ai_service.get_checkpoint_state(str(session.id))
        or _reconstruct_state_from_session(session, last_q.content)
    )

    result = await ai_service.next_turn(
        state=state,
        answer="",
        transport=transport,
        on_event=on_event,
        stream=stream,
        code_snapshot=code_snapshot,
        code_language=code_language,
        diagram_snapshot=diagram_snapshot,
        session_id=str(session.id),
        command=command,
    )

    if command == "skip_topic" and result.get("next_question"):
        next_msg = AIInterviewMessage(
            session_id=str(session.id),
            role="interviewer",
            content=result["next_question"],
            topic=result["topic"],
            difficulty=result["difficulty"],
            action=result["action"],
        )
        await next_msg.insert()
        session.current_topic = result["topic"]
        session.difficulty = result["difficulty"]

    session.agent_state = result["state"]
    await session.save()

    payload = {k: v for k, v in result.items() if k != "state"}
    return payload


async def _collect_session_report(session: AIInterviewSession) -> dict[str, Any]:
    """Read session answers and trajectory without mutating active session status."""
    answers = await AIInterviewMessage.find(
        AIInterviewMessage.session_id == str(session.id),
        AIInterviewMessage.role == "candidate",
    ).sort(AIInterviewMessage.created_at).to_list()

    scores = [a.score for a in answers if a.score is not None]
    computed_avg = round(sum(scores) / len(scores), 1) if scores else 0
    avg = session.avg_score if (session.status == "completed" and session.avg_score is not None) else computed_avg
    duration = (
        session.duration_secs or 0
        if session.status == "completed"
        else (
            int((datetime.now(timezone.utc) - session.created_at.replace(tzinfo=timezone.utc)).total_seconds())
            if session.created_at
            else 0
        )
    )

    answer_data = []
    for a in answers:
        q_content = await _get_question_for_answer(str(session.id), a.created_at)
        answer_data.append(
            {
                "question": q_content,
                "answer": a.content,
                "score": a.score,
                "feedback": a.feedback,
                "strengths": json.loads(a.strengths) if a.strengths else [],
                "improvements": json.loads(a.improvements) if a.improvements else [],
                "topic": getattr(a, "topic", None),
                "difficulty": getattr(a, "difficulty", None),
                "delivery_metrics": getattr(a, "delivery_metrics", None),
            }
        )

    agent_state = session.agent_state or await ai_service.get_checkpoint_state(str(session.id)) or {}
    trajectory = ai_service.end_interview(agent_state)
    delivery_summary = _compute_delivery_summary(answers, float(avg or 0))
    story_context = agent_state.get("story_context") or []
    covered_competencies: list[str] = []
    if story_context and session.round_type == "behavioral":
        topics_blob = " ".join(
            [str(k) for k in (trajectory.get("topics_covered") or {}).keys()]
            + [str(a.get("topic") or "") + " " + str(a.get("answer") or "") for a in answer_data]
        ).lower()
        for item in story_context:
            if isinstance(item, dict):
                comp = str(item.get("competency") or "").strip()
                title = str(item.get("title") or "").strip()
                if comp and (comp.lower() in topics_blob or (title and title.lower() in topics_blob)):
                    if comp not in covered_competencies:
                        covered_competencies.append(comp)

    return {
        "session_id": str(session.id),
        "status": session.status,
        "round_type": session.round_type,
        "target_company": session.target_company,
        "target_role": session.target_role,
        "experience_level": agent_state.get("experience_level", getattr(session, "experience_level", "fresher") or "fresher"),
        "created_at": session.created_at.isoformat() if session.created_at else None,
        "total_questions": len(answers),
        "avg_score": avg,
        "duration_secs": duration,
        "answers": answer_data,
        "difficulty_history": trajectory["difficulty_history"] or list(session.difficulty_history or []),
        "action_history": trajectory["action_history"],
        "topics_covered": trajectory["topics_covered"],
        "final_difficulty": trajectory["final_difficulty"] or session.difficulty,
        "delivery_summary": delivery_summary,
        "covered_competencies": covered_competencies,
    }


async def _sync_candidate_memory(session: AIInterviewSession, report: dict[str, Any]) -> None:
    """Idempotently upsert per-topic mastery into CandidateMemory when a session finishes."""
    if getattr(session, "memory_synced", False):
        return
    answers = report.get("answers") or []
    if not answers:
        return

    grouped: dict[str, dict[str, Any]] = {}
    for item in answers:
        topic_name = str(item.get("topic") or session.current_topic or session.round_type or "general").strip()
        if not topic_name:
            continue
        bucket = grouped.setdefault(topic_name, {"scores": [], "weaknesses": [], "strengths": []})
        if item.get("score") is not None:
            bucket["scores"].append(float(item["score"]))
        for imp in (item.get("improvements") or []):
            text = str(imp).strip()
            if text and text not in bucket["weaknesses"]:
                bucket["weaknesses"].append(text)
        for st in (item.get("strengths") or []):
            text = str(st).strip()
            if text and text not in bucket["strengths"]:
                bucket["strengths"].append(text)

    if not grouped:
        return

    now = datetime.now(timezone.utc)
    try:
        for topic_name, bucket in grouped.items():
            scores = bucket["scores"]
            if not scores:
                continue
            existing = await CandidateMemory.find_one(
                CandidateMemory.user_id == session.user_id,
                CandidateMemory.round_type == session.round_type,
                CandidateMemory.topic == topic_name,
            )
            if existing:
                prev_attempts = int(getattr(existing, "attempts", 0) or 0)
                prev_avg = float(getattr(existing, "avg_score", 0.0) or 0.0)
                new_attempts = prev_attempts + len(scores)
                existing.avg_score = round((prev_avg * prev_attempts + sum(scores)) / max(new_attempts, 1), 1)
                existing.attempts = new_attempts
                existing.last_score = round(scores[-1], 1)

                merged_weak = list(getattr(existing, "recurring_weaknesses", []) or [])
                for w in bucket["weaknesses"]:
                    if w not in merged_weak:
                        merged_weak.append(w)
                existing.recurring_weaknesses = merged_weak[:8]

                merged_strong = list(getattr(existing, "strong_areas", []) or [])
                for s in bucket["strengths"]:
                    if s not in merged_strong:
                        merged_strong.append(s)
                existing.strong_areas = merged_strong[:8]
                existing.last_practiced_at = now
                await existing.save()
            else:
                mem = CandidateMemory(
                    user_id=session.user_id,
                    topic=topic_name,
                    round_type=session.round_type,
                    attempts=len(scores),
                    avg_score=round(sum(scores) / len(scores), 1),
                    last_score=round(scores[-1], 1),
                    recurring_weaknesses=bucket["weaknesses"][:8],
                    strong_areas=bucket["strengths"][:8],
                    last_practiced_at=now,
                )
                await mem.insert()
        session.memory_synced = True
    except Exception as exc:
        logger.warning("Could not persist CandidateMemory for session %s: %s", getattr(session, "id", ""), exc)


async def _finalize_session(session: AIInterviewSession) -> dict[str, Any]:
    """Compute final stats/trajectory and mark the session completed (idempotent)."""
    report = await _collect_session_report(session)
    if session.status != "completed":
        await _sync_candidate_memory(session, report)
        session.status = "completed"
        session.avg_score = report["avg_score"]
        session.duration_secs = report["duration_secs"]
        session.completed_at = datetime.now(timezone.utc)
        await session.save()
        report["status"] = "completed"
    return report


async def _get_session_for_user(session_id: str, user_id: str) -> AIInterviewSession:
    try:
        session_obj_id = PydanticObjectId(session_id)
    except Exception:
        raise HTTPException(400, "Invalid session_id format")

    session = await AIInterviewSession.find_one(
        AIInterviewSession.id == session_obj_id,
        AIInterviewSession.user_id == user_id,
    )
    if not session:
        raise HTTPException(404, "Session not found")
    return session


def _serialize_loop(loop: LoopSession) -> dict[str, Any]:
    return {
        "id": str(loop.id),
        "loop_id": str(loop.id),
        "target_company": loop.target_company,
        "target_role": loop.target_role,
        "experience_level": loop.experience_level,
        "use_resume": bool(loop.resume_id),
        "resume_id": loop.resume_id,
        "job_description": loop.job_description,
        "rounds": loop.rounds,
        "current_round_index": loop.current_round_index,
        "status": loop.status,
        "hiring_packet": loop.hiring_packet,
        "created_at": loop.created_at.isoformat() if loop.created_at else None,
        "completed_at": loop.completed_at.isoformat() if loop.completed_at else None,
    }


async def _get_loop_for_user(loop_id: str, user_id: str) -> LoopSession:
    try:
        obj_id = PydanticObjectId(loop_id)
    except Exception:
        raise HTTPException(400, "Invalid loop_id format")
    loop = await LoopSession.find_one(
        LoopSession.id == obj_id,
        LoopSession.user_id == user_id,
    )
    if not loop:
        raise HTTPException(404, "Loop session not found")
    return loop


async def _sync_loop_active_round(loop: LoopSession) -> None:
    if loop.status != "active" or loop.current_round_index >= len(loop.rounds):
        return
    active = loop.rounds[loop.current_round_index]
    session_id = active.get("session_id")
    if not session_id:
        return
    try:
        session = await _get_session_for_user(session_id, loop.user_id)
    except HTTPException:
        return
    if session.status == "completed":
        report = await _collect_session_report(session)
        active["status"] = "completed"
        active["avg_score"] = round(float(report["avg_score"] or 0), 1)
        active["final_difficulty"] = report.get("final_difficulty")


def _derive_hiring_packet(
    loop: LoopSession,
    round_reports: list[dict[str, Any]],
) -> dict[str, Any]:
    scores = [
        round(float(r.get("avg_score") or 0), 1)
        for r in round_reports
    ]
    overall = round(sum(scores) / len(scores), 1) if scores else 0.0

    def round_score(round_type: str) -> Optional[float]:
        matching = [
            float(r.get("avg_score") or 0)
            for r in round_reports
            if r.get("round_type") == round_type
        ]
        return round(sum(matching) / len(matching), 1) if matching else None

    dsa_score = round_score("dsa")
    technical_score = round_score("technical")
    resume_score = round_score("resume_grill")
    system_score = round_score("system_design")
    behavioral_score = round_score("behavioral")
    hr_score = round_score("hr")

    ps_parts = [v for v in (dsa_score, technical_score, resume_score) if v is not None]
    problem_solving = round(sum(ps_parts) / len(ps_parts), 1) if ps_parts else 0.0
    architecture = system_score if system_score is not None else overall
    cb_parts = [v for v in (behavioral_score, hr_score) if v is not None]
    communication_behavioral = round(sum(cb_parts) / len(cb_parts), 1) if cb_parts else overall
    fit_behavioral = (
        behavioral_score
        if behavioral_score is not None
        else (hr_score if hr_score is not None else overall)
    )
    fit_technical = (
        dsa_score
        if dsa_score is not None
        else (technical_score if technical_score is not None else overall)
    )
    role_company_fit = round((overall + fit_behavioral + fit_technical) / 3, 1)

    competencies = {
        "problem_solving": problem_solving,
        "architecture": architecture,
        "communication_behavioral": communication_behavioral,
        "role_company_fit": role_company_fit,
    }

    if overall >= 82 and all(score >= 65 for score in scores):
        verdict = "Strong Hire"
    elif overall >= 68 and all(score >= 50 for score in scores):
        verdict = "Hire"
    elif overall >= 55:
        verdict = "Lean Hire"
    else:
        verdict = "Lean No Hire"

    strengths: list[str] = []
    gaps: list[str] = []
    for name, score in competencies.items():
        label = name.replace("_", " ").title()
        if score >= 75:
            strengths.append(f"{label} demonstrated at a strong level ({score}/100).")
        elif score < 55:
            gaps.append(f"{label} needs focused follow-up ({score}/100).")
    for report in round_reports:
        if float(report.get("avg_score") or 0) < 55:
            gaps.append(
                f"{str(report.get('round_type', 'technical')).replace('_', ' ').title()} round "
                f"was a clear preparation gap ({report.get('avg_score', 0)}/100)."
            )

    return {
        "candidate": "Candidate",
        "target_company": loop.target_company,
        "target_role": loop.target_role,
        "experience_level": loop.experience_level,
        "overall": overall,
        "verdict": verdict,
        "competencies": competencies,
        "rounds": [
            {
                "round_index": index,
                "round_type": report.get("round_type"),
                "avg_score": report.get("avg_score", 0),
                "final_difficulty": report.get("final_difficulty"),
            }
            for index, report in enumerate(round_reports)
        ],
        "strengths": strengths[:6],
        "gaps": gaps[:8],
        "committee_summary": None,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


async def _enrich_hiring_packet(packet: dict[str, Any]) -> dict[str, Any]:
    if not gemini_service.HAS_GEMINI:
        packet["committee_summary"] = (
            f"The committee assessed {len(packet['rounds'])} rounds with an overall score of "
            f"{packet['overall']}/100 and reached a deterministic **{packet['verdict']}** recommendation."
        )
        return packet

    prompt = (
        "Write a concise 3-sentence hiring committee summary from this JSON. "
        "Do not change the overall score or verdict. Preserve the evidence and avoid unsupported claims.\n"
        f"{json.dumps(packet, ensure_ascii=False)}"
    )
    try:
        data = await gemini_service.generate_json_response(
            prompt,
            system_instruction="You summarize interview evidence. Return JSON with one key: committee_summary.",
        )
        summary = data.get("committee_summary") if isinstance(data, dict) else None
        if isinstance(summary, str) and summary.strip():
            packet["committee_summary"] = summary.strip()[:2000]
        else:
            raise ValueError("Gemini returned no committee_summary")
    except Exception as exc:
        logger.warning("Hiring packet Gemini enrichment failed, using deterministic summary: %s", exc)
        packet["committee_summary"] = (
            f"The committee assessed {len(packet['rounds'])} rounds with an overall score of "
            f"{packet['overall']}/100 and reached a deterministic **{packet['verdict']}** recommendation."
        )
    return packet


# ─── Onsite Loop Endpoints ───────────────────────────────────────────────────

@router.post("/loops/start")
async def start_loop(
    payload: LoopStartRequest,
    current_user: User = Depends(get_current_user),
):
    normalized_rounds: list[dict[str, Any]] = []
    for index, round_type in enumerate(payload.rounds):
        normalized = round_type.strip().lower()
        if normalized not in VALID_ROUND_TYPES:
            raise HTTPException(
                400,
                f"round_type must be one of {', '.join(VALID_ROUND_TYPES)}",
            )
        if normalized == "resume_grill" and not payload.resume_id:
            raise HTTPException(
                400,
                "A resume_grill loop round requires resume_id.",
            )
        normalized_rounds.append(
            {
                "round_index": index,
                "round_type": normalized,
                "max_questions": payload.max_questions,
                "status": "pending" if index > 0 else "active",
                "session_id": None,
                "avg_score": None,
                "final_difficulty": None,
            }
        )

    loop = LoopSession(
        user_id=str(current_user.id),
        target_company=payload.target_company,
        target_role=payload.target_role,
        experience_level=payload.experience_level,
        resume_id=payload.resume_id,
        job_description=payload.job_description,
        rounds=normalized_rounds,
        current_round_index=0,
        status="active",
    )
    await loop.insert()

    first = normalized_rounds[0]
    start_payload = StartRequest(
        round_type=first["round_type"],
        target_company=payload.target_company,
        target_role=payload.target_role,
        max_questions=payload.max_questions,
        mode="questions",
        use_resume=payload.use_resume,
        resume_id=payload.resume_id,
        experience_level=payload.experience_level,
        job_description=payload.job_description,
    )
    current_session = await start_interview(start_payload, current_user)
    first["session_id"] = current_session["session_id"]
    loop.rounds = normalized_rounds
    await loop.save()

    return {
        "loop_id": str(loop.id),
        "loop": _serialize_loop(loop),
        "current_session": current_session,
    }


@router.get("/loops")
async def list_loops(current_user: User = Depends(get_current_user)):
    loops = await LoopSession.find(
        LoopSession.user_id == str(current_user.id)
    ).sort(-LoopSession.created_at).to_list()
    return {"loops": [_serialize_loop(loop) for loop in loops]}


@router.get("/loops/{loop_id}")
async def get_loop(
    loop_id: str,
    current_user: User = Depends(get_current_user),
):
    loop = await _get_loop_for_user(loop_id, str(current_user.id))
    await _sync_loop_active_round(loop)
    if loop.status == "active" and loop.rounds:
        loop.rounds = loop.rounds
        await loop.save()
    return _serialize_loop(loop)


@router.post("/loops/{loop_id}/next-round")
async def advance_loop(
    loop_id: str,
    current_user: User = Depends(get_current_user),
):
    loop = await _get_loop_for_user(loop_id, str(current_user.id))
    if loop.status == "completed":
        return {
            "finished": True,
            "loop": _serialize_loop(loop),
            "hiring_packet": loop.hiring_packet,
        }

    index = loop.current_round_index
    if index >= len(loop.rounds):
        raise HTTPException(400, "Loop has no active round")

    active_round = loop.rounds[index]
    session_id = active_round.get("session_id")
    if not session_id:
        raise HTTPException(409, "The active round has not started")

    session = await _get_session_for_user(session_id, str(current_user.id))
    report = await _finalize_session(session)
    active_round["status"] = "completed"
    active_round["avg_score"] = round(float(report["avg_score"] or 0), 1)
    active_round["final_difficulty"] = report.get("final_difficulty")

    next_index = index + 1
    if next_index >= len(loop.rounds):
        loop.status = "completed"
        loop.completed_at = datetime.now(timezone.utc)
        loop.current_round_index = index

        round_reports: list[dict[str, Any]] = []
        for round_entry in loop.rounds:
            rid = round_entry.get("session_id")
            if not rid:
                continue
            rs = await _get_session_for_user(rid, str(current_user.id))
            rr = await _collect_session_report(rs)
            rr["avg_score"] = round(float(rr["avg_score"] or 0), 1)
            round_reports.append(rr)

        packet = _derive_hiring_packet(loop, round_reports)
        packet = await _enrich_hiring_packet(packet)
        loop.hiring_packet = packet
        await loop.save()
        return {
            "finished": True,
            "loop": _serialize_loop(loop),
            "hiring_packet": packet,
        }

    next_round = loop.rounds[next_index]
    next_round["status"] = "active"
    loop.current_round_index = next_index

    start_payload = StartRequest(
        round_type=next_round["round_type"],
        target_company=loop.target_company,
        target_role=loop.target_role,
        max_questions=int(next_round.get("max_questions") or 5),
        mode="questions",
        use_resume=bool(loop.resume_id),
        resume_id=loop.resume_id,
        experience_level=loop.experience_level,
        job_description=loop.job_description,
    )
    next_session = await start_interview(start_payload, current_user)
    next_round["session_id"] = next_session["session_id"]
    loop.rounds = loop.rounds
    await loop.save()

    return {
        "finished": False,
        "loop": _serialize_loop(loop),
        "next_session": next_session,
    }


@router.get("/loops/{loop_id}/export")
async def export_loop_packet(
    loop_id: str,
    format: Literal["pdf", "md"] = Query(default="pdf"),
    current_user: User = Depends(get_current_user),
):
    loop = await _get_loop_for_user(loop_id, str(current_user.id))
    if loop.status != "completed" or not loop.hiring_packet:
        raise HTTPException(409, "Hiring packet is available after all loop rounds are completed")

    short_id = str(loop.id)[-6:]
    if format == "md":
        content = render_hiring_packet_markdown(loop.hiring_packet)
        return Response(
            content=content.encode("utf-8"),
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="probeai-hiring-loop-{short_id}.md"'
            },
        )

    pdf_bytes = render_hiring_packet_pdf(loop.hiring_packet)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="probeai-hiring-loop-{short_id}.pdf"'
        },
    )


# ─── REST Endpoints ───────────────────────────────────────────────────────────

@router.post("/start")
async def start_interview(
    payload: StartRequest,
    current_user: User = Depends(get_current_user),
):
    if payload.round_type not in VALID_ROUND_TYPES:
        raise HTTPException(400, f"round_type must be one of {', '.join(VALID_ROUND_TYPES)}")

    uid = str(current_user.id)
    pre_resolved_ctx: Optional[dict[str, Any]] = None
    pre_resolved_source: Optional[str] = None
    if payload.round_type == "resume_grill":
        if payload.use_resume:
            if payload.resume_id is not None:
                pre_resolved_ctx = await ai_service.load_user_resume_context(uid, resume_id=payload.resume_id)
            else:
                pre_resolved_ctx = await ai_service.load_user_resume_context(uid)
            if pre_resolved_ctx:
                pre_resolved_source = "resume"
        if not pre_resolved_ctx and payload.custom_skills:
            pre_resolved_ctx = build_custom_skills_context(payload.custom_skills)
            if pre_resolved_ctx:
                pre_resolved_source = "custom_skills"
        if not pre_resolved_ctx:
            raise HTTPException(
                400,
                "Resume & Project Deep-Dive requires an analyzed resume or custom skills. Please upload and analyze a resume (or add quick skills) first.",
            )

    eff_duration = (payload.duration_mins or 30) if payload.mode == "timed" else None
    deadline_ts = (time.time() + eff_duration * 60) if (payload.mode == "timed" and eff_duration) else None

    session = AIInterviewSession(
        user_id=uid,
        round_type=payload.round_type,
        status="active",
        target_company=payload.target_company,
        target_role=payload.target_role,
        difficulty=payload.difficulty,
        max_questions=payload.max_questions,
        mode=payload.mode,
        duration_mins=eff_duration,
        deadline_ts=deadline_ts,
        experience_level=payload.experience_level,
        use_resume=payload.use_resume,
        resume_id=payload.resume_id,
        job_description=payload.job_description,
    )
    await session.insert()

    story_context: Optional[list[dict[str, Any]]] = None
    if payload.round_type == "behavioral":
        try:
            stories = await BehavioralStory.find(BehavioralStory.user_id == uid).to_list()
            if stories:
                story_context = [
                    {
                        "id": str(getattr(s, "id", "")),
                        "title": getattr(s, "title", ""),
                        "competency": getattr(s, "competency", "General"),
                    }
                    for s in stories[:12]
                ]
        except Exception:
            story_context = None

    res = await ai_service.start_interview(
        session_id=str(session.id),
        round_type=payload.round_type,
        target_company=payload.target_company,
        target_role=payload.target_role,
        difficulty=payload.difficulty,
        max_questions=payload.max_questions,
        mode=payload.mode,
        duration_mins=eff_duration,
        deadline_ts=deadline_ts,
        user_id=uid,
        use_resume=payload.use_resume,
        resume_id=payload.resume_id,
        experience_level=payload.experience_level,
        custom_skills=payload.custom_skills,
        job_description=payload.job_description,
        story_context=story_context,
        resume_context=pre_resolved_ctx,
        resume_source=pre_resolved_source,
        transport="rest",
    )

    msg = AIInterviewMessage(
        session_id=str(session.id),
        role="interviewer",
        content=res["question"],
        topic=res["topic"],
        difficulty=res["difficulty"],
        action="start",
    )
    await msg.insert()

    session.total_questions = 1
    session.difficulty = res["difficulty"]
    session.current_topic = res["topic"]
    session.difficulty_history = res["state"].get("difficulty_history", [res["difficulty"]])
    session.agent_state = res["state"]
    await session.save()

    return {
        "session_id": str(session.id),
        "round_type": payload.round_type,
        "question": res["question"],
        "question_number": 1,
        "source": res["source"],
        "difficulty": res["difficulty"],
        "topic": res["topic"],
        "action": res["action"],
        "action_reason": res["action_reason"],
        "streak": res["streak"],
        "has_resume": res["has_resume"],
        "has_job_description": res.get("has_job_description", False),
        "has_memory": res.get("has_memory", False),
        "memory_weak_topics": res.get("memory_weak_topics", []),
        "resume_source": res.get("resume_source", "none"),
        "experience_level": res.get("experience_level", payload.experience_level),
        "max_questions": payload.max_questions,
        "mode": payload.mode,
        "duration_mins": eff_duration,
        "deadline_ts": deadline_ts,
    }


@asynccontextmanager
async def _nonblocking_session_turn(
    session_id: str,
    user_id: str,
    expected_turn: Optional[int] = None,
):
    """Acquire session lock fail-fast (409 on overlap) and validate active turn state."""
    lock = _get_session_lock(session_id)
    if not await lock.try_acquire():
        raise HTTPException(409, "Previous turn is still being processed")
    try:
        session = await _get_session_for_user(session_id, user_id)
        if session.status != "active":
            raise HTTPException(400, "Session already completed")
        if expected_turn is not None and expected_turn != session.total_questions:
            raise HTTPException(
                409,
                f"Turn mismatch: expected turn {expected_turn}, session is at turn {session.total_questions}",
            )
        yield session
    finally:
        await lock.arelease()


@router.post("/respond")
async def respond(
    payload: RespondRequest,
    current_user: User = Depends(get_current_user),
):
    async with _nonblocking_session_turn(
        payload.session_id, str(current_user.id), payload.expected_turn
    ) as session:
        try:
            if payload.command != "answer":
                return await _process_command_turn(
                    session,
                    payload.command,
                    transport="rest",
                    stream=False,
                    code_snapshot=payload.code_snapshot,
                    code_language=payload.code_language,
                    diagram_snapshot=payload.diagram_snapshot,
                )

            turn = await _process_answer_turn(
                session,
                payload.answer,
                transport="rest",
                stream=False,
                delivery_metrics=payload.delivery_metrics,
                code_snapshot=payload.code_snapshot,
                code_language=payload.code_language,
                diagram_snapshot=payload.diagram_snapshot,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc))

        if turn["should_end"]:
            turn["summary"] = await _finalize_session(session)
        return turn


@router.post("/command")
async def session_command(
    payload: CommandRequest,
    current_user: User = Depends(get_current_user),
):
    """Execute a mid-turn command ('hint', 'skip_topic', 'pause') against the active LangGraph checkpoint."""
    async with _nonblocking_session_turn(
        payload.session_id, str(current_user.id), payload.expected_turn
    ) as session:
        try:
            return await _process_command_turn(
                session,
                payload.command,
                transport="rest",
                stream=False,
                code_snapshot=payload.code_snapshot,
                code_language=payload.code_language,
                diagram_snapshot=payload.diagram_snapshot,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc))


@router.get("/sessions/{session_id}")
async def get_session_snapshot_endpoint(
    session_id: str,
    current_user: User = Depends(get_current_user),
):
    """Fetch current interview session state snapshot for REST hydration/recovery."""
    session = await _get_session_for_user(session_id, str(current_user.id))
    return await _build_session_snapshot(session)


@router.get("/sessions/{session_id}/checkpoints")
async def get_session_checkpoints_endpoint(
    session_id: str,
    limit: int = Query(default=25, ge=1, le=100),
    current_user: User = Depends(get_current_user),
):
    """Inspect LangGraph checkpoint snapshots / replay history for an interview session."""
    session = await _get_session_for_user(session_id, str(current_user.id))
    checkpoints = await ai_service.get_session_checkpoints(str(session.id), limit=limit)
    return {"session_id": str(session.id), "checkpoints": checkpoints}


@router.post("/end")
async def end_interview(
    payload: EndRequest,
    current_user: User = Depends(get_current_user),
):
    session = await _get_session_for_user(payload.session_id, str(current_user.id))
    return await _finalize_session(session)


def _fallback_rewrite_answer(
    question: str,
    round_type: str,
    topic: Optional[str],
    resume_context: Optional[dict[str, Any]],
    target_company: Optional[str],
    target_role: Optional[str],
    experience_level: str,
) -> dict[str, Any]:
    """Deterministic structured 95/100 model answer outline when Gemini is unavailable."""
    projects = (resume_context or {}).get("project_names") or []
    skills = (resume_context or {}).get("skills") or []
    anchor_proj = projects[0] if projects else "your flagship project"
    skill_line = ", ".join(skills[:3]) if skills else (topic or "core engineering principles")
    role_label = target_role or "Software Engineer"
    co_label = target_company or "a product engineering team"

    if round_type in ("behavioral", "hr"):
        model_answer = (
            f"Situation: While building {anchor_proj} as a {experience_level.replace('_', ' ')} candidate for {role_label} at {co_label}, "
            f"we faced a high-priority challenge around {topic or 'team delivery and reliability'}.\n"
            f"Task: My responsibility was to align stakeholders, isolate the root cause, and deliver a reliable fix within our timeline.\n"
            f"Action: Applying {skill_line}, I broke the work into verifiable milestones, communicated trade-offs transparently, and added automated checks to prevent regressions.\n"
            f"Result: The solution shipped on schedule, improved reliability/latency measurably, and became a reusable team standard."
        )
        structure_tip = "Use the STAR framework (Situation -> Task -> Action -> Result) and keep ~60% of your answer on concrete 'I' actions and quantified outcomes."
        takeaways = [
            "Open with 1-2 crisp sentences of context before diving into your actions.",
            f"Anchor examples in real work ({anchor_proj}) rather than hypothetical statements.",
            "Close with a measurable impact metric and a brief reflection on what you learned.",
        ]
    elif round_type == "system_design":
        model_answer = (
            f"1. Clarify Requirements & Scale: Define functional APIs, read/write QPS, latency targets (<100ms p95), and consistency expectations for {topic or 'the system'}.\n"
            f"2. High-Level Architecture: Introduce an API gateway, stateless services, partitioned storage, and a caching/queue layer using {skill_line}.\n"
            f"3. Deep Dive & Trade-offs: Explain partitioning/indexing keys, cache invalidation (cache-aside + TTL), backpressure, and failure recovery.\n"
            f"4. Observability & Bottlenecks: Call out hot-key mitigation, monitoring alerts, and how your design scales 10x."
        )
        structure_tip = "Lead with clarifying questions and scale estimates before drawing boxes, then proactively discuss bottlenecks and trade-offs."
        takeaways = [
            "State functional + non-functional requirements upfront before choosing components.",
            "Justify every database, cache, or queue choice with explicit trade-offs.",
            "Cover single points of failure, retries/idempotency, and monitoring.",
        ]
    else:
        model_answer = (
            f"1. Direct Thesis: Answer '{question}' directly in one clear sentence before expanding.\n"
            f"2. Mechanics & Complexity: Walk through the core algorithm/data flow using {skill_line}, explicitly stating Time and Space Big-O trade-offs.\n"
            f"3. Concrete Grounding: Connect the concept to {anchor_proj} or a real boundary case (empty input, duplicates, concurrency/failure).\n"
            f"4. Edge Cases & Verification: Summarize how you would test and verify correctness."
        )
        structure_tip = "Start with the headline answer and complexity target, walk through a concrete example, and explicitly verify edge cases."
        takeaways = [
            "Give the direct answer in the first 15 seconds, then layer depth.",
            "Always state Time and Space complexity and compare against the brute-force baseline.",
            "Proactively mention edge cases (empty inputs, nulls, scale limits) without waiting to be prompted.",
        ]

    return {
        "model_answer": model_answer,
        "key_takeaways": takeaways,
        "structure_tip": structure_tip,
        "source": "fallback",
    }


@router.post("/sessions/{session_id}/rewrite-answer")
async def rewrite_answer_endpoint(
    session_id: str,
    payload: RewriteAnswerRequest,
    current_user: User = Depends(get_current_user),
):
    """Generate a grounded 95/100 model answer rewrite for a session question."""
    session = await _get_session_for_user(session_id, str(current_user.id))
    clean_q = (payload.question or "").strip()
    if not clean_q:
        raise HTTPException(400, "Question cannot be empty")

    agent_state = session.agent_state or {}
    resume_context = agent_state.get("resume_context")
    experience_level = (
        agent_state.get("experience_level")
        or getattr(session, "experience_level", "fresher")
        or "fresher"
    )

    if gemini_service.HAS_GEMINI:
        resume_lines = []
        if isinstance(resume_context, dict):
            if resume_context.get("skills"):
                resume_lines.append(f"Skills: {', '.join(resume_context['skills'][:10])}")
            if resume_context.get("projects"):
                resume_lines.append(f"Projects: {' | '.join(resume_context['projects'][:3])}")
            if resume_context.get("experience"):
                resume_lines.append(f"Experience: {' | '.join(resume_context['experience'][:2])}")
        resume_block = "\n".join(resume_lines) if resume_lines else "No resume attached (use clean general engineering examples)."

        prompt = (
            f"Craft a concise, realistic 95/100 interview answer rewrite for this candidate.\n\n"
            f"Round Type: {session.round_type}\n"
            f"Target Company: {session.target_company or 'Top tech company'}\n"
            f"Target Role: {session.target_role or 'Software Engineer'}\n"
            f"Experience Level: {experience_level}\n"
            f"Topic: {payload.topic or session.current_topic or 'General'}\n"
            f"Difficulty: {payload.difficulty or session.difficulty or 'medium'}\n"
            f"Candidate Background:\n{resume_block}\n\n"
            f"Question: {clean_q}\n"
            f"Candidate's Original Answer: {payload.user_answer or '(none provided)'}\n"
            f"Prior Feedback: {payload.feedback or '(none)'}\n\n"
            "Return ONLY valid JSON with keys:\n"
            '{"model_answer": "<clear, natural 95/100 response grounded in candidate background when available>", '
            '"key_takeaways": ["<takeaway 1>", "<takeaway 2>", "<takeaway 3>"], '
            '"structure_tip": "<1-2 sentence structural coaching tip>"}'
        )
        try:
            raw = await gemini_service.generate_json_response(
                prompt,
                system_instruction="You are an expert interview coach writing model 95/100 answers. Respond with valid JSON only.",
            )
            if isinstance(raw, dict) and raw.get("model_answer"):
                takeaways = raw.get("key_takeaways")
                return {
                    "model_answer": str(raw["model_answer"]).strip(),
                    "key_takeaways": [str(x) for x in takeaways] if isinstance(takeaways, list) else [],
                    "structure_tip": str(raw.get("structure_tip") or "").strip(),
                    "source": "gemini",
                }
        except Exception as exc:
            logger.warning("Gemini rewrite-answer failed, using fallback: %s", exc)

    return _fallback_rewrite_answer(
        question=clean_q,
        round_type=session.round_type,
        topic=payload.topic,
        resume_context=resume_context if isinstance(resume_context, dict) else None,
        target_company=session.target_company,
        target_role=session.target_role,
        experience_level=experience_level,
    )


@router.post("/sessions/{session_id}/retry-question")
async def retry_question_endpoint(
    session_id: str,
    payload: RetryQuestionRequest,
    current_user: User = Depends(get_current_user),
):
    """Evaluate a candidate's improved retry answer without mutating completed turn history."""
    session = await _get_session_for_user(session_id, str(current_user.id))
    clean_q = (payload.question or "").strip()
    clean_ans = (payload.new_answer or "").strip()
    if not clean_q:
        raise HTTPException(400, "Question cannot be empty")
    if len(clean_ans) < 3:
        raise HTTPException(400, "Retry answer is too short")

    prev_score: Optional[float] = payload.previous_score
    if prev_score is None:
        report = await _collect_session_report(session)
        for item in report.get("answers") or []:
            if item.get("question", "").strip() == clean_q and item.get("score") is not None:
                prev_score = float(item["score"])
                break
    prev_val = round(float(prev_score), 1) if prev_score is not None else 0.0

    agent_state = session.agent_state or {}
    experience_level = (
        agent_state.get("experience_level")
        or getattr(session, "experience_level", "fresher")
        or "fresher"
    )

    evaluation: Optional[dict[str, Any]] = None
    if gemini_service.HAS_GEMINI:
        try:
            prompt = build_scoring_prompt(
                round_type=session.round_type,
                question=clean_q,
                answer=clean_ans,
                target_company=session.target_company,
                target_role=session.target_role,
                experience_level=experience_level,
            )
            raw = await gemini_service.generate_json_response(
                prompt,
                system_instruction="You are an expert interview evaluator. Always respond with valid JSON only.",
            )
            if isinstance(raw, dict):
                raw["score"] = max(0, min(100, int(raw.get("score", 0))))
                raw["source"] = "gemini"
                evaluation = raw
        except Exception as exc:
            logger.warning("Gemini retry-question scoring failed, using fallback: %s", exc)

    if evaluation is None:
        evaluation = fallback_score(clean_ans, session.round_type)

    retry_score = round(float(evaluation.get("score", 0)), 1)
    return {
        "previous_score": prev_val,
        "retry_score": retry_score,
        "score_delta": round(retry_score - prev_val, 1),
        "feedback": str(evaluation.get("feedback") or ""),
        "strengths": [str(x) for x in (evaluation.get("strengths") or [])],
        "improvements": [str(x) for x in (evaluation.get("improvements") or [])],
        "eval_source": evaluation.get("source", "fallback"),
    }


@router.get("/sessions/{session_id}/export")
async def export_session_packet(
    session_id: str,
    format: Literal["pdf", "md"] = Query(default="md"),
    current_user: User = Depends(get_current_user),
):
    """Export an interview session coaching packet as downloadable Markdown or PDF."""
    session = await _get_session_for_user(session_id, str(current_user.id))
    report = await _collect_session_report(session)
    short_id = str(session.id)[-6:]

    if format == "md":
        md_content = render_interview_markdown(report)
        return Response(
            content=md_content.encode("utf-8"),
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="probeai-interview-{short_id}.md"'
            },
        )

    pdf_bytes = render_interview_pdf(report)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="probeai-interview-{short_id}.pdf"'
        },
    )


# ─── WebSocket Endpoint ───────────────────────────────────────────────────────

async def _authenticate_ws(websocket: WebSocket) -> Optional[User]:
    """Authenticate WebSocket using JWT sent as the first JSON message."""
    try:
        raw = await asyncio.wait_for(websocket.receive_json(), timeout=15.0)
    except Exception:
        await websocket.send_json({"type": "error", "code": "unauthorized", "message": "Authentication message required"})
        await websocket.close(code=4001)
        return None

    if not isinstance(raw, dict):
        await websocket.send_json({"type": "error", "code": "unauthorized", "message": "Invalid auth payload"})
        await websocket.close(code=4001)
        return None

    token = raw.get("token")
    if not token or not isinstance(token, str):
        await websocket.send_json({"type": "error", "code": "unauthorized", "message": "Missing JWT token"})
        await websocket.close(code=4001)
        return None

    try:
        user_id = verify_access_token(token)
        user = await User.get(PydanticObjectId(user_id))
    except Exception:
        user = None

    if not user or not user.is_active:
        await websocket.send_json({"type": "error", "code": "unauthorized", "message": "Invalid or expired token"})
        await websocket.close(code=4001)
        return None

    return user


async def _build_session_snapshot(session: AIInterviewSession) -> dict[str, Any]:
    """Build current session state snapshot for connect and reconnect restoration."""
    msgs = await AIInterviewMessage.find(
        AIInterviewMessage.session_id == str(session.id)
    ).sort(AIInterviewMessage.created_at).to_list()

    serialized_msgs = []
    last_question = ""
    for m in msgs:
        if m.role == "interviewer":
            last_question = m.content
            serialized_msgs.append(
                {
                    "role": "ai",
                    "content": m.content,
                    "topic": getattr(m, "topic", None),
                    "difficulty": getattr(m, "difficulty", None),
                    "action": getattr(m, "action", None),
                }
            )
        else:
            serialized_msgs.append({"role": "user", "content": m.content})
            serialized_msgs.append(
                {
                    "role": "feedback",
                    "score": m.score,
                    "feedback": m.feedback,
                    "strengths": json.loads(m.strengths) if m.strengths else [],
                    "improvements": json.loads(m.improvements) if m.improvements else [],
                }
            )

    agent_state = session.agent_state or await ai_service.get_checkpoint_state(str(session.id)) or {}
    ctx = agent_state.get("resume_context")
    if isinstance(ctx, dict) and (ctx.get("projects") or ctx.get("experience") or ctx.get("summary")):
        inferred_source = "resume"
    elif isinstance(ctx, dict) and ctx.get("skills"):
        inferred_source = "custom_skills"
    else:
        inferred_source = "none"

    payload: dict[str, Any] = {
        "type": "session_state",
        "session_id": str(session.id),
        "status": session.status,
        "round_type": session.round_type,
        "target_company": session.target_company,
        "target_role": session.target_role,
        "question_number": agent_state.get("question_num", session.total_questions or 1),
        "max_questions": agent_state.get("max_questions", getattr(session, "max_questions", 5)),
        "mode": agent_state.get("mode", getattr(session, "mode", "questions") or "questions"),
        "duration_mins": agent_state.get("duration_mins", getattr(session, "duration_mins", None)),
        "deadline_ts": agent_state.get("deadline_ts", getattr(session, "deadline_ts", None)),
        "experience_level": agent_state.get("experience_level", getattr(session, "experience_level", "fresher") or "fresher"),
        "has_resume": bool(ctx),
        "has_job_description": bool(agent_state.get("job_description") or getattr(session, "job_description", None)),
        "has_memory": bool(agent_state.get("memory_weak_topics")),
        "memory_weak_topics": list(agent_state.get("memory_weak_topics") or []),
        "resume_source": inferred_source,
        "current_question": agent_state.get("current_question", last_question),
        "topic": agent_state.get("topic", session.current_topic or ""),
        "difficulty": agent_state.get("difficulty", session.difficulty or "medium"),
        "action": agent_state.get("action", "start"),
        "action_reason": agent_state.get("action_reason", ""),
        "streak": {
            "good": agent_state.get("good_streak", 0),
            "weak": agent_state.get("weak_streak", 0),
        },
        "difficulty_history": agent_state.get("difficulty_history", list(session.difficulty_history or [])),
        "messages": serialized_msgs,
    }
    if session.status == "completed":
        payload["summary"] = await _finalize_session(session)
    return payload


@ws_router.websocket("/ws/ai-interview/{session_id}")
async def interview_websocket(websocket: WebSocket, session_id: str):
    """Stateful streaming interview WebSocket with first-message JWT auth and reconnect support."""
    await websocket.accept()

    user = await _authenticate_ws(websocket)
    if not user:
        return

    try:
        session_obj_id = PydanticObjectId(session_id)
    except Exception:
        await websocket.send_json({"type": "error", "code": "invalid_session", "message": "Invalid session_id format"})
        await websocket.close(code=4004)
        return

    session = await AIInterviewSession.find_one(
        AIInterviewSession.id == session_obj_id,
        AIInterviewSession.user_id == str(user.id),
    )
    if not session:
        await websocket.send_json({"type": "error", "code": "not_found", "message": "Session not found"})
        await websocket.close(code=4004)
        return

    try:
        snapshot = await _build_session_snapshot(session)
        await websocket.send_json(snapshot)

        while True:
            msg = await websocket.receive_json()
            if not isinstance(msg, dict):
                await websocket.send_json({"type": "error", "message": "Message must be a JSON object"})
                continue

            msg_type = msg.get("type")
            if msg_type == "ping":
                await websocket.send_json({"type": "pong"})
                continue

            if msg_type == "end":
                summary = await _finalize_session(session)
                await websocket.send_json(
                    {
                        "type": "question_done",
                        "question": "",
                        "action": "finish",
                        "should_end": True,
                        "summary": summary,
                    }
                )
                continue

            if msg_type in ("answer", "command", "hint", "skip_topic", "pause"):
                lock = _get_session_lock(session_id)
                if not await lock.try_acquire():
                    await websocket.send_json(
                        {"type": "error", "code": "in_progress", "message": "Previous answer is still being processed"}
                    )
                    continue

                try:
                    # Reload session from DB so state is always fresh across reconnects/REST fallback
                    fresh_session = await AIInterviewSession.find_one(
                        AIInterviewSession.id == session_obj_id,
                        AIInterviewSession.user_id == str(user.id),
                    )
                    if not fresh_session:
                        await websocket.send_json({"type": "error", "message": "Session no longer exists"})
                        break
                    session = fresh_session

                    if session.status != "active":
                        await websocket.send_json({"type": "error", "message": "Session already completed"})
                        continue

                    ws_open = True

                    async def safe_send_event(event: dict[str, Any]) -> None:
                        nonlocal ws_open
                        if not ws_open:
                            return
                        try:
                            await websocket.send_json(event)
                        except Exception:
                            ws_open = False

                    code_snap = str(msg.get("code_snapshot")) if msg.get("code_snapshot") is not None else None
                    code_lang = str(msg.get("code_language")) if msg.get("code_language") is not None else None
                    diagram_snap = msg.get("diagram_snapshot") if isinstance(msg.get("diagram_snapshot"), dict) else None

                    if msg_type != "answer":
                        cmd = str(msg.get("command") or msg_type).strip().lower()
                        if cmd not in ("hint", "skip_topic", "pause"):
                            await safe_send_event({"type": "error", "message": f"Unsupported command: {cmd}"})
                            continue
                        try:
                            cmd_res = await _process_command_turn(
                                session=session,
                                command=cmd,  # type: ignore[arg-type]
                                transport="ws",
                                on_event=safe_send_event,
                                stream=(cmd == "skip_topic"),
                                code_snapshot=code_snap,
                                code_language=code_lang,
                                diagram_snapshot=diagram_snap,
                            )
                        except Exception as exc:
                            logger.exception("WebSocket command error for session %s", session_id)
                            await safe_send_event({"type": "error", "message": str(exc)})
                            continue

                        if cmd == "skip_topic":
                            await safe_send_event(
                                {
                                    "type": "question_done",
                                    "command": "skip_topic",
                                    "question": cmd_res.get("next_question", ""),
                                    "question_number": cmd_res.get("question_number"),
                                    "topic": cmd_res.get("topic"),
                                    "difficulty": cmd_res.get("difficulty"),
                                    "action": cmd_res.get("action"),
                                    "action_reason": cmd_res.get("action_reason"),
                                    "streak": cmd_res.get("streak"),
                                    "source": cmd_res.get("source"),
                                    "should_end": False,
                                }
                            )
                        continue

                    answer_text = str(msg.get("answer") or "").strip()
                    if not answer_text:
                        await websocket.send_json({"type": "error", "message": "Answer cannot be empty"})
                        continue

                    try:
                        turn = await _process_answer_turn(
                            session=session,
                            answer=answer_text,
                            transport="ws",
                            on_event=safe_send_event,
                            stream=True,
                            delivery_metrics=msg.get("delivery_metrics") if isinstance(msg.get("delivery_metrics"), dict) else None,
                            code_snapshot=code_snap,
                            code_language=code_lang,
                            diagram_snapshot=diagram_snap,
                        )
                    except Exception as exc:
                        logger.exception("WebSocket turn error for session %s", session_id)
                        await safe_send_event({"type": "error", "message": str(exc)})
                        continue

                    if turn["should_end"]:
                        summary = await _finalize_session(session)
                        await safe_send_event(
                            {
                                "type": "question_done",
                                "question": "",
                                "question_number": turn["question_number"],
                                "topic": turn["topic"],
                                "difficulty": turn["difficulty"],
                                "action": "finish",
                                "action_reason": turn["action_reason"],
                                "streak": turn["streak"],
                                "source": turn["source"],
                                "should_end": True,
                                "summary": summary,
                            }
                        )
                    else:
                        await safe_send_event(
                            {
                                "type": "question_done",
                                "question": turn["next_question"],
                                "question_number": turn["question_number"],
                                "topic": turn["topic"],
                                "difficulty": turn["difficulty"],
                                "action": turn["action"],
                                "action_reason": turn["action_reason"],
                                "streak": turn["streak"],
                                "source": turn["source"],
                                "should_end": False,
                            }
                        )
                finally:
                    await lock.arelease()
                continue

            await websocket.send_json({"type": "error", "message": f"Unsupported message type: {msg_type}"})

    except WebSocketDisconnect:
        logger.info("WebSocket disconnected for session %s", session_id)
    except Exception as exc:
        logger.warning("WebSocket loop closed for session %s: %s", session_id, exc)


@router.get("/capabilities")
async def ai_interview_capabilities(current_user: User = Depends(get_current_user)):
    """Report optional voice capability without exposing credentials."""
    return {
        "live_voice_available": live_is_available(),
        "live_voice_model": (
            gemini_service.DEFAULT_LIVE_MODEL
            if live_is_available()
            else None
        ),
    }


@ws_router.websocket("/ws/ai-interview/{session_id}/live")
async def live_interview_websocket(websocket: WebSocket, session_id: str):
    """Authenticated Gemini Live audio relay backed by the existing LangGraph interview state."""
    await websocket.accept()

    user = await _authenticate_ws(websocket)
    if not user:
        return

    try:
        session_obj_id = PydanticObjectId(session_id)
    except Exception:
        await websocket.send_json({
            "type": "error",
            "code": "invalid_session",
            "message": "Invalid session_id format",
        })
        await websocket.close(code=4004)
        return

    session = await AIInterviewSession.find_one(
        AIInterviewSession.id == session_obj_id,
        AIInterviewSession.user_id == str(user.id),
    )
    if not session:
        await websocket.send_json({
            "type": "error",
            "code": "not_found",
            "message": "Session not found",
        })
        await websocket.close(code=4004)
        return

    if session.status != "active":
        await websocket.send_json({
            "type": "error",
            "code": "session_completed",
            "message": "Session already completed",
        })
        await websocket.close(code=4000)
        return

    if not live_is_available():
        await websocket.send_json({
            "type": "error",
            "code": "live_unavailable",
            "message": "Gemini Live is not configured",
        })
        await websocket.close(code=4003)
        return

    last_question = await AIInterviewMessage.find(
        AIInterviewMessage.session_id == str(session.id),
        AIInterviewMessage.role == "interviewer",
    ).sort(-AIInterviewMessage.created_at).first_or_none()
    opening_question = last_question.content if last_question else "Please introduce the interview and ask the opening question."

    agent_state = (
        session.agent_state
        or await ai_service.get_checkpoint_state(str(session.id))
        or _reconstruct_state_from_session(session, opening_question)
    )
    resume_context = agent_state.get("resume_context")
    job_description = agent_state.get("job_description") or session.job_description
    live_voice_rules = (
        "\n\n## Real-Time Voice Interview Protocol\n"
        "- You are speaking aloud in a live, real-time voice interview.\n"
        "- Keep spoken responses natural, concise, and conversational without markdown or bullet lists.\n"
        "- When instructed with [ASK_QUESTION]: ask ONLY that exact question clearly and conversationally, then wait silently for the candidate.\n"
        "- When the candidate finishes speaking an answer: give only a brief, natural 1-sentence acknowledgment "
        "(for example: 'Got it, thank you — let me note that down and move to the next question.') and DO NOT invent or ask a new question yourself, "
        "because the orchestrator will immediately provide [ASK_QUESTION] or [INTERVIEW_COMPLETE].\n"
        "- When instructed with [HINT]: share that hint briefly in a supportive spoken tone.\n"
        "- When instructed with [INTERVIEW_COMPLETE]: thank the candidate warmly and wrap up the interview in 1-2 sentences."
    )
    system_instruction = (
        build_system_prompt(
            company=session.target_company,
            role=session.target_role,
            round_type=session.round_type,
            difficulty=agent_state.get("difficulty") or session.difficulty,
            resume_context=resume_context if isinstance(resume_context, dict) else None,
            experience_level=agent_state.get("experience_level") or session.experience_level,
            job_description=job_description,
            story_context=agent_state.get("story_context"),
        )
        + live_voice_rules
    )

    candidate_turn_parts: list[str] = []
    interviewer_turn_parts: list[str] = []
    live_started_ts = time.time()
    barge_in_count = 0
    pause_timestamps: list[float] = []
    eval_tasks: set[asyncio.Task[Any]] = set()

    try:
        async with connect_live_session(system_instruction=system_instruction) as live_session:
            await websocket.send_json({"type": "status", "status": "connecting"})
            await send_live_text(
                live_session,
                f"[ASK_QUESTION] Begin the interview now. Greet the candidate briefly and ask this exact opening question: {opening_question}",
            )
            await websocket.send_json({
                "type": "interviewer_transcript",
                "text": opening_question,
                "final": True,
            })
            await websocket.send_json({"type": "status", "status": "listening"})

            async def handle_candidate_turn(candidate_answer: str) -> None:
                nonlocal session, live_started_ts, barge_in_count, pause_timestamps
                lock = _get_session_lock(session_id)
                if not await lock.try_acquire():
                    await websocket.send_json({
                        "type": "error",
                        "code": "in_progress",
                        "message": "Previous Live answer is still being processed",
                    })
                    return
                try:
                    await websocket.send_json({"type": "status", "status": "thinking"})
                    fresh_session = await AIInterviewSession.find_one(
                        AIInterviewSession.id == session_obj_id,
                        AIInterviewSession.user_id == str(user.id),
                    )
                    if not fresh_session:
                        await websocket.send_json({
                            "type": "error",
                            "code": "not_found",
                            "message": "Session no longer exists",
                        })
                        return
                    session = fresh_session
                    if session.status != "active":
                        return

                    turn = await _process_answer_turn(
                        session,
                        candidate_answer,
                        transport="live",
                        delivery_metrics={
                            "transport": "live",
                            "live_latency_ms": max(0, round((time.time() - live_started_ts) * 1000)),
                            "barge_in_count": barge_in_count,
                            "pause_timestamps": pause_timestamps,
                        },
                    )
                    live_started_ts = time.time()
                    barge_in_count = 0
                    pause_timestamps = []

                    if turn["should_end"]:
                        await send_live_text(
                            live_session,
                            "[INTERVIEW_COMPLETE] Thank the candidate warmly for their time and let them know the interview summary is ready.",
                        )
                        summary = await _finalize_session(session)
                        await websocket.send_json({
                            "type": "question_done",
                            "question": "",
                            "action": "finish",
                            "should_end": True,
                            "summary": summary,
                        })
                    else:
                        next_question = turn["next_question"]
                        await websocket.send_json({
                            "type": "feedback",
                            "score": turn["score"],
                            "feedback": turn["feedback"],
                            "strengths": turn["strengths"],
                            "improvements": turn["improvements"],
                        })
                        await websocket.send_json({
                            "type": "question_done",
                            "question": next_question,
                            "question_number": turn["question_number"],
                            "topic": turn["topic"],
                            "difficulty": turn["difficulty"],
                            "action": turn["action"],
                            "should_end": False,
                        })
                        await websocket.send_json({"type": "status", "status": "speaking"})
                        await send_live_text(
                            live_session,
                            f"[ASK_QUESTION] Ask the candidate this exact next question: {next_question}",
                        )
                except Exception as exc:
                    logger.warning("Live turn processing failed for session %s: %s", session_id, exc)
                    await websocket.send_json({
                        "type": "error",
                        "code": "turn_error",
                        "message": "Could not evaluate that answer. Please try again.",
                    })
                    await websocket.send_json({"type": "status", "status": "listening"})
                finally:
                    await lock.arelease()

            def schedule_candidate_turn(answer_text: str) -> None:
                task = asyncio.create_task(handle_candidate_turn(answer_text))
                eval_tasks.add(task)
                task.add_done_callback(eval_tasks.discard)

            async def receive_client() -> None:
                nonlocal barge_in_count, session
                while True:
                    raw = await websocket.receive()
                    if raw.get("type") == "websocket.disconnect":
                        return

                    if "text" in raw:
                        try:
                            msg = json.loads(raw["text"])
                        except Exception:
                            await websocket.send_json({
                                "type": "error",
                                "code": "live_unavailable",
                                "message": "Invalid Live voice message",
                            })
                            continue
                        if not isinstance(msg, dict):
                            continue

                        msg_type = msg.get("type")
                        if msg_type == "ping":
                            await websocket.send_json({"type": "pong"})
                        elif msg_type == "audio" and isinstance(msg.get("data"), str):
                            await send_live_audio(live_session, msg["data"])
                        elif msg_type == "audio_stream_end":
                            await send_live_audio_stream_end(live_session)
                        elif msg_type == "text_answer" and isinstance(msg.get("text"), str):
                            typed = msg["text"].strip()
                            if typed:
                                await websocket.send_json({
                                    "type": "candidate_transcript",
                                    "text": typed,
                                    "final": True,
                                })
                                schedule_candidate_turn(typed)
                        elif msg_type == "command":
                            cmd = str(msg.get("command") or "").strip().lower()
                            if cmd in ("hint", "skip_topic"):
                                lock = _get_session_lock(session_id)
                                if await lock.try_acquire():
                                    try:
                                        fresh_session = await AIInterviewSession.find_one(
                                            AIInterviewSession.id == session_obj_id,
                                            AIInterviewSession.user_id == str(user.id),
                                        )
                                        if fresh_session and fresh_session.status == "active":
                                            session = fresh_session
                                            cmd_res = await _process_command_turn(
                                                session=session,
                                                command=cmd,  # type: ignore[arg-type]
                                                transport="live",
                                            )
                                            if cmd == "hint":
                                                await websocket.send_json({
                                                    "type": "hint",
                                                    "hint": cmd_res.get("hint", ""),
                                                    "topic": cmd_res.get("topic"),
                                                    "question_number": cmd_res.get("question_number"),
                                                })
                                                await send_live_text(
                                                    live_session,
                                                    f"[HINT] Share this brief hint aloud: {cmd_res.get('hint', '')}",
                                                )
                                            else:
                                                next_q = cmd_res.get("next_question", "")
                                                await websocket.send_json({
                                                    "type": "question_done",
                                                    "command": "skip_topic",
                                                    "question": next_q,
                                                    "question_number": cmd_res.get("question_number"),
                                                    "topic": cmd_res.get("topic"),
                                                    "difficulty": cmd_res.get("difficulty"),
                                                    "action": cmd_res.get("action"),
                                                    "should_end": False,
                                                })
                                                await send_live_text(
                                                    live_session,
                                                    f"[ASK_QUESTION] Smoothly switch topics and ask this exact question: {next_q}",
                                                )
                                    finally:
                                        await lock.arelease()
                        elif msg_type == "barge_in":
                            barge_in_count += 1
                            pause_timestamps.append(time.time())
                            await send_live_activity_start(live_session)
                            await websocket.send_json({
                                "type": "interrupted",
                                "interrupted": True,
                                "reason": "candidate_barge_in",
                            })
                        elif msg_type == "mute":
                            await send_live_audio_stream_end(live_session)
                            await websocket.send_json({"type": "status", "status": "muted"})
                        elif msg_type == "end":
                            summary = await _finalize_session(session)
                            await websocket.send_json({
                                "type": "question_done",
                                "question": "",
                                "action": "finish",
                                "should_end": True,
                                "summary": summary,
                            })
                            return

                    if "bytes" in raw:
                        chunk = raw["bytes"]
                        await send_live_audio(
                            live_session,
                            base64.b64encode(chunk).decode("ascii"),
                        )

            async def receive_gemini() -> None:
                nonlocal candidate_turn_parts, interviewer_turn_parts, barge_in_count
                while True:
                    received_any = False
                    async for response in live_session.receive():
                        received_any = True
                        server_content = getattr(response, "server_content", None)
                        if server_content is None:
                            continue

                        interrupted = bool(getattr(server_content, "interrupted", False))
                        if interrupted:
                            interviewer_turn_parts = []
                            barge_in_count += 1
                            pause_timestamps.append(time.time())
                            await websocket.send_json({
                                "type": "interrupted",
                                "interrupted": True,
                                "reason": "model_interruption",
                            })

                        interim = getattr(server_content, "interim_input_transcription", None)
                        if interim is not None:
                            interim_text = getattr(interim, "text", None)
                            if isinstance(interim_text, str) and interim_text.strip():
                                preview = " ".join([*candidate_turn_parts, interim_text.strip()]).strip()
                                await websocket.send_json({
                                    "type": "candidate_transcript",
                                    "text": preview,
                                    "final": False,
                                })

                        input_transcription = getattr(server_content, "input_transcription", None)
                        if input_transcription is not None:
                            transcript_text = getattr(input_transcription, "text", None)
                            if isinstance(transcript_text, str) and transcript_text.strip():
                                candidate_turn_parts.append(transcript_text.strip())
                                await websocket.send_json({
                                    "type": "candidate_transcript",
                                    "text": " ".join(candidate_turn_parts),
                                    "final": False,
                                })

                        output_transcription = getattr(server_content, "output_transcription", None)
                        if output_transcription is not None:
                            transcript_text = getattr(output_transcription, "text", None)
                            if isinstance(transcript_text, str) and transcript_text:
                                interviewer_turn_parts.append(transcript_text)
                                accumulated = "".join(interviewer_turn_parts).strip()
                                if accumulated:
                                    await websocket.send_json({
                                        "type": "interviewer_transcript",
                                        "text": accumulated,
                                        "final": False,
                                    })

                        model_turn = getattr(server_content, "model_turn", None)
                        if model_turn is not None:
                            for part in getattr(model_turn, "parts", []) or []:
                                inline = getattr(part, "inline_data", None)
                                if inline is None:
                                    continue
                                data = getattr(inline, "data", None)
                                encoded = encode_live_audio_chunk(data)
                                if not encoded:
                                    continue
                                await websocket.send_json({
                                    "type": "audio",
                                    "mime": "audio/pcm;rate=24000",
                                    "data": encoded,
                                })

                        if getattr(server_content, "turn_complete", False):
                            if interviewer_turn_parts:
                                final_interviewer_text = "".join(interviewer_turn_parts).strip()
                                interviewer_turn_parts = []
                                if final_interviewer_text:
                                    await websocket.send_json({
                                        "type": "interviewer_transcript",
                                        "text": final_interviewer_text,
                                        "final": True,
                                    })

                            candidate_answer = " ".join(candidate_turn_parts).strip()
                            candidate_turn_parts = []
                            if not candidate_answer:
                                continue

                            await websocket.send_json({
                                "type": "candidate_transcript",
                                "text": candidate_answer,
                                "final": True,
                            })
                            schedule_candidate_turn(candidate_answer)

                    if not received_any:
                        return

            client_task = asyncio.create_task(receive_client())
            gemini_task = asyncio.create_task(receive_gemini())
            done, pending = await asyncio.wait(
                {client_task, gemini_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            for task in list(eval_tasks):
                task.cancel()
            await asyncio.gather(*pending, *eval_tasks, return_exceptions=True)
    except WebSocketDisconnect:
        logger.info("Live voice WebSocket disconnected for session %s", session_id)
    except LiveQuotaError as exc:
        await websocket.send_json({
            "type": "error",
            "code": "quota_exceeded",
            "message": "Gemini Live quota exceeded",
        })
        await websocket.close(code=4003)
    except LiveUnavailableError as exc:
        await websocket.send_json({
            "type": "error",
            "code": "live_unavailable",
            "message": "Gemini Live is temporarily unavailable",
        })
        await websocket.close(code=4003)
    except Exception as exc:
        logger.warning("Live voice relay failed for session %s: %s", session_id, exc)
        await websocket.send_json({
            "type": "error",
            "code": "live_unavailable",
            "message": "Gemini Live disconnected",
        })
        await websocket.close(code=4003)


# ─── History & Analytics ──────────────────────────────────────────────────────

@router.get("/memory")
async def get_candidate_memory(
    round_type: Optional[str] = Query(default=None),
    current_user: User = Depends(get_current_user),
):
    """Return cross-session weak/mastered topic memories for the authenticated user."""
    memories = await ai_service.load_user_candidate_memory(str(current_user.id), round_type=round_type)
    return {"memories": memories}


@router.get("/history")
async def get_history(
    current_user: User = Depends(get_current_user),
):
    sessions = await AIInterviewSession.find(
        AIInterviewSession.user_id == str(current_user.id)
    ).sort(-AIInterviewSession.created_at).limit(20).to_list()

    return [
        {
            "id": str(s.id),
            "round_type": s.round_type,
            "status": s.status,
            "target_company": s.target_company,
            "target_role": s.target_role,
            "difficulty": s.difficulty,
            "current_topic": getattr(s, "current_topic", None),
            "total_questions": s.total_questions,
            "avg_score": s.avg_score,
            "duration_secs": s.duration_secs,
            "created_at": s.created_at.isoformat() if s.created_at else None,
        }
        for s in sessions
    ]


@router.get("/analytics")
async def get_analytics(
    current_user: User = Depends(get_current_user),
):
    uid = str(current_user.id)
    sessions = await AIInterviewSession.find(
        AIInterviewSession.user_id == uid,
        AIInterviewSession.status == "completed",
    ).sort(-AIInterviewSession.created_at).to_list()

    by_type = {"hr": [], "technical": [], "behavioral": [], "dsa": [], "system_design": [], "resume_grill": []}
    for s in sessions:
        if s.avg_score is not None:
            by_type.setdefault(s.round_type, []).append(s.avg_score)

    return {
        "total_sessions": len(sessions),
        "avg_score": round(sum(s.avg_score or 0 for s in sessions) / max(len(sessions), 1), 1),
        "by_round_type": {k: {"count": len(v), "avg": round(sum(v) / max(len(v), 1), 1)} for k, v in by_type.items()},
        "recent_scores": [
            {
                "type": s.round_type,
                "company": s.target_company,
                "score": s.avg_score,
                "date": s.created_at.isoformat() if s.created_at else None,
            }
            for s in sessions[:10]
        ],
    }


# ─── Helpers ──────────────────────────────────────────────────────────────────

async def _build_conversation(session_id: str) -> list[dict]:
    msgs = await AIInterviewMessage.find(
        AIInterviewMessage.session_id == session_id
    ).sort(AIInterviewMessage.created_at).to_list()

    conv = []
    for m in msgs:
        role = "assistant" if m.role == "interviewer" else "user"
        conv.append({"role": role, "content": m.content})
    return conv


async def _get_question_for_answer(session_id: str, answer_created_at: datetime) -> str:
    q = await AIInterviewMessage.find(
        AIInterviewMessage.session_id == session_id,
        AIInterviewMessage.role == "interviewer",
        AIInterviewMessage.created_at < answer_created_at,
    ).sort(-AIInterviewMessage.created_at).first_or_none()
    return q.content if q else ""


# ─── Companies ────────────────────────────────────────────────────────────────

@router.get("/companies")
def get_companies():
    return [
        {"name": "Google", "logo": "https://upload.wikimedia.org/wikipedia/commons/2/2f/Google_2015_logo.svg", "roles": ["SDE", "Frontend", "Backend", "Data Science"], "difficulty": "Advanced", "rounds": ["Technical", "System Design", "Behavioral"]},
        {"name": "Amazon", "logo": "https://upload.wikimedia.org/wikipedia/commons/a/a9/Amazon_logo.svg", "roles": ["SDE", "Frontend", "Backend", "Data Science"], "difficulty": "Advanced", "rounds": ["Technical", "System Design", "Leadership"]},
        {"name": "Microsoft", "logo": "https://upload.wikimedia.org/wikipedia/commons/9/96/Microsoft_logo_%(2012%).svg", "roles": ["SDE", "Frontend", "Backend"], "difficulty": "Advanced", "rounds": ["Technical", "System Design", "HR"]},
        {"name": "Meta", "logo": "https://upload.wikimedia.org/wikipedia/commons/7/7b/Meta_Platforms_Inc._logo.svg", "roles": ["SDE", "Frontend", "Backend"], "difficulty": "Advanced", "rounds": ["Technical", "System Design", "Behavioral"]},
        {"name": "Apple", "logo": "https://upload.wikimedia.org/wikipedia/commons/f/fa/Apple_logo_black.svg", "roles": ["SDE", "Frontend", "Backend"], "difficulty": "Advanced", "rounds": ["Technical", "System Design", "HR"]},
        {"name": "Netflix", "logo": "https://upload.wikimedia.org/wikipedia/commons/0/08/Netflix_2015_logo.svg", "roles": ["SDE", "Backend", "Data Science"], "difficulty": "Advanced", "rounds": ["Technical", "System Design", "Behavioral"]},
        {"name": "Adobe", "logo": "https://upload.wikimedia.org/wikipedia/commons/d/d5/Adobe_Corporate_Logo.svg", "roles": ["SDE", "Frontend", "Backend"], "difficulty": "Intermediate", "rounds": ["Technical", "HR"]},
        {"name": "Flipkart", "logo": "https://upload.wikimedia.org/wikipedia/en/7/7a/Flipkart_logo.svg", "roles": ["SDE", "Frontend", "Backend"], "difficulty": "Intermediate", "rounds": ["Technical", "System Design", "HR"]},
        {"name": "TCS", "logo": "https://upload.wikimedia.org/wikipedia/commons/b/b1/Tata_Consultancy_Services_Logo.svg", "roles": ["System Engineer", "Digital"], "difficulty": "Beginner", "rounds": ["Aptitude", "Technical", "HR"]},
        {"name": "Infosys", "logo": "https://upload.wikimedia.org/wikipedia/commons/9/95/Infosys_logo.svg", "roles": ["Systems Engineer", "Specialist Programmer"], "difficulty": "Beginner", "rounds": ["Aptitude", "Technical", "HR"]},
        {"name": "Wipro", "logo": "https://upload.wikimedia.org/wikipedia/commons/a/a0/Wipro_Primary_Logo_Color_RGB.svg", "roles": ["Project Engineer"], "difficulty": "Beginner", "rounds": ["Aptitude", "Technical", "HR"]},
        {"name": "Accenture", "logo": "https://upload.wikimedia.org/wikipedia/commons/c/cd/Accenture.svg", "roles": ["ASE", "FSE"], "difficulty": "Beginner", "rounds": ["Aptitude", "Technical", "HR"]},
    ]
