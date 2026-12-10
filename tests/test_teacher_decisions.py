import asyncio

import pytest
from fastapi.testclient import TestClient

from school.api.app import create_app
from school.domain.teacher import DecisionOutcome, DecisionValidationError, TeacherDecision
from school.jobs.executor import JobExecutor
from school.jobs.storage import SqliteStore

STUDENT = {"X-User-Id": "alice", "X-Role": "student"}
TEACHER = {"X-User-Id": "t1", "X-Role": "teacher"}
OTHER = {"X-User-Id": "t2", "X-Role": "teacher"}


async def analyze(job):
    return {"score": 0.9, "evidence": [1]}


def make(tmp_path, db="db.sqlite"):
    store = SqliteStore(str(tmp_path / db))
    app = create_app(store, JobExecutor(store, analyze), teacher_assignments={"t1": {"a1"}})
    return app, store


def submit_and_analyze(c):
    c.post("/submissions", headers=STUDENT, json={
        "submission_id": "s1", "student_id": "alice", "assignment_id": "a1",
        "code": "print(1)", "ai_declaration": {"used": True}})
    jid = c.post("/submissions/s1/analysis", headers=STUDENT, json={
        "analyzer_id": "a", "config_hash": "c", "idempotency_key": "k"}).json()["job_id"]
    for _ in range(50):
        if c.get(f"/jobs/{jid}", headers=STUDENT).json()["status"] == "succeeded":
            break
    return jid


def test_policy_violation_requires_rationale():
    with pytest.raises(DecisionValidationError):
        TeacherDecision.create("r", "t1", "policy_violation", "   ")
    assert TeacherDecision.create("r", "t1", "no_issue", "").rationale == ""


def test_analyzer_does_not_assign_outcome(tmp_path):
    app, store = make(tmp_path)
    with TestClient(app) as c:
        jid = submit_and_analyze(c)
        assert c.get(f"/reports/{jid}/decisions", headers=TEACHER).json() == []
        body = c.get(f"/jobs/{jid}", headers=STUDENT).json()
        assert "outcome" not in body and "outcome" not in (body["result"] or {})
    store.close()


def test_score_does_not_autofill_rationale(tmp_path):
    app, store = make(tmp_path)
    with TestClient(app) as c:
        jid = submit_and_analyze(c)
        r = c.post(f"/reports/{jid}/decisions", headers=TEACHER,
                   json={"outcome": "policy_violation", "rationale": ""})
        assert r.status_code == 422
        assert c.get(f"/reports/{jid}/decisions", headers=TEACHER).json() == []
    store.close()


def test_two_decisions_kept_as_history(tmp_path):
    app, store = make(tmp_path)
    with TestClient(app) as c:
        jid = submit_and_analyze(c)
        assert c.post(f"/reports/{jid}/decisions", headers=TEACHER,
                      json={"outcome": "needs_clarification", "rationale": "Поясните блок."}).status_code == 201
        assert c.post(f"/reports/{jid}/decisions", headers=TEACHER,
                      json={"outcome": "policy_violation", "rationale": "Декларация неполна."}).status_code == 201
        hist = c.get(f"/reports/{jid}/decisions", headers=TEACHER).json()
        assert [d["outcome"] for d in hist] == ["needs_clarification", "policy_violation"]
        assert len({d["decision_id"] for d in hist}) == 2
    store.close()


def test_history_survives_restart(tmp_path):
    app, store = make(tmp_path)
    with TestClient(app) as c:
        jid = submit_and_analyze(c)
        c.post(f"/reports/{jid}/decisions", headers=TEACHER,
               json={"outcome": "needs_clarification", "rationale": "Поясните."})
        c.post(f"/reports/{jid}/decisions", headers=TEACHER,
               json={"outcome": "policy_violation", "rationale": "Нарушение."})
    store.close()

    app2, store2 = make(tmp_path)
    with TestClient(app2) as c:
        hist = c.get(f"/reports/{jid}/decisions", headers=TEACHER).json()
        assert len(hist) == 2
    store2.close()


def test_access_control_on_decisions(tmp_path):
    app, store = make(tmp_path)
    with TestClient(app) as c:
        jid = submit_and_analyze(c)
        assert c.post(f"/reports/{jid}/decisions", headers=STUDENT,
                      json={"outcome": "no_issue"}).status_code == 403
        assert c.get(f"/reports/{jid}/decisions", headers=OTHER).status_code == 404
        assert c.post(f"/reports/{jid}/decisions", headers=OTHER,
                      json={"outcome": "no_issue"}).status_code == 404
        assert c.get("/reports/missing/decisions", headers=TEACHER).status_code == 404
    store.close()


def test_student_gets_permitted_feedback_only(tmp_path):
    app, store = make(tmp_path)
    with TestClient(app) as c:
        jid = submit_and_analyze(c)
        c.post(f"/reports/{jid}/decisions", headers=TEACHER,
               json={"outcome": "needs_clarification", "rationale": "Поясните блок."})
        c.post(f"/reports/{jid}/decisions", headers=TEACHER,
               json={"outcome": "policy_violation", "rationale": "Внутренние детали."})
        fb = c.get("/submissions/s1/feedback", headers=STUDENT).json()
        ds = fb[0]["decisions"]
        assert ds[0]["feedback"] == "Поясните блок."
        assert ds[1]["feedback"] is None
        assert all("teacher_id" not in d and "rationale" not in d for d in ds)
        assert c.get("/submissions/s1/feedback",
                     headers={"X-User-Id": "bob", "X-Role": "student"}).status_code == 404
    store.close()