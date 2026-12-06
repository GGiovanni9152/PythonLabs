import asyncio

import pytest

from school.jobs.errors import QueueFullError
from school.jobs.executor import JobExecutor
from school.jobs.models import AnalysisJob, JobStatus
from school.jobs.repository import InMemoryJobRepository


class BarrierAdapter:
    def __init__(self, fail: bool = False, release_now: bool = False):
        self.active = 0
        self.max_active = 0
        self.started = asyncio.Event()
        self.three = asyncio.Event()
        self.release = asyncio.Event()
        self.fail = fail
        if release_now:
            self.release.set()

    async def analyze(self, job):
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.started.set()
        if self.active >= 3:
            self.three.set()
        try:
            await self.release.wait()
        finally:
            self.active -= 1
        if self.fail:
            raise RuntimeError("adapter error")
        return {"ok": True}


def job(i):
    return AnalysisJob.create(f"sub-{i}", "h", "a", "c")


def test_20_jobs_limit_3():
    async def main():
        repo = InMemoryJobRepository()
        ad = BarrierAdapter()
        ex = JobExecutor(repo, ad.analyze, concurrency_limit=3, queue_limit=100)
        ids = [(await ex.submit(job(i))).job_id for i in range(20)]

        await asyncio.wait_for(ad.three.wait(), 1)
        assert ad.active == 3 and ad.max_active == 3

        ad.release.set()
        await ex.join()

        statuses = [(await repo.get(j)).status for j in ids] 
        assert all(s == JobStatus.COMPLETED for s in statuses)
        assert ad.max_active == 3
    asyncio.run(main())


def test_queue_overflow():
    async def main():
        repo = InMemoryJobRepository()
        ad = BarrierAdapter()
        ex = JobExecutor(repo, ad.analyze, concurrency_limit=1, queue_limit=2)
        await ex.submit(job(1))
        await asyncio.wait_for(ad.started.wait(), 1)
        await ex.submit(job(2))
        await ex.submit(job(3))
        with pytest.raises(QueueFullError):
            await ex.submit(job(4))
        ad.release.set()
        await ex.shutdown()
    asyncio.run(main())


def test_cancel_pending_and_running():
    async def main():
        repo = InMemoryJobRepository()
        ad = BarrierAdapter()
        ex = JobExecutor(repo, ad.analyze, concurrency_limit=1)
        a = await ex.submit(job(1))
        await asyncio.wait_for(ad.started.wait(), 1)
        b = await ex.submit(job(2))
        await ex.cancel(b.job_id)
        assert (await repo.get(b.job_id)).status == JobStatus.CANCELLED
        await ex.cancel(a.job_id)
        assert (await repo.get(a.job_id)).status == JobStatus.CANCELLED
    asyncio.run(main())


def test_timeout():
    async def main():
        repo = InMemoryJobRepository()
        ad = BarrierAdapter() 
        ex = JobExecutor(repo, ad.analyze, default_timeout=0.05)
        j = await ex.submit(job(1))
        await ex.join()
        assert (await repo.get(j.job_id)).status == JobStatus.TIMEOUT
    asyncio.run(main())


def test_adapter_error():
    async def main():
        repo = InMemoryJobRepository()
        ad = BarrierAdapter(fail=True, release_now=True)
        ex = JobExecutor(repo, ad.analyze)
        j = await ex.submit(job(1))
        await ex.join()
        got = await repo.get(j.job_id)
        assert got.status == JobStatus.FAILED
        assert got.error_code == "internal_error"
    asyncio.run(main())