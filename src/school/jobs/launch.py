from __future__ import annotations

import hashlib
from dataclasses import replace

from school.jobs.models import AnalysisJob
from school.jobs.storage import SqliteStore, IdempotencyConflictError


def fingerprint(submission_hash: str, analyzer_id: str, config_hash: str) -> str:
    return hashlib.sha256(f"{submission_hash}|{analyzer_id}|{config_hash}".encode()).hexdigest()


class LaunchService:
    def __init__(self, store: SqliteStore, executor) -> None:
        self._store, self._exec = store, executor

    async def launch(self, submission, submission_hash: str, analyzer_id: str,
                     config_hash: str, idempotency_key: str, timeout: float | None = None,
                     owner_id: str | None = None, model_version: str | None = None,
                     mlflow_run_id: str | None = None) -> AnalysisJob:
        fp = fingerprint(submission_hash, analyzer_id, config_hash)

        existing = await self._store.get_by_key(idempotency_key)
        if existing:
            if existing.payload_fingerprint != fp:
                raise IdempotencyConflictError("same key, different payload")
            return existing

        await self._store.save_submission(submission, submission_hash)

        attempt = await self._store.next_attempt(
            submission.submission_id, analyzer_id, config_hash)
        job = replace(
            AnalysisJob.create(submission.submission_id, submission_hash, analyzer_id, config_hash),
            attempt_no=attempt, idempotency_key=idempotency_key, payload_fingerprint=fp,
            owner_id=owner_id, model_version=model_version, mlflow_run_id=mlflow_run_id)
        await self._exec.submit(job, timeout)
        return job