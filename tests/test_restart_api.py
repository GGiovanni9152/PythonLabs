from fastapi.testclient import TestClient

from school.api.app import create_app
from school.jobs.executor import JobExecutor
from school.jobs.storage import SqliteStore

A = {"X-User-Id": "alice", "X-Role": "student"}


async def ok_work(j):
    return {"score": 1.0}


def test_report_survives_restart(tmp_path):
    db = str(tmp_path / "db.sqlite")
    s1 = SqliteStore(db)
    app1 = create_app(s1, JobExecutor(s1, ok_work))
    with TestClient(app1) as c:
        c.post("/submissions", json={"submission_id": "s1", "student_id": "alice",
                                     "assignment_id": "a1", "code": "x"}, headers=A)
        jid = c.post("/submissions/s1/analysis",
                     json={"analyzer_id": "a", "config_hash": "c", "idempotency_key": "k"},
                     headers=A).json()["job_id"]
        c.get(f"/jobs/{jid}", headers=A)
    s1.close()

    s2 = SqliteStore(db)
    app2 = create_app(s2, JobExecutor(s2, ok_work))
    with TestClient(app2) as c:
        r = c.get(f"/jobs/{jid}", headers=A)
        assert r.status_code == 200
        assert r.json()["status"] == "succeeded"
        assert c.get("/submissions/s1/reports", headers=A).json()[0]["report"]["score"] == 1.0
    s2.close()