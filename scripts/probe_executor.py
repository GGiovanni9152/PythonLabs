import asyncio
import time

from school.jobs.executor import JobExecutor
from school.jobs.models import AnalysisJob, JobStatus
from school.jobs.repository import InMemoryJobRepository

N, DELAY, LIMIT = 200, 0.1, 4


async def plain_sem():
    sem = asyncio.Semaphore(LIMIT)
    active = mx = 0
    durs = []

    async def work(i):
        nonlocal active, mx
        async with sem:
            active += 1
            mx = max(mx, active)
            t = time.perf_counter()
            await asyncio.sleep(DELAY)
            durs.append(time.perf_counter() - t)
            active -= 1

    t0 = time.perf_counter()
    await asyncio.gather(*[work(i) for i in range(N)])
    print(f"plain_sem: wall={time.perf_counter()-t0:.4f}s sum={sum(durs):.4f}s max={mx}")


async def via_executor():
    repo = InMemoryJobRepository()
    active = mx = 0
    durs = []

    async def work(j):
        nonlocal active, mx
        active += 1
        mx = max(mx, active)
        t = time.perf_counter()
        await asyncio.sleep(DELAY)
        durs.append(time.perf_counter() - t)
        active -= 1
        return {}

    ex = JobExecutor(repo, work, concurrency_limit=LIMIT, queue_limit=N + 10)
    t0 = time.perf_counter()
    ids = [(await ex.submit(AnalysisJob.create(f"s{i}", "h", "a", "c"))).job_id for i in range(N)]
    await ex.join()
    wall = time.perf_counter() - t0
    st = [(await repo.get(j)).status for j in ids]
    print(f"executor:  wall={wall:.4f}s sum={sum(durs):.4f}s max={mx} "
          f"ok={sum(s == JobStatus.COMPLETED for s in st)}")


async def main():
    await plain_sem()
    await via_executor()


if __name__ == "__main__":
    asyncio.run(main())