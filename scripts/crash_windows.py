import asyncio
import json
from dataclasses import replace
from pathlib import Path

from school.jobs.executor import JobExecutor
from school.jobs.models import AnalysisJob, JobStatus
from school.jobs.observability import JsonLineLogger, JobObserver, new_correlation_id
from school.jobs.storage import SqliteStore
from school.jobs.retry import RetryPolicy

DB = Path("data/lab4_crash.sqlite")


class SimulatedCrash(BaseException):
    """Имитирует падение процесса"""


def make_job(sid):
    return replace(AnalysisJob.create(sid, "h", "baseline", "cfg"),
                   correlation_id=new_correlation_id(), analyzer_version="1.0.0")


async def main():
    DB.parent.mkdir(parents=True, exist_ok=True)
    if DB.exists():
        DB.unlink()
    events: list[dict] = []
    obs = JobObserver(JsonLineLogger(events))

    #вычисление без сохранения
    s = SqliteStore(str(DB))
    j1 = make_job("crash-before-save")
    await s.save_submission(type("S", (), {"submission_id": j1.submission_id})(), "h")

    async def work_before_save(job):
        _ = {"score": 1.0} 
        raise SimulatedCrash() 

    ex = JobExecutor(s, work_before_save, observer=obs)
    await ex.submit(j1)
    await ex.join()
    print("окно 1, до перезапуска:", (await s.get(j1.job_id)).status.value)
    s.close()

    s = SqliteStore(str(DB))
    print("recovery:", s.recovery_actions)
    got = await s.get(j1.job_id)
    print("окно 1, после:", got.status.value, got.error_code)
    print("отчёт:", await s.get_report(j1.job_id))
    s.close()

    #сохранено, но без подтверждения
    s = SqliteStore(str(DB))
    j2 = make_job("crash-after-save")

    async def work_after_save(job):
        await s.complete_job(job.job_id, {"score": 1.0})
        raise SimulatedCrash()

    ex = JobExecutor(s, work_after_save, observer=obs)
    await ex.submit(j2)
    await ex.join()
    print("окно 2, до перезапуска:", (await s.get(j2.job_id)).status.value)
    s.close()

    s = SqliteStore(str(DB))
    print("recovery:", s.recovery_actions)
    got = await s.get(j2.job_id)
    print("окно 2, после:", got.status.value, "отчёт:", await s.get_report(j2.job_id))

    # отчет есть, статус running
    j3 = make_job("report-without-status")
    await s.save(replace(j3, status=JobStatus.RUNNING))
    s._conn.execute("INSERT INTO reports(job_id,payload,created_at) VALUES(?,?,?)",
                    (j3.job_id, json.dumps({"score": 0.5}), "t"))
    s._conn.commit()

    j4 = make_job("retry-then-success")
    calls = []

    async def work_flaky(job):
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("model down")
        return {"score": 0.75}

    async def no_sleep(d):
        pass

    ex = JobExecutor(s, work_flaky,
                     retry_policy=RetryPolicy(max_attempts=3, jitter="none"),
                     sleep=no_sleep, observer=obs)
    await ex.submit(j4)
    await ex.join()
    got4 = await s.get(j4.job_id)
    print("повторы:", got4.status.value, "retry_count:", got4.retry_count)
    print("попытки j4:", await s.list_attempts(j4.job_id))

    s.close()

    s = SqliteStore(str(DB))
    print("recovery:", s.recovery_actions)
    print("окно 2b, после:", (await s.get(j3.job_id)).status.value)

    print("попытки j1:", await s.list_attempts(j1.job_id))
    print("сводка:", json.dumps(await s.summary(), ensure_ascii=False, indent=2))
    print("журнал (первые 3):", events[:3])
    s.close()


if __name__ == "__main__":
    asyncio.run(main())