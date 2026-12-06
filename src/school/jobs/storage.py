from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from typing import Any

from school.jobs.models import AnalysisJob, JobStatus, TERMINAL


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()

def _to_payload(obj: Any) -> dict[str, Any]:
    if is_dataclass(obj) and not isinstance(obj, type):
        return asdict(obj)
    if isinstance(obj, dict):
        return dict(obj)
    if hasattr(obj, "__dict__"):
        return dict(vars(obj))
    if hasattr(obj, "__slots__"):
        return {n: getattr(obj, n) for n in obj.__slots__ if hasattr(obj, n)}
    raise TypeError(f"cannot serialize {type(obj).__name__}")


class SubmissionConflictError(Exception): ...
class IdempotencyConflictError(Exception): ...


class SqliteStore:
    def __init__(self, path: str, recover: bool = True) -> None:
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._schema()
        if recover:
            self._recover()

    def _schema(self) -> None:
        with self._conn:
            self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS submissions(
                submission_id TEXT PRIMARY KEY, hash TEXT NOT NULL, payload TEXT NOT NULL,
                owner_id TEXT);
            CREATE TABLE IF NOT EXISTS jobs(
                job_id TEXT PRIMARY KEY, submission_id TEXT, submission_hash TEXT,
                analyzer_id TEXT, config_hash TEXT, status TEXT, attempt_no INTEGER,
                created_at TEXT, started_at TEXT, finished_at TEXT, error TEXT, error_code TEXT,
                idempotency_key TEXT UNIQUE, payload_fingerprint TEXT,
                owner_id TEXT, model_version TEXT, mlflow_run_id TEXT);
            CREATE TABLE IF NOT EXISTS reports(
                job_id TEXT PRIMARY KEY, payload TEXT NOT NULL, created_at TEXT NOT NULL);
            """)

    def _recover(self) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE jobs SET status=?, error=?, error_code=?, finished_at=? "
                "WHERE status IN (?,?)",
                (JobStatus.FAILED.value, "interrupted", "interrupted", _now(),
                 JobStatus.PENDING.value, JobStatus.RUNNING.value))

    def close(self) -> None:
        self._conn.close()

    async def save_submission(self, submission: Any, hash_: str, owner_id: str | None = None) -> None:
        payload = json.dumps(_to_payload(submission), ensure_ascii=False, default=str)
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT hash FROM submissions WHERE submission_id=?",
                (submission.submission_id,)).fetchone()
            if row:
                if row["hash"] != hash_:
                    raise SubmissionConflictError("original submission is immutable")
                return
            self._conn.execute("INSERT INTO submissions VALUES(?,?,?,?)",
                               (submission.submission_id, hash_, payload, owner_id))

    async def get_submission_owner(self, submission_id: str) -> str | None:
        r = self._conn.execute("SELECT owner_id FROM submissions WHERE submission_id=?",
                               (submission_id,)).fetchone()
        return r["owner_id"] if r else None

    async def get_submission(self, submission_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT payload FROM submissions WHERE submission_id=?", (submission_id,)).fetchone()
        return json.loads(row["payload"]) if row else None

    async def save(self, job: AnalysisJob) -> None:
        with self._lock, self._conn:
            self._conn.execute("""
                INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(job_id) DO UPDATE SET
                  status=excluded.status, started_at=excluded.started_at,
                  finished_at=excluded.finished_at, error=excluded.error,
                  error_code=excluded.error_code, attempt_no=excluded.attempt_no
            """, (job.job_id, job.submission_id, job.submission_hash, job.analyzer_id,
                  job.config_hash, job.status.value, job.attempt_no,
                  job.created_at.isoformat(),
                  job.started_at.isoformat() if job.started_at else None,
                  job.finished_at.isoformat() if job.finished_at else None,
                  job.error, job.error_code, job.idempotency_key, job.payload_fingerprint,
                  job.owner_id, job.model_version, job.mlflow_run_id))

    def _row_to_job(self, r: sqlite3.Row) -> AnalysisJob:
        return AnalysisJob(
            job_id=r["job_id"], submission_id=r["submission_id"],
            submission_hash=r["submission_hash"], analyzer_id=r["analyzer_id"],
            config_hash=r["config_hash"], status=JobStatus(r["status"]),
            attempt_no=r["attempt_no"],
            created_at=datetime.fromisoformat(r["created_at"]),
            started_at=datetime.fromisoformat(r["started_at"]) if r["started_at"] else None,
            finished_at=datetime.fromisoformat(r["finished_at"]) if r["finished_at"] else None,
            error=r["error"], error_code=r["error_code"],
            idempotency_key=r["idempotency_key"], payload_fingerprint=r["payload_fingerprint"],
            owner_id=r["owner_id"], model_version=r["model_version"], mlflow_run_id=r["mlflow_run_id"])

    async def get(self, job_id: str) -> AnalysisJob | None:
        r = self._conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        return self._row_to_job(r) if r else None

    async def get_by_key(self, key: str) -> AnalysisJob | None:
        r = self._conn.execute("SELECT * FROM jobs WHERE idempotency_key=?", (key,)).fetchone()
        return self._row_to_job(r) if r else None

    async def list_by_status(self, status: JobStatus) -> list[AnalysisJob]:
        rows = self._conn.execute("SELECT * FROM jobs WHERE status=?", (status.value,)).fetchall()
        return [self._row_to_job(r) for r in rows]

    async def list_by_submission(self, submission_id: str) -> list[AnalysisJob]:
        rows = self._conn.execute("SELECT * FROM jobs WHERE submission_id=?", (submission_id,)).fetchall()
        return [self._row_to_job(r) for r in rows]

    async def list_reports(self, submission_id: str) -> list[dict]:
        rows = self._conn.execute("""
            SELECT r.job_id, r.payload, r.created_at FROM reports r
            JOIN jobs j ON j.job_id = r.job_id
            WHERE j.submission_id=? ORDER BY r.created_at
        """, (submission_id,)).fetchall()
        return [{"job_id": x["job_id"], "report": json.loads(x["payload"]),
                 "created_at": x["created_at"]} for x in rows]

    async def next_attempt(self, submission_id: str, analyzer_id: str, config_hash: str) -> int:
        r = self._conn.execute(
            "SELECT MAX(attempt_no) m FROM jobs WHERE submission_id=? AND analyzer_id=? AND config_hash=?",
            (submission_id, analyzer_id, config_hash)).fetchone()
        return (r["m"] or 0) + 1

    async def complete_job(self, job_id: str, report: dict[str, Any]) -> None:
        with self._lock, self._conn:
            self._conn.execute("INSERT INTO reports VALUES(?,?,?)",
                               (job_id, json.dumps(report), _now()))
            self._conn.execute(
                "UPDATE jobs SET status=?, finished_at=?, error=NULL, error_code=NULL WHERE job_id=?",
                (JobStatus.SUCCEEDED.value, _now(), job_id))

    async def get_report(self, job_id: str) -> dict | None:
        r = self._conn.execute("SELECT payload FROM reports WHERE job_id=?", (job_id,)).fetchone()
        return json.loads(r["payload"]) if r else None