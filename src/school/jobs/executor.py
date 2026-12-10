from __future__ import annotations

import asyncio
import contextlib
import random
import time
from typing import Any, Awaitable, Callable
from dataclasses import replace

from school.jobs.errors import JobNotFoundError, QueueFullError
from school.jobs.failures import error_code
from school.jobs.model_adapter import ModelError
from school.jobs.models import AnalysisJob, JobStatus, TERMINAL
from school.jobs.repository import JobRepository
from school.jobs.retry import RetryAttempt, RetryPolicy, run_with_retry
from school.jobs.storage import ResultConflictError

class JobExecutor:
    def __init__(self, repository: JobRepository,
                 work: Callable[[AnalysisJob], Awaitable[dict[str, Any]]],
                 concurrency_limit: int = 4, queue_limit: int = 100,
                 default_timeout: float = 30.0,
                 retry_policy: RetryPolicy | None = None,
                 sleep: Callable[[float], Awaitable[None]] | None = None,
                 rng: random.Random | None = None,
                 observer=None) -> None:
        self._repo, self._work = repository, work
        self._sem = asyncio.Semaphore(concurrency_limit)
        self._queue_limit, self._default_timeout = queue_limit, default_timeout
        self._tasks: dict[str, asyncio.Task] = {}
        self._retry = retry_policy if retry_policy is not None else RetryPolicy(max_attempts=1)
        self._sleep = sleep if sleep is not None else asyncio.sleep
        self._rng = rng if rng is not None else random.Random(0)
        self._observer = observer

    async def submit(self, job: AnalysisJob, timeout: float | None = None) -> AnalysisJob:
        pending = await self._repo.list_by_status(JobStatus.PENDING)
        if len(pending) >= self._queue_limit:
            raise QueueFullError(f"queue full ({self._queue_limit}), submission preserved")
        await self._repo.save(job)
        effective = timeout if timeout is not None else self._default_timeout
        self._tasks[job.job_id] = asyncio.create_task(self._run(job, effective))
        await asyncio.sleep(0)
        return job

    async def cancel(self, job_id: str) -> AnalysisJob:
        job = await self._repo.get(job_id)
        if job is None:
            raise JobNotFoundError(job_id)
        if job.status in TERMINAL:
            return job
        task = self._tasks.get(job_id)
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        cur = await self._repo.get(job_id)
        if cur is not None and cur.status not in TERMINAL:
            await self._repo.save(cur.with_status(
                JobStatus.CANCELLED, error="cancelled", error_code="cancelled"))
        return await self._repo.get(job_id)
    
    async def join(self) -> None:
        await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)

    async def shutdown(self) -> None:
        tasks = list(self._tasks.values())
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        for status in (JobStatus.PENDING, JobStatus.RUNNING):
            for j in await self._repo.list_by_status(status):
                await self._repo.save(j.with_status(
                    JobStatus.CANCELLED, error="shutdown", error_code="shutdown"))

    async def _record_attempt(self, job, attempt_no, status, code, kind, duration_ms):
        rec = getattr(self._repo, "record_attempt", None)
        if rec:
            await rec(job.job_id, attempt_no, status=status, error_code=code,
                        kind=kind, duration_ms=duration_ms)

    async def _finalize(self, job, status, *, error, code, retries, duration_ms):
        cur = await self._repo.get(job.job_id)
        if cur is not None:
            await self._repo.save(cur.with_status(
                status, error=error, error_code=code, retry_count=retries))
        if self._observer:
            self._observer.finished(job, status.value, duration_ms, code, retries)

    async def _run(self, job: AnalysisJob, timeout: float) -> None:
        record: list[RetryAttempt] = []
        t0 = time.perf_counter()
        t_proc = t0
        try:
            cur = await self._repo.get(job.job_id)
            if cur is not None and cur.status == JobStatus.CANCELLED:
                return

            async with self._sem:
                running = job.with_status(JobStatus.RUNNING)
                await self._repo.save(running)
                t_proc = time.perf_counter()
                if self._observer:
                    self._observer.started(running)

                result = await run_with_retry(
                    lambda attempt: asyncio.wait_for(self._work(running), timeout),
                    self._retry, record=record, sleep=self._sleep, rng=self._rng)

                spent = (time.perf_counter() - t_proc) * 1000
                complete = getattr(self._repo, "complete_job", None)
                if complete:
                    await complete(job.job_id, result)
                    done = await self._repo.get(job.job_id)
                    if done is not None:
                        await self._repo.save(replace(done, retry_count=len(record)))
                else:
                    await self._repo.save(running.with_status(
                        JobStatus.COMPLETED, result=result, retry_count=len(record)))

                await self._record_attempt(running, len(record) + 1, "succeeded",
                                           None, None, spent)
                if self._observer:
                    self._observer.finished(running, "succeeded", spent, None, len(record))

        except asyncio.CancelledError:
            await self._finalize(job, JobStatus.CANCELLED, error="cancelled",
                                 code="cancelled", retries=len(record),
                                 duration_ms=(time.perf_counter() - t_proc) * 1000)
            raise
        except asyncio.TimeoutError:
            await self._finalize(job, JobStatus.TIMEOUT, error="timeout",
                                 code="job_timeout", retries=len(record),
                                 duration_ms=(time.perf_counter() - t_proc) * 1000)
        except ModelError as e:
            await self._finalize(job, JobStatus.FAILED, error=str(e),
                                 code=e.code.value, retries=len(record),
                                 duration_ms=(time.perf_counter() - t_proc) * 1000)
        except ResultConflictError as e:
            cur = await self._repo.get(job.job_id)
            if cur is not None and await self._repo.get_report(job.job_id) is not None:
                await self._repo.save(cur.with_status(
                    JobStatus.SUCCEEDED, error=None, error_code=None,
                    retry_count=len(record)))
                await self._record_attempt(job, len(record) + 1, "conflict",
                                           "result_conflict", "permanent",
                                           (time.perf_counter() - t_proc) * 1000)
                if self._observer:
                    self._observer.finished(job, "succeeded",
                                            (time.perf_counter() - t_proc) * 1000,
                                            "result_conflict", len(record))
            else:
                await self._finalize(job, JobStatus.FAILED, error=str(e),
                                     code="result_conflict", retries=len(record),
                                     duration_ms=(time.perf_counter() - t_proc) * 1000)
        
        except Exception as e:
            await self._finalize(job, JobStatus.FAILED, error=str(e),
                                 code=error_code(e), retries=len(record),
                                 duration_ms=(time.perf_counter() - t_proc) * 1000)
        finally:
            for rec in record:
                await self._record_attempt(job, rec.attempt, "failed",
                                           rec.error_code, rec.kind.value, rec.duration_ms)
                if self._observer:
                    self._observer.attempt_failed(job, rec)

            cur = await self._repo.get(job.job_id)
            if cur is not None:
                elapsed = (time.perf_counter() - t_proc) * 1000
                n = len(record) + 1
                if cur.status in (JobStatus.PENDING, JobStatus.RUNNING):
                    await self._record_attempt(job, n, "interrupted", "crash", "crash", elapsed)
                    if self._observer:
                        self._observer.interrupted(job)
                elif cur.status == JobStatus.SUCCEEDED:
                    await self._record_attempt(job, n, "succeeded", None, None, elapsed)

            self._tasks.pop(job.job_id, None)