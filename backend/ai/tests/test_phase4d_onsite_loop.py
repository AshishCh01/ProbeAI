import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

from beanie import PydanticObjectId
from fastapi.testclient import TestClient

from backend.app import app
from backend.auth.dependencies import get_current_user
from backend.models.documents import LoopSession, __beanie_models__
from backend.routers import ai_interview_router
from backend.services.interview_export import render_hiring_packet_markdown, render_hiring_packet_pdf


def _user():
    return SimpleNamespace(
        id=PydanticObjectId(),
        email="loop@test.ai",
        name="Loop Tester",
        is_active=True,
        avatar_url=None,
        created_at=datetime.now(timezone.utc),
    )


def test_loop_session_model_is_registered():
    assert LoopSession in __beanie_models__


def test_loop_creation_and_ownership_with_fake_document(monkeypatch):
    stores: dict[str, dict] = {}

    class FakeLoopSession:
        id = PydanticObjectId()
        user_id = ""
        created_at = datetime.now(timezone.utc)
        completed_at = None

        def __init__(self, **kwargs):
            self.id = PydanticObjectId()
            self.user_id = kwargs["user_id"]
            self.target_company = kwargs.get("target_company")
            self.target_role = kwargs.get("target_role")
            self.experience_level = kwargs.get("experience_level", "fresher")
            self.resume_id = kwargs.get("resume_id")
            self.job_description = kwargs.get("job_description")
            self.rounds = kwargs.get("rounds", [])
            self.current_round_index = kwargs.get("current_round_index", 0)
            self.status = kwargs.get("status", "active")
            self.hiring_packet = kwargs.get("hiring_packet")
            self.created_at = kwargs.get("created_at", datetime.now(timezone.utc))
            self.completed_at = kwargs.get("completed_at")

        async def insert(self):
            stores[str(self.id)] = self
            return self

        async def save(self):
            stores[str(self.id)] = self
            return self

        @classmethod
        def find(cls, *filters):
            class Query:
                def sort(self, *args):
                    return self

                async def to_list(self):
                    return list(stores.values())

            return Query()

        @classmethod
        async def find_one(cls, *filters):
            for loop in stores.values():
                if getattr(loop, "id", None) and str(loop.id) in stores:
                    return loop
            return None

    async def fake_start(payload, current_user):
        sid = f"session-{payload.round_type}"
        return {
            "session_id": sid,
            "round_type": payload.round_type,
            "question": f"Opening {payload.round_type} question",
            "question_number": 1,
            "source": "fallback",
            "difficulty": "medium",
            "topic": "general",
            "action": "start",
            "action_reason": "Opening question",
            "streak": {"good": 0, "weak": 0},
        }

    monkeypatch.setattr(ai_interview_router, "LoopSession", FakeLoopSession)
    monkeypatch.setattr(ai_interview_router, "start_interview", fake_start)

    user = _user()
    client = TestClient(app)
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        response = client.post(
            "/ai-interview/loops/start",
            json={
                "rounds": ["dsa", "system_design", "behavioral"],
                "target_company": "Google",
                "target_role": "SDE",
                "experience_level": "fresher",
                "max_questions": 5,
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["loop"]["rounds"][0]["status"] == "active"
        assert body["loop"]["rounds"][1]["status"] == "pending"
        assert body["current_session"]["round_type"] == "dsa"

        loop_id = body["loop_id"]
        detail = client.get(f"/ai-interview/loops/{loop_id}")
        assert detail.status_code == 200

        bad = client.post(
            "/ai-interview/loops/start",
            json={"rounds": ["dsa", "invalid"], "max_questions": 5},
        )
        assert bad.status_code == 400
    finally:
        app.dependency_overrides.clear()


def test_deterministic_hiring_verdict_thresholds():
    loop = SimpleNamespace(
        target_company="Google",
        target_role="SDE",
        experience_level="fresher",
        rounds=[],
    )

    strong = ai_interview_router._derive_hiring_packet(
        loop,
        [
            {"round_type": "dsa", "avg_score": 85},
            {"round_type": "system_design", "avg_score": 84},
            {"round_type": "behavioral", "avg_score": 82},
        ],
    )
    assert strong["verdict"] == "Strong Hire"

    hire = ai_interview_router._derive_hiring_packet(
        loop,
        [
            {"round_type": "dsa", "avg_score": 70},
            {"round_type": "behavioral", "avg_score": 68},
        ],
    )
    assert hire["verdict"] == "Hire"

    lean_hire = ai_interview_router._derive_hiring_packet(
        loop,
        [{"round_type": "technical", "avg_score": 55}],
    )
    assert lean_hire["verdict"] == "Lean Hire"

    lean_no = ai_interview_router._derive_hiring_packet(
        loop,
        [{"round_type": "hr", "avg_score": 54}],
    )
    assert lean_no["verdict"] == "Lean No Hire"


def test_loop_packet_markdown_and_pdf_exports(monkeypatch):
    loop = SimpleNamespace(
        target_company="Google",
        target_role="SDE",
        experience_level="fresher",
        rounds=[],
    )
    packet = ai_interview_router._derive_hiring_packet(
        loop,
        [
            {"round_type": "dsa", "avg_score": 75},
            {"round_type": "system_design", "avg_score": 70},
        ],
    )
    packet = asyncio.run(ai_interview_router._enrich_hiring_packet(packet))
    md = render_hiring_packet_markdown(packet)
    assert "Hiring Committee Packet" in md
    assert packet["verdict"] in md

    monkeypatch.setattr(ai_interview_router.gemini_service, "HAS_GEMINI", False)
    packet = asyncio.run(ai_interview_router._enrich_hiring_packet(packet))
    pdf = render_hiring_packet_pdf(packet)
    assert isinstance(pdf, bytes)
    assert pdf.startswith(b"%PDF")


def test_loop_advances_and_completes(monkeypatch):
    loop = SimpleNamespace(
        id=PydanticObjectId(),
        user_id="loop-user",
        status="active",
        target_company="Google",
        target_role="SDE",
        experience_level="fresher",
        resume_id=None,
        job_description=None,
        current_round_index=0,
        rounds=[
            {
                "round_index": 0,
                "round_type": "dsa",
                "max_questions": 5,
                "status": "active",
                "session_id": "session-1",
                "avg_score": None,
                "final_difficulty": None,
            },
            {
                "round_index": 1,
                "round_type": "behavioral",
                "max_questions": 5,
                "status": "pending",
                "session_id": None,
                "avg_score": None,
                "final_difficulty": None,
            },
        ],
        hiring_packet=None,
        completed_at=None,
        created_at=datetime.now(timezone.utc),
    )

    async def fake_get_loop(loop_id, user_id):
        return loop

    async def fake_get_session(session_id, user_id):
        return SimpleNamespace(id=PydanticObjectId(), status="active")

    async def fake_finalize(session):
        return {"avg_score": 72, "final_difficulty": "medium"}

    async def fake_collect(session):
        return {
            "round_type": "dsa" if session.id != PydanticObjectId else "dsa",
            "avg_score": 72,
            "final_difficulty": "medium",
        }

    async def fake_start(payload, current_user):
        return {
            "session_id": "session-2",
            "round_type": payload.round_type,
            "question": "Opening question",
        }

    async def fake_enrich(packet):
        packet["committee_summary"] = "Deterministic test summary."
        return packet

    monkeypatch.setattr(ai_interview_router, "_get_loop_for_user", fake_get_loop)
    monkeypatch.setattr(ai_interview_router, "_get_session_for_user", fake_get_session)
    monkeypatch.setattr(ai_interview_router, "_finalize_session", fake_finalize)
    monkeypatch.setattr(ai_interview_router, "_collect_session_report", fake_collect)
    monkeypatch.setattr(ai_interview_router, "start_interview", fake_start)
    monkeypatch.setattr(ai_interview_router, "_enrich_hiring_packet", fake_enrich)

    loop_save_calls = {"count": 0}

    async def fake_save():
        loop_save_calls["count"] += 1

    loop.save = fake_save
    user = _user()

    advanced = asyncio.run(ai_interview_router.advance_loop("loop-id", user))
    assert advanced["finished"] is False
    assert advanced["loop"]["current_round_index"] == 1
    assert loop.rounds[1]["status"] == "active"
    assert loop.rounds[1]["session_id"] == "session-2"

    loop.current_round_index = 1
    loop.rounds[1]["status"] = "active"
    loop.rounds[1]["session_id"] = "session-2"

    async def fake_collect_second(session):
        return {
            "round_type": "behavioral",
            "avg_score": 76,
            "final_difficulty": "medium",
        }

    monkeypatch.setattr(ai_interview_router, "_collect_session_report", fake_collect_second)
    completed = asyncio.run(ai_interview_router.advance_loop("loop-id", user))
    assert completed["finished"] is True
    assert loop.status == "completed"
    assert loop.hiring_packet["verdict"] in (
        "Strong Hire",
        "Hire",
        "Lean Hire",
        "Lean No Hire",
    )

    async def fake_get_completed_loop(loop_id, user_id):
        return loop

    monkeypatch.setattr(ai_interview_router, "_get_loop_for_user", fake_get_completed_loop)
    md_response = asyncio.run(
        ai_interview_router.export_loop_packet(
            str(loop.id),
            format="md",
            current_user=user,
        )
    )
    assert md_response.media_type.startswith("text/markdown")

    pdf_response = asyncio.run(
        ai_interview_router.export_loop_packet(
            str(loop.id),
            format="pdf",
            current_user=user,
        )
    )
    assert pdf_response.media_type == "application/pdf"


def test_hiring_packet_preserves_zero_round_scores():
    loop = SimpleNamespace(
        target_company=None,
        target_role=None,
        experience_level="fresher",
        rounds=[],
    )
    packet = ai_interview_router._derive_hiring_packet(
        loop,
        [
            {"round_type": "dsa", "avg_score": 80},
            {"round_type": "system_design", "avg_score": 0},
            {"round_type": "behavioral", "avg_score": 70},
        ],
    )
    assert packet["overall"] == 50.0
    assert packet["competencies"]["architecture"] == 0.0
    assert packet["verdict"] == "Lean No Hire"


def test_serialize_loop_includes_use_resume():
    loop = SimpleNamespace(
        id=PydanticObjectId(),
        target_company=None,
        target_role=None,
        experience_level="fresher",
        resume_id="resume-123",
        job_description=None,
        rounds=[],
        current_round_index=0,
        status="active",
        hiring_packet=None,
        created_at=datetime.now(timezone.utc),
        completed_at=None,
    )
    serialized = ai_interview_router._serialize_loop(loop)
    assert serialized["use_resume"] is True


def test_get_session_snapshot_endpoint(monkeypatch):
    user = _user()
    fake_session = SimpleNamespace(id=PydanticObjectId())

    async def fake_get_session(session_id, user_id):
        assert user_id == str(user.id)
        return fake_session

    async def fake_build_snapshot(session):
        return {
            "type": "session_state",
            "session_id": str(session.id),
            "status": "active",
            "max_questions": 10,
            "messages": [{"role": "ai", "content": "Opening question"}],
        }

    monkeypatch.setattr(ai_interview_router, "_get_session_for_user", fake_get_session)
    monkeypatch.setattr(ai_interview_router, "_build_session_snapshot", fake_build_snapshot)

    client = TestClient(app)
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        res = client.get(f"/ai-interview/sessions/{fake_session.id}")
        assert res.status_code == 200
        body = res.json()
        assert body["session_id"] == str(fake_session.id)
        assert body["max_questions"] == 10
        assert body["messages"][0]["content"] == "Opening question"
    finally:
        app.dependency_overrides.clear()
