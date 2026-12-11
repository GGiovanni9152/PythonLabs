import importlib

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def app(monkeypatch, tmp_path):
    monkeypatch.setenv("DB", str(tmp_path / "api.sqlite"))
    monkeypatch.setenv("MODE", "stub")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "")
    monkeypatch.delenv("PROVIDER_URL", raising=False)
    monkeypatch.delenv("PROVIDER_API_KEY", raising=False)
    import school.api.asgi as asgi
    return importlib.reload(asgi).app


def test_stub_release_works_without_provider(app):
    with TestClient(app) as c:
        h = {"X-User-Id": "alice", "X-Role": "student"}
        assert c.post("/submissions", headers=h, json={
            "submission_id": "s1", "student_id": "alice", "assignment_id": "a1",
            "code": "print(1)", "ai_declaration": {"used": False}}).status_code == 201
        r = c.post("/submissions/s1/analysis", headers=h, json={
            "analyzer_id": "model_stub", "config_hash": "c", "idempotency_key": "k"})
        assert r.status_code == 202
        jid = r.json()["job_id"]
        for _ in range(50):
            body = c.get(f"/jobs/{jid}", headers=h).json()
            if body["status"] in {"succeeded", "failed"}:
                break
        assert body["status"] == "succeeded"


def test_provider_requires_explicit_config(monkeypatch):
    monkeypatch.delenv("PROVIDER_URL", raising=False)
    monkeypatch.delenv("PROVIDER_API_KEY", raising=False)
    from school.ai.provider import build_provider_from_env
    with pytest.raises(RuntimeError):
        build_provider_from_env()