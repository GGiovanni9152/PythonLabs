from fastapi.testclient import TestClient

from school.api.app import create_app
from school.jobs.executor import JobExecutor
from school.jobs.storage import SqliteStore

A = {"X-User-Id": "alice"}
B = {"X-User-Id": "bob"}


async def ok_work(j):
    return {"score": 1.0, "api_key": "SUPER-SECRET"}


def make(tmp_path):
    store = SqliteStore(str(tmp_path / "db.sqlite"))
    ex = JobExecutor(store, ok_work)
    return create_app(store, ex), store, ex


def sub(sid="s1", code="print(1)"):
    return {"submission_id": sid, "student_id": "st", "assignment_id": "a", "code": code}


def analysis(key="k1", analyzer="a1"):
    return {"analyzer_id": analyzer, "config_hash": "c", "idempotency_key": key,
            "model_version": "v1", "mlflow_run_id": "run-1"}


def test_enqueue_202_and_secret_redacted(tmp_path):
    app, store, ex = make(tmp_path)
    with TestClient(app) as c:
        assert c.post("/submissions", json=sub(), headers=A).status_code == 201
        r = c.post("/submissions/s1/analysis", json=analysis(), headers=A)
        assert r.status_code == 202
        jid = r.json()["job_id"]

        body = None
        for _ in range(50):
            body = c.get(f"/jobs/{jid}", headers=A).json()
            if body["status"] in {"succeeded", "failed", "cancelled", "timeout"}:
                break

        assert body["status"] == "succeeded"
        assert body["model_version"] == "v1"
        assert body["mlflow_run_id"] == "run-1"
        assert body["result"]["api_key"] == "[REDACTED]"
    store.close()


def test_foreign_object_404(tmp_path):
    app, store, ex = make(tmp_path)
    with TestClient(app) as c:
        c.post("/submissions", json=sub(), headers=A)
        jid = c.post("/submissions/s1/analysis", json=analysis(), headers=A).json()["job_id"]
        assert c.get(f"/jobs/{jid}", headers=B).status_code == 404
        assert c.get("/submissions/s1/reports", headers=B).status_code == 404
        assert c.post(f"/jobs/{jid}/cancel", headers=B).status_code == 404
        assert c.get("/jobs/missing", headers=A).status_code == 404
    store.close()


def test_idempotency_conflict_409(tmp_path):
    app, store, ex = make(tmp_path)
    with TestClient(app) as c:
        c.post("/submissions", json=sub(), headers=A)
        c.post("/submissions/s1/analysis", json=analysis(), headers=A)
        r = c.post("/submissions/s1/analysis", json=analysis(key="k1", analyzer="a2"), headers=A)
        assert r.status_code == 409
    store.close()


def test_submission_conflict_409(tmp_path):
    app, store, ex = make(tmp_path)
    with TestClient(app) as c:
        c.post("/submissions", json=sub(), headers=A)
        r = c.post("/submissions", json=sub(code="print(2)"), headers=A)
        assert r.status_code == 409
    store.close()


def test_reports_and_cancel(tmp_path):
    app, store, ex = make(tmp_path)
    with TestClient(app) as c:
        c.post("/submissions", json=sub(), headers=A)
        jid = c.post("/submissions/s1/analysis", json=analysis(), headers=A).json()["job_id"]
        assert c.post(f"/jobs/{jid}/cancel", headers=A).status_code == 200
        assert c.get("/submissions/s1/reports", headers=A).status_code == 200
    store.close()