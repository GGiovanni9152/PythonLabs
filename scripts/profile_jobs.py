import asyncio
import statistics
import time
from concurrent.futures import ThreadPoolExecutor

from school.jobs.executor import JobExecutor
from school.jobs.models import AnalysisJob, JobStatus
from school.jobs.repository import InMemoryJobRepository

N = 200
RUNS = 3
IO_DELAY = 0.01
CPU_N = 300_000


def cpu(n):
    return sum(i * i for i in range(n))


async def io_work(j):
    await asyncio.to_thread(time.sleep, IO_DELAY)
    return {}


def make_cpu_work(pool):
    async def work(j):
        await asyncio.get_running_loop().run_in_executor(pool, cpu, CPU_N)
        return {}
    return work


async def run_mode(work, limit, n=N):
    repo = InMemoryJobRepository()
    active = 0
    max_active = 0

    async def tracked(j):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        try:
            return await work(j)
        finally:
            active -= 1

    ex = JobExecutor(repo, tracked, concurrency_limit=limit, queue_limit=n + 10)
    ids = []
    t0 = time.perf_counter()
    for i in range(n):
        ids.append((await ex.submit(AnalysisJob.create(f"s{i}", "h", "a", "c"))).job_id)
    await ex.join()
    wall = time.perf_counter() - t0

    statuses = [(await repo.get(j)).status for j in ids]
    ok = sum(s == JobStatus.COMPLETED for s in statuses)
    return {"wall": wall, "tput": n / wall, "ok": ok,
            "errors": n - ok, "max_active": max_active}


def _med(runs, key):
    return statistics.median(r[key] for r in runs)


def _mean(runs, key):
    return statistics.mean(r[key] for r in runs)


def _report(label, runs, limit):
    assert all(r["ok"] == N for r in runs), "не все задания завершены"
    assert max(r["max_active"] for r in runs) <= limit, "превышен лимит конкуренции"
    print(f"{label}: wall_med={_med(runs,'wall'):.3f}s wall_mean={_mean(runs,'wall'):.3f}s "
          f"tput={_med(runs,'tput'):.1f}/s errors={sum(r['errors'] for r in runs)} "
          f"max_active={max(r['max_active'] for r in runs)}")


def main():
    for name, limit in [("sequential", 1), ("concurrent", 4)]:
        io_runs = [asyncio.run(run_mode(io_work, limit)) for _ in range(RUNS)]
        _report(f"I/O {name}", io_runs, limit)

        with ThreadPoolExecutor(4) as pool:
            work = make_cpu_work(pool)
            cpu_runs = [asyncio.run(run_mode(work, limit)) for _ in range(RUNS)]
        _report(f"CPU {name}", cpu_runs, limit)


if __name__ == "__main__":
    main()
