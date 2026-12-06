import asyncio
from dataclasses import replace

import pytest

from school.jobs.executor import JobExecutor
from school.jobs.launch import LaunchService
from school.jobs.models import AnalysisJob, JobStatus
from school.jobs.storage import SqliteStore, SubmissionConflictError, IdempotencyConflictError


class Sub:
    def __init__(self, sid, code="x"):
        self.submission_id = sid
        self.code = code


async def ok_work(j): return {"score": 1.0}


def test_persistence_and_restart(tmp_path):
    async def main():
        p = str(tmp_path / "db.sqlite")
        s = SqliteStore(p)
        ex = JobExecutor(s, ok_work)
        j = await ex.submit(AnalysisJob.create("s", "h", "a", "c"))
        await ex.join()
        s.close()

        s2 = SqliteStore(p) 
        got = await s2.get(j.job_id)
        assert got.status == JobStatus.SUCCEEDED
        assert await s2.get_report(j.job_id) == {"score": 1.0}
        s2.close()
    asyncio.run(main())


def test_no_succeeded_without_report(tmp_path):
    async def main():
        s = SqliteStore(str(tmp_path / "db.sqlite"))
        j = AnalysisJob.create("s", "h", "a", "c")
        await s.save(j)
        await s.complete_job(j.job_id, {"r": 1})
        with pytest.raises(Exception):
            await s.complete_job(j.job_id, {"r": 2})
        got = await s.get(j.job_id)
        assert got.status == JobStatus.SUCCEEDED
        assert await s.get_report(j.job_id) == {"r": 1}
        s.close()
    asyncio.run(main())


def test_recovery_interrupted(tmp_path):
    async def main():
        p = str(tmp_path / "db.sqlite")
        s = SqliteStore(p)
        j = AnalysisJob.create("s", "h", "a", "c")
        await s.save(replace(j, status=JobStatus.RUNNING))
        s.close()
        s2 = SqliteStore(p) 
        got = await s2.get(j.job_id)
        assert got.status == JobStatus.FAILED
        assert got.error_code == "interrupted"
        s2.close()
    asyncio.run(main())


def test_submission_immutable(tmp_path):
    async def main():
        s = SqliteStore(str(tmp_path / "db.sqlite"))
        await s.save_submission(Sub("s", "orig"), "h1")
        await s.save_submission(Sub("s", "orig"), "h1")
        with pytest.raises(SubmissionConflictError):
            await s.save_submission(Sub("s", "changed"), "h2")
        assert (await s.get_submission("s"))["code"] == "orig"
        s.close()
    asyncio.run(main())


def test_idempotency_same_key_same_payload(tmp_path):
    async def main():
        s = SqliteStore(str(tmp_path / "db.sqlite"))
        ex = JobExecutor(s, ok_work)
        svc = LaunchService(s, ex)
        j1 = await svc.launch(Sub("s"), "h", "a", "c", "key-1")
        j2 = await svc.launch(Sub("s"), "h", "a", "c", "key-1")
        assert j1.job_id == j2.job_id
        await ex.join(); s.close()
    asyncio.run(main())


def test_idempotency_same_key_different_payload(tmp_path):
    async def main():
        s = SqliteStore(str(tmp_path / "db.sqlite"))
        ex = JobExecutor(s, ok_work)
        svc = LaunchService(s, ex)
        await svc.launch(Sub("s"), "h", "a", "c", "key-1")
        with pytest.raises(IdempotencyConflictError):
            await svc.launch(Sub("s"), "h2", "a", "c", "key-1")
        await ex.join(); s.close()
    asyncio.run(main())


def test_retry_after_failed_new_key_new_attempt(tmp_path):
    async def main():
        s = SqliteStore(str(tmp_path / "db.sqlite"))
        ex = JobExecutor(s, ok_work)
        svc = LaunchService(s, ex)
        j1 = await svc.launch(Sub("s"), "h", "a", "c", "key-1")
        await s.save(replace(j1, status=JobStatus.FAILED)) 
        j2 = await svc.launch(Sub("s"), "h", "a", "c", "key-2")
        assert j2.attempt_no == 2
        assert j2.job_id != j1.job_id
        hist = await s.list_by_submission("s")
        assert len(hist) == 2 
        await ex.join(); s.close()
    asyncio.run(main())

def test_rollback_no_succeeded_without_report(tmp_path):
    async def main():
        s = SqliteStore(str(tmp_path / "db.sqlite"))
        j = AnalysisJob.create("s", "h", "a", "c")
        await s.save(j) 
        s._conn.execute("INSERT INTO reports VALUES(?,?,?)", (j.job_id, "{}", "t"))
        s._conn.commit()
        with pytest.raises(Exception):
            await s.complete_job(j.job_id, {"x": 1})
        assert (await s.get(j.job_id)).status == JobStatus.PENDING
        s.close()
    asyncio.run(main())