import asyncio
from dataclasses import replace
from pathlib import Path

from school.jobs.executor import JobExecutor
from school.jobs.models import AnalysisJob, JobStatus
from school.jobs.storage import SqliteStore

DB = Path("data/lab3_demo.sqlite")


async def main():
    DB.parent.mkdir(parents=True, exist_ok=True)
    if DB.exists():
        DB.unlink()

    store = SqliteStore(str(DB))
    started, release = asyncio.Event(), asyncio.Event()

    async def slow_work(job):
        started.set()
        await release.wait()
        return {"score": 0.9}

    ex = JobExecutor(store, slow_work, concurrency_limit=2)
    a = AnalysisJob.create("sub-A", "hA", "baseline", "cfg1")
    await ex.submit(a)
    print("A после постановки:", (await store.get(a.job_id)).status.value)
    await started.wait()
    print("A в обработке:", (await store.get(a.job_id)).status.value)
    await ex.cancel(a.job_id)
    print("A после отмены:", (await store.get(a.job_id)).status.value)

    async def fast_work(job):
        return {"score": 1.0, "evidence": [1, 2]}

    ex2 = JobExecutor(store, fast_work, concurrency_limit=2)
    b = AnalysisJob.create("sub-B", "hB", "baseline", "cfg1")
    await ex2.submit(b)
    await ex2.join()
    print("B завершено:", (await store.get(b.job_id)).status.value)
    print("Отчёт B:", await store.get_report(b.job_id))

    busy_started, busy_release = asyncio.Event(), asyncio.Event()

    async def busy_work(job):
        busy_started.set()
        await busy_release.wait()
        return {}

    ex3 = JobExecutor(store, busy_work, concurrency_limit=1)
    d = AnalysisJob.create("sub-D", "hD", "baseline", "cfg1")
    e = AnalysisJob.create("sub-E", "hE", "baseline", "cfg1")
    await ex3.submit(d)
    await busy_started.wait()
    await ex3.submit(e)
    print("D в обработке:", (await store.get(d.job_id)).status.value)
    print("E в очереди:", (await store.get(e.job_id)).status.value)
    await ex3.cancel(e.job_id)
    print("E отменена до старта:", (await store.get(e.job_id)).status.value)
    await ex3.cancel(d.job_id)
    print("D после отмены:", (await store.get(d.job_id)).status.value)

    lost = AnalysisJob.create("sub-C", "hC", "baseline", "cfg1")
    await store.save(replace(lost, status=JobStatus.RUNNING))
    store.close()
    print("перезапуск процесса")

    store2 = SqliteStore(str(DB))
    print("B после перезапуска:", (await store2.get(b.job_id)).status.value)
    print("Отчёт B повторно:", await store2.get_report(b.job_id))
    print("A после перезапуска:", (await store2.get(a.job_id)).status.value)
    print("E после перезапуска:", (await store2.get(e.job_id)).status.value)
    c = (await store2.list_by_submission("sub-C"))[0]
    print("C (незавершённая):", c.status.value, c.error_code)
    store2.close()


if __name__ == "__main__":
    asyncio.run(main())