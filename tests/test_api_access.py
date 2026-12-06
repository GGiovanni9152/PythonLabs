from fastapi.testclient import TestClient

from school.api.app import create_app
from school.jobs.executor import JobExecutor
from school.jobs.storage import SqliteStore

ALICE = {"X-User-Id": "alice", "X-Role": "student"}
BOB = {"X-User-Id": "bob", "X-Role": "student"}
T1 = {"X-User-Id": "t1", "X-Role": "teacher"}
T2 = {"X-User-Id": "t2", "X-Role": "teacher"}


async def ok_work(j): 
    return {"score": 1.0}


def make(tmp_path):
    store = SqliteStore(str(tmp_path / "db.sqlite"))
    ex = JobExecutor(store, ok_work)
    app = create_app(store, ex, teacher_assignments={"t1": {"a1"}, "t2": {"a2"}})
    return app, store


def test_access_matrix(tmp_path):
    app, store = make(tmp_path)
    with TestClient(app) as c:
        c.post("/submissions", json={"submission_id": "s1", "student_id": "alice",
                                     "assignment_id": "a1", "code": "x"}, headers=ALICE)
        jid = c.post("/submissions/s1/analysis",
                     json={"analyzer_id": "a", "config_hash": "c", "idempotency_key": "k"},
                     headers=ALICE).json()["job_id"]

        assert c.get("/submissions/s1/reports", headers=ALICE).status_code == 200 
        assert c.get(f"/jobs/{jid}", headers=ALICE).status_code == 200
        assert c.get("/submissions/s1/reports", headers=BOB).status_code == 404
        assert c.get("/submissions/s1/reports", headers=T1).status_code == 200
        assert c.get("/submissions/s1/reports", headers=T2).status_code == 404
        assert c.get(f"/jobs/{jid}", headers=T2).status_code == 404
    store.close()