"""Regression tests ensuring REST /respond and /command reject duplicate submits."""

import asyncio
from types import SimpleNamespace

import httpx

from backend.app import app
from backend.auth.dependencies import get_current_user
from backend.routers import ai_interview_router


def test_rest_respond_rejects_overlapping_double_submit(monkeypatch):
    user = SimpleNamespace(id="user-double-1", email="dup@test.local")
    session = SimpleNamespace(
        id="sess-double-1",
        user_id="user-double-1",
        status="active",
        total_questions=0,
    )
    turn_calls = 0

    async def fake_get_session(session_id: str, user_id: str):
        assert session_id == "sess-double-1"
        assert user_id == "user-double-1"
        return session

    async def fake_process_answer_turn(*args, **kwargs):
        nonlocal turn_calls
        turn_calls += 1
        await asyncio.sleep(0.15)
        session.total_questions += 1
        return {
            "question_number": session.total_questions,
            "question": "Follow-up question",
            "should_end": False,
        }

    app.dependency_overrides[get_current_user] = lambda: user
    monkeypatch.setattr(ai_interview_router, "_get_session_for_user", fake_get_session)
    monkeypatch.setattr(ai_interview_router, "_process_answer_turn", fake_process_answer_turn)

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await asyncio.gather(
                client.post("/ai-interview/respond", json={"session_id": "sess-double-1", "answer": "Ans"}),
                client.post("/ai-interview/respond", json={"session_id": "sess-double-1", "answer": "Ans"}),
                client.post("/ai-interview/respond", json={"session_id": "sess-double-1", "answer": "Ans"}),
            )

    try:
        r1, r2, r3 = asyncio.run(_run())
        statuses = sorted([r1.status_code, r2.status_code, r3.status_code])
        assert statuses == [200, 409, 409]
        assert turn_calls == 1
    finally:
        app.dependency_overrides.clear()


def test_rest_command_rejects_overlapping_submit(monkeypatch):
    user = SimpleNamespace(id="user-double-2", email="dup2@test.local")
    session = SimpleNamespace(
        id="sess-double-2",
        user_id="user-double-2",
        status="active",
        total_questions=1,
    )
    cmd_calls = 0

    async def fake_get_session(session_id: str, user_id: str):
        return session

    async def fake_process_command_turn(*args, **kwargs):
        nonlocal cmd_calls
        cmd_calls += 1
        await asyncio.sleep(0.15)
        return {"command": "hint", "question_number": 1, "hint": "Think O(n)."}

    app.dependency_overrides[get_current_user] = lambda: user
    monkeypatch.setattr(ai_interview_router, "_get_session_for_user", fake_get_session)
    monkeypatch.setattr(ai_interview_router, "_process_command_turn", fake_process_command_turn)

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await asyncio.gather(
                client.post("/ai-interview/command", json={"session_id": "sess-double-2", "command": "hint"}),
                client.post("/ai-interview/command", json={"session_id": "sess-double-2", "command": "hint"}),
            )

    try:
        r1, r2 = asyncio.run(_run())
        assert sorted([r1.status_code, r2.status_code]) == [200, 409]
        assert cmd_calls == 1
    finally:
        app.dependency_overrides.clear()


def test_rest_respond_rejects_stale_expected_turn(monkeypatch):
    user = SimpleNamespace(id="user-double-3", email="dup3@test.local")
    session = SimpleNamespace(
        id="sess-double-3",
        user_id="user-double-3",
        status="active",
        total_questions=0,
    )
    turn_calls = 0

    async def fake_get_session(session_id: str, user_id: str):
        return session

    async def fake_process_answer_turn(*args, **kwargs):
        nonlocal turn_calls
        turn_calls += 1
        session.total_questions += 1
        return {"question_number": session.total_questions, "should_end": False}

    app.dependency_overrides[get_current_user] = lambda: user
    monkeypatch.setattr(ai_interview_router, "_get_session_for_user", fake_get_session)
    monkeypatch.setattr(ai_interview_router, "_process_answer_turn", fake_process_answer_turn)

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            first = await client.post(
                "/ai-interview/respond",
                json={"session_id": "sess-double-3", "answer": "First", "expected_turn": 0},
            )
            stale = await client.post(
                "/ai-interview/respond",
                json={"session_id": "sess-double-3", "answer": "First", "expected_turn": 0},
            )
            return first, stale

    try:
        first, stale = asyncio.run(_run())
        assert first.status_code == 200
        assert stale.status_code == 409
        assert "Turn mismatch" in stale.json()["detail"]
        assert turn_calls == 1
    finally:
        app.dependency_overrides.clear()
