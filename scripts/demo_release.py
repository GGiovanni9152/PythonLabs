import json

from fastapi.testclient import TestClient

from school.api.app import create_app
from school.jobs.executor import JobExecutor
from school.jobs.storage import SqliteStore
from pathlib import Path

DB = Path("data/lab4_release.sqlite")
STUDENT = {"X-User-Id": "alice", "X-Role": "student"}
TEACHER = {"X-User-Id": "t1", "X-Role": "teacher"}
OTHER = {"X-User-Id": "t2", "X-Role": "teacher"}


async def analyze(job):
    return {"score": 0.42, "evidence": [1, 2], "rubric_feedback": "Проверьте оформление."}


def wait(c, jid, headers):
    for _ in range(50):
        body = c.get(f"/jobs/{jid}", headers=headers).json()
        if body["status"] in {"succeeded", "failed", "cancelled", "timeout"}:
            return body
    raise AssertionError("job did not finish")


def main():
    DB.parent.mkdir(parents=True, exist_ok=True)
    if DB.exists():
        DB.unlink()

    store = SqliteStore(str(DB))
    app = create_app(store, JobExecutor(store, analyze), teacher_assignments={"t1": {"a1"}})

    with TestClient(app) as c:
        r = c.post("/submissions", headers=STUDENT, json={
            "submission_id": "s1", "student_id": "alice", "assignment_id": "a1",
            "text": "Решение задачи", "code": "print(1)",
            "ai_declaration": {"used": True, "tool": "assistant", "scope": "подсказка по синтаксису"},
        })
        print("1. студент отправил работу + AI-декларацию:", r.status_code)

        r = c.post("/submissions/s1/analysis", headers=STUDENT, json={
            "analyzer_id": "baseline", "config_hash": "cfg1",
            "idempotency_key": "k1", "analyzer_version": "1.0.0"})
        jid = r.json()["job_id"]
        print("2. анализ поставлен:", r.status_code, "→", wait(c, jid, STUDENT)["status"])

        reports = c.get("/submissions/s1/reports", headers=TEACHER).json()
        print("3. преподаватель видит основания:", json.dumps(reports, ensure_ascii=False))
        print("   решений пока нет:", c.get(f"/reports/{jid}/decisions", headers=TEACHER).json())

        bad = c.post(f"/reports/{jid}/decisions", headers=TEACHER,
                     json={"outcome": "policy_violation", "rationale": "   "})
        print("4. policy_violation без rationale отклонён:", bad.status_code)

        d1 = c.post(f"/reports/{jid}/decisions", headers=TEACHER,
                    json={"outcome": "needs_clarification",
                          "rationale": "Поясните, какая часть кода сгенерирована."})
        d2 = c.post(f"/reports/{jid}/decisions", headers=TEACHER,
                    json={"outcome": "policy_violation",
                          "rationale": "AI-декларация не покрывает сгенерированный блок."})
        
        print("5. два решения сохранены:", d1.status_code, d2.status_code)

        print("6. чужой преподаватель:", c.get(f"/reports/{jid}/decisions", headers=OTHER).status_code)
        print("   студент не решает:", c.post(f"/reports/{jid}/decisions", headers=STUDENT,
                                              json={"outcome": "no_issue"}).status_code)

        fb = c.get("/submissions/s1/feedback", headers=STUDENT).json()
        print("7. студенту разрешено видеть:", json.dumps(fb, ensure_ascii=False))

    store.close()

    store2 = SqliteStore(str(DB))
    app2 = create_app(store2, JobExecutor(store2, analyze), teacher_assignments={"t1": {"a1"}})
    with TestClient(app2) as c:
        hist = c.get(f"/reports/{jid}/decisions", headers=TEACHER).json()
        print("8. после перезапуска история решений:", [d["outcome"] for d in hist])
    store2.close()


if __name__ == "__main__":
    main()