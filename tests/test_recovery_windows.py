import asyncio
import json
from dataclasses import replace

from school.jobs.executor import JobExecutor
from school.jobs.models import AnalysisJob, JobStatus
from school.jobs.observability import JsonLineLogger, JobObserver
from school.jobs.storage import SqliteStore


class Crash(BaseException):
    pass


def test_crash_before_save_finalized_interrupted(tmp_path):
    async def main():
        db = str(tmp_path / "db.sqlite")
        s = SqliteStore(db)
        j = AnalysisJob.create("s", "h", "a", "c")

        async def work(job):
            raise Crash()

        ex = JobExecutor(s, work)
        await ex.submit(j)
        await ex.join()
        assert (await s.get(j.job_id)).status == JobStatus.RUNNING
        s.close()

        s2 = SqliteStore(db)
        got = await s2.get(j.job_id)
        assert got.status == JobStatus.FAILED and got.error_code == "interrupted"
        assert await s2.get_report(j.job_id) is None
        assert {"job_id": j.job_id, "action": "finalized_interrupted"} in s2.recovery_actions
        s2.close()
    asyncio.run(main())


def test_crash_after_save_keeps_canonical_report(tmp_path):
    async def main():
        db = str(tmp_path / "db.sqlite")
        s = SqliteStore(db)
        j = AnalysisJob.create("s", "h", "a", "c")

        async def work(job):
            await s.complete_job(job.job_id, {"score": 1.0})
            raise Crash()

        ex = JobExecutor(s, work)
        await ex.submit(j)
        await ex.join()
        s.close()

        s2 = SqliteStore(db)
        got = await s2.get(j.job_id)
        assert got.status == JobStatus.SUCCEEDED 
        assert await s2.get_report(j.job_id) == {"score": 1.0}
        assert s2.recovery_actions == []
        s2.close()
    asyncio.run(main())


def test_report_without_status_reconciled(tmp_path):
    async def main():
        db = str(tmp_path / "db.sqlite")
        s = SqliteStore(db)
        j = AnalysisJob.create("s", "h", "a", "c")
        await s.save(replace(j, status=JobStatus.RUNNING))
        s._conn.execute("INSERT INTO reports(job_id,payload,created_at) VALUES(?,?,?)",
                        (j.job_id, json.dumps({"score": 0.5}), "t"))
        s._conn.commit()
        s.close()

        s2 = SqliteStore(db)
        assert (await s2.get(j.job_id)).status == JobStatus.SUCCEEDED
        assert await s2.get_report(j.job_id) == {"score": 0.5}
        s2.close()
    asyncio.run(main())


def test_one_canonical_report_attempts_kept(tmp_path):
    async def main():
        s = SqliteStore(str(tmp_path / "db.sqlite"))
        j = AnalysisJob.create("s", "h", "a", "c")
        await s.save(j)
        await s.record_attempt(j.job_id, 1, status="failed", error_code="unavailable")
        await s.record_attempt(j.job_id, 1, status="failed", error_code="CHANGED")
        await s.complete_job(j.job_id, {"score": 1.0})
        await s.complete_job(j.job_id, {"score": 1.0})
        attempts = await s.list_attempts(j.job_id)
        assert len(attempts) == 1 and attempts[0]["error_code"] == "unavailable"
        assert await s.get_report(j.job_id) == {"score": 1.0}
        s.close()
    asyncio.run(main())


def test_structured_logs_fields_and_no_secrets(tmp_path):
    async def main():
        events: list[dict] = []
        obs = JobObserver(JsonLineLogger(events))
        s = SqliteStore(str(tmp_path / "db.sqlite"))
        j = replace(AnalysisJob.create("s", "h", "a", "c"),
                    correlation_id="corr-1", analyzer_version="1.0.0")

        async def work(job):
            return {"score": 1.0, "code": "SECRET SOURCE", "api_key": "TOKEN"}

        ex = JobExecutor(s, work, observer=obs)
        await ex.submit(j)
        await ex.join()

        assert events and all("code" not in e and "api_key" not in e for e in events)
        fin = [e for e in events if e["event"] == "job_finished"][0]
        for key in ("correlation_id", "job_id", "attempt_no", "status",
                    "duration_ms", "analyzer_version"):
            assert key in fin
        assert fin["correlation_id"] == "corr-1"
        summary = await s.summary()
        assert summary["jobs_by_status"]["succeeded"] == 1
        assert "retries_total" in summary and "duration_ms_median" in summary
        s.close()
    asyncio.run(main())