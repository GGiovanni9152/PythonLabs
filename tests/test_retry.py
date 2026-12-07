import asyncio
import random

import pytest
from pydantic import BaseModel, ValidationError

from school.jobs.executor import JobExecutor
from school.jobs.failures import FailureKind, classify
from school.jobs.model_adapter import ModelInvalidResponseError, ModelTimeoutError, ModelUnavailableError
from school.jobs.models import AnalysisJob, JobStatus
from school.jobs.repository import InMemoryJobRepository
from school.jobs.retry import RetryPolicy, run_with_retry
from school.jobs.storage import ResultConflictError, SqliteStore


class RecordingSleep:
    def __init__(self): self.delays = []
    async def __call__(self, d): self.delays.append(d)


def job(i = 0):
    return AnalysisJob.create(f"sub-{i}", "h", "a", "c")


@pytest.mark.parametrize("exc,kind", [
    (SyntaxError("bad code"), FailureKind.PERMANENT),
    (ModelInvalidResponseError(), FailureKind.PERMANENT),
    (ValueError("bad data"), FailureKind.PERMANENT),
    (ConnectionError("down"), FailureKind.TRANSIENT),
    (ModelUnavailableError(), FailureKind.TRANSIENT),
    (ModelTimeoutError(), FailureKind.TRANSIENT),
    (asyncio.TimeoutError(), FailureKind.TRANSIENT),
    (RuntimeError("unknown"), FailureKind.PERMANENT),
])
def test_classification(exc, kind):
    assert classify(exc) is kind


def test_schema_error_is_permanent():
    class M(BaseModel):
        x: int
    with pytest.raises(ValidationError) as ei:
        M(x="not-int")
    assert classify(ei.value) is FailureKind.PERMANENT


def test_permanent_not_retried():
    async def main():
        calls = []
        async def fn(a):
            calls.append(a)
            raise SyntaxError("bad")
        rec, sl = [], RecordingSleep()
        with pytest.raises(SyntaxError):
            await run_with_retry(fn, RetryPolicy(max_attempts=5), record=rec, sleep=sl)
        assert calls == [1] and sl.delays == []
    asyncio.run(main())


def test_transient_retried_up_to_max():
    async def main():
        calls = []
        async def fn(a):
            calls.append(a)
            raise ConnectionError("down")
        rec, sl = [], RecordingSleep()
        with pytest.raises(ConnectionError):
            await run_with_retry(fn, RetryPolicy(max_attempts=3, jitter="none"),
                                 record=rec, sleep=sl)
        assert calls == [1, 2, 3]
        assert sl.delays == [0.1, 0.2]
        assert len(rec) == 3
    asyncio.run(main())


def test_success_after_retries():
    async def main():
        calls = []
        async def fn(a):
            calls.append(a)
            if a < 3:
                raise ConnectionError("down")
            return {"ok": True}
        rec, sl = [], RecordingSleep()
        out = await run_with_retry(fn, RetryPolicy(max_attempts=4, jitter="none"),
                                   record=rec, sleep=sl)
        assert out == {"ok": True} and calls == [1, 2, 3] and len(rec) == 2
    asyncio.run(main())


def test_jitter_reproducible_and_bounded():
    p = RetryPolicy(max_attempts=5, base_delay=1.0, multiplier=2.0, max_delay=8.0, jitter="full")
    d1 = [p.delay(a, random.Random(42)) for a in range(1, 5)]
    d2 = [p.delay(a, random.Random(42)) for a in range(1, 5)]
    assert d1 == d2 
    caps = [1.0, 2.0, 4.0, 8.0]
    assert all(0.0 <= d <= c for d, c in zip(d1, caps))


def test_cancelled_not_retried():
    async def main():
        calls = []
        async def fn(a):
            calls.append(a)
            raise asyncio.CancelledError()
        rec, sl = [], RecordingSleep()
        with pytest.raises(asyncio.CancelledError):
            await run_with_retry(fn, RetryPolicy(max_attempts=5), record=rec, sleep=sl)
        assert calls == [1] and sl.delays == []
    asyncio.run(main())


def test_job_retry_count_and_final_status():
    async def main():
        repo = InMemoryJobRepository()
        calls = []
        async def work(j):
            calls.append(1)
            raise ConnectionError("down")
        sl = RecordingSleep()
        ex = JobExecutor(repo, work, retry_policy=RetryPolicy(max_attempts=3, jitter="none"), sleep=sl)
        j = await ex.submit(job())
        await ex.join()
        got = await repo.get(j.job_id)
        assert got.status == JobStatus.FAILED
        assert len(calls) == 3 and got.retry_count == 3
        assert sl.delays == [0.1, 0.2]
    asyncio.run(main())


def test_complete_job_idempotent_same_result(tmp_path):
    async def main():
        s = SqliteStore(str(tmp_path / "db.sqlite"))
        j = AnalysisJob.create("s", "h", "a", "c")
        await s.save(j)
        await s.complete_job(j.job_id, {"score": 1.0})
        await s.complete_job(j.job_id, {"score": 1.0})
        assert (await s.get(j.job_id)).status == JobStatus.SUCCEEDED
        assert await s.get_report(j.job_id) == {"score": 1.0}
        with pytest.raises(ResultConflictError):
            await s.complete_job(j.job_id, {"score": 2.0}) 
        s.close()
    asyncio.run(main())


def test_timeout_may_have_executed_result_written_once(tmp_path):
    async def main():
        s = SqliteStore(str(tmp_path / "db.sqlite"))
        j = AnalysisJob.create("s", "h", "a", "c")
        await s.save(j)
        result = {"score": 1.0}
        calls = []

        async def work(job_):
            calls.append(1)
            if len(calls) == 1:
                await s.complete_job(job_.job_id, result) 
                raise asyncio.TimeoutError() 
            return result

        ex = JobExecutor(s, work, retry_policy=RetryPolicy(max_attempts=2, jitter="none"),
                         sleep=RecordingSleep())
        await ex.submit(j)
        await ex.join()
        got = await s.get(j.job_id)
        assert got.status == JobStatus.SUCCEEDED
        assert await s.get_report(j.job_id) == result
        assert len(calls) == 2 
        s.close()
    asyncio.run(main())