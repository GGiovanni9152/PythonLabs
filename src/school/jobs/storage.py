from __future__ import annotations

import json
import sqlite3
import threading
import statistics
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from typing import Any

from school.jobs.models import AnalysisJob, JobStatus
from school.domain.teacher import DecisionOutcome, TeacherDecision


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()

def _canon(payload: str | dict) -> str:
    obj = json.loads(payload) if isinstance(payload, str) else payload
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)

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


class SubmissionConflictError(Exception):
    """Оригинальная сдача неизменяема"""


class IdempotencyConflictError(Exception):
    """Тот же idempotency_key с другой нагрузкой"""


class ResultConflictError(Exception):
    """Повторная запись другого результата для того же job"""


class SqliteStore:
    def __init__(self, path: str, recover: bool = True) -> None:
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self.recovery_actions: list[dict] = []
        self._schema()
        self._migrate()
        if recover:
            self._recover()

    def _schema(self) -> None:
        with self._conn:
            self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS submissions(
                submission_id TEXT PRIMARY KEY,
                hash TEXT NOT NULL,
                payload TEXT NOT NULL,
                owner_id TEXT);
            CREATE TABLE IF NOT EXISTS jobs(
                job_id TEXT PRIMARY KEY,
                submission_id TEXT,
                submission_hash TEXT,
                analyzer_id TEXT,
                config_hash TEXT,
                status TEXT,
                attempt_no INTEGER,
                created_at TEXT,
                started_at TEXT,
                finished_at TEXT,
                error TEXT,
                error_code TEXT,
                idempotency_key TEXT UNIQUE,
                payload_fingerprint TEXT,
                owner_id TEXT,
                model_version TEXT,
                mlflow_run_id TEXT,
                retry_count INTEGER DEFAULT 0,
                correlation_id TEXT,
                analyzer_version TEXT);
            CREATE TABLE IF NOT EXISTS reports(
                job_id TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS job_attempts(
                job_id TEXT NOT NULL,
                attempt_no INTEGER NOT NULL,
                status TEXT NOT NULL,
                error_code TEXT,
                kind TEXT,
                duration_ms REAL,
                payload TEXT,
                created_at TEXT NOT NULL,
                PRIMARY KEY(job_id, attempt_no));
            CREATE TABLE IF NOT EXISTS teacher_decisions(
                decision_id TEXT PRIMARY KEY,
                report_id TEXT NOT NULL,
                teacher_id TEXT NOT NULL,
                outcome TEXT NOT NULL,
                rationale TEXT NOT NULL,
                created_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_decisions_report
                ON teacher_decisions(report_id, created_at);
            CREATE INDEX IF NOT EXISTS idx_jobs_submission ON jobs(submission_id);
            CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
            """)

    def _migrate(self) -> None:
        with self._conn:
            job_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(jobs)")}
            for name, decl in (("owner_id", "TEXT"),
                               ("model_version", "TEXT"),
                               ("mlflow_run_id", "TEXT"),
                               ("retry_count", "INTEGER DEFAULT 0"),
                               ("correlation_id", "TEXT"),
                               ("analyzer_version", "TEXT")):
                if name not in job_cols:
                    self._conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {decl}")
            sub_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(submissions)")}
            if "owner_id" not in sub_cols:
                self._conn.execute("ALTER TABLE submissions ADD COLUMN owner_id TEXT")

    def _recover(self) -> None:
        actions: list[dict] = []
        with self._lock, self._conn:
            rows = self._conn.execute(
                "SELECT job_id FROM jobs WHERE status IN (?,?)",
                (JobStatus.PENDING.value, JobStatus.RUNNING.value)).fetchall()
            for r in rows:
                job_id = r["job_id"]
                has_report = self._conn.execute(
                    "SELECT 1 FROM reports WHERE job_id=?", (job_id,)).fetchone()
                if has_report:
                    self._conn.execute(
                        "UPDATE jobs SET status=?, error=NULL, error_code=NULL, "
                        "finished_at=COALESCE(finished_at, ?) WHERE job_id=?",
                        (JobStatus.SUCCEEDED.value, _now(), job_id))
                    actions.append({"job_id": job_id, "action": "reconciled_succeeded"})
                else:
                    self._conn.execute(
                        "UPDATE jobs SET status=?, error=?, error_code=?, finished_at=? "
                        "WHERE job_id=?",
                        (JobStatus.FAILED.value, "interrupted", "interrupted", _now(), job_id))
                    actions.append({"job_id": job_id, "action": "finalized_interrupted"})
        self.recovery_actions = actions

    async def record_attempt(self, job_id: str, attempt_no: int, *, status: str,
                             error_code: str | None = None, kind: str | None = None,
                             duration_ms: float | None = None,
                             diagnostic: dict | None = None) -> None:
        payload = (json.dumps(diagnostic, sort_keys=True, ensure_ascii=False, default=str)
                   if diagnostic is not None else None)
        with self._lock, self._conn:
            self._conn.execute("""
                INSERT OR IGNORE INTO job_attempts(
                    job_id, attempt_no, status, error_code, kind, duration_ms, payload, created_at)
                VALUES(?,?,?,?,?,?,?,?)
            """, (job_id, attempt_no, status, error_code, kind, duration_ms, payload, _now()))

    async def list_attempts(self, job_id: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM job_attempts WHERE job_id=? ORDER BY attempt_no", (job_id,)).fetchall()
        return [{"attempt_no": r["attempt_no"], "status": r["status"],
                 "error_code": r["error_code"], "kind": r["kind"],
                 "duration_ms": r["duration_ms"],
                 "diagnostic": json.loads(r["payload"]) if r["payload"] else None}
                for r in rows]

    async def summary(self) -> dict:
        rows = self._conn.execute("SELECT status, COUNT(*) c FROM jobs GROUP BY status").fetchall()
        by_status = {r["status"]: r["c"] for r in rows}
        retries = self._conn.execute("SELECT COALESCE(SUM(retry_count),0) s FROM jobs").fetchone()["s"]
        attempts = self._conn.execute("SELECT COUNT(*) c FROM job_attempts").fetchone()["c"]
        rows = self._conn.execute(
            "SELECT started_at, finished_at FROM jobs "
            "WHERE started_at IS NOT NULL AND finished_at IS NOT NULL").fetchall()
        durations = [(datetime.fromisoformat(r["finished_at"])
                      - datetime.fromisoformat(r["started_at"])).total_seconds() * 1000
                     for r in rows]
        return {
            "jobs_total": sum(by_status.values()),
            "jobs_by_status": by_status,
            "retries_total": retries,
            "attempts_recorded": attempts,
            "processed": len(durations),
            "duration_ms_total": round(sum(durations), 3),
            "duration_ms_median": round(statistics.median(durations), 3) if durations else 0.0,
        }

    def close(self) -> None:
        self._conn.close()

    async def save_submission(self, submission: Any, hash_: str,
                              owner_id: str | None = None) -> None:
        payload = json.dumps(_to_payload(submission), ensure_ascii=False, default=str)
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT hash FROM submissions WHERE submission_id=?",
                (submission.submission_id,)).fetchone()
            if row:
                if row["hash"] != hash_:
                    raise SubmissionConflictError("original submission is immutable")
                return
            self._conn.execute(
                "INSERT INTO submissions(submission_id, hash, payload, owner_id) VALUES(?,?,?,?)",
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
                INSERT INTO jobs(
                    job_id, submission_id, submission_hash, analyzer_id, config_hash,
                    status, attempt_no, created_at, started_at, finished_at,
                    error, error_code, idempotency_key, payload_fingerprint,
                    owner_id, model_version, mlflow_run_id, retry_count, correlation_id, analyzer_version)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(job_id) DO UPDATE SET
                    status=excluded.status,
                    started_at=excluded.started_at,
                    finished_at=excluded.finished_at,
                    error=excluded.error,
                    error_code=excluded.error_code,
                    attempt_no=excluded.attempt_no,
                    retry_count=excluded.retry_count,
                    correlation_id=COALESCE(excluded.correlation_id, jobs.correlation_id),
                    analyzer_version=COALESCE(excluded.analyzer_version, jobs.analyzer_version)
            """, (job.job_id, job.submission_id, job.submission_hash, job.analyzer_id,
                  job.config_hash, job.status.value, job.attempt_no,
                  job.created_at.isoformat(),
                  job.started_at.isoformat() if job.started_at else None,
                  job.finished_at.isoformat() if job.finished_at else None,
                  job.error, job.error_code, job.idempotency_key, job.payload_fingerprint,
                  job.owner_id, job.model_version, job.mlflow_run_id, job.retry_count, job.correlation_id, job.analyzer_version))

    def _row_to_job(self, r: sqlite3.Row) -> AnalysisJob:
        keys = r.keys()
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
            owner_id=r["owner_id"] if "owner_id" in keys else None,
            model_version=r["model_version"] if "model_version" in keys else None,
            mlflow_run_id=r["mlflow_run_id"] if "mlflow_run_id" in keys else None,
            retry_count=(r["retry_count"] or 0) if "retry_count" in keys else 0,
            correlation_id=r["correlation_id"] if "correlation_id" in keys else None,
            analyzer_version=r["analyzer_version"] if "analyzer_version" in keys else None
            )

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
        rows = self._conn.execute(
            "SELECT * FROM jobs WHERE submission_id=? ORDER BY created_at",
            (submission_id,)).fetchall()
        return [self._row_to_job(r) for r in rows]

    async def next_attempt(self, submission_id: str, analyzer_id: str, config_hash: str) -> int:
        r = self._conn.execute(
            "SELECT MAX(attempt_no) m FROM jobs WHERE submission_id=? AND analyzer_id=? AND config_hash=?",
            (submission_id, analyzer_id, config_hash)).fetchone()
        return (r["m"] or 0) + 1

    async def complete_job(self, job_id: str, report: dict[str, Any]) -> None:
        payload = _canon(report)
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT payload FROM reports WHERE job_id=?", (job_id,)).fetchone()
            if row is not None:
                if _canon(row["payload"]) != payload:
                    raise ResultConflictError(f"result already recorded for {job_id}")
            else:
                self._conn.execute(
                    "INSERT INTO reports(job_id, payload, created_at) VALUES(?,?,?)",
                    (job_id, payload, _now()))
            self._conn.execute(
                "UPDATE jobs SET status=?, error=NULL, error_code=NULL, "
                "finished_at=COALESCE(finished_at, ?) WHERE job_id=?",
                (JobStatus.SUCCEEDED.value, _now(), job_id))

    async def get_report(self, job_id: str) -> dict | None:
        r = self._conn.execute("SELECT payload FROM reports WHERE job_id=?", (job_id,)).fetchone()
        return json.loads(r["payload"]) if r else None

    async def list_reports(self, submission_id: str) -> list[dict]:
        rows = self._conn.execute("""
            SELECT r.job_id, r.payload, r.created_at FROM reports r
            JOIN jobs j ON j.job_id = r.job_id
            WHERE j.submission_id=? ORDER BY r.created_at
        """, (submission_id,)).fetchall()
        return [{"job_id": x["job_id"], "report": json.loads(x["payload"]),
                 "created_at": x["created_at"]} for x in rows]

    async def add_decision(self, decision: TeacherDecision) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO teacher_decisions(decision_id, report_id, teacher_id, "
                "outcome, rationale, created_at) VALUES(?,?,?,?,?,?)",
                (decision.decision_id, decision.report_id, decision.teacher_id,
                 decision.outcome.value, decision.rationale, decision.created_at.isoformat()))

    async def list_decisions(self, report_id: str) -> list[TeacherDecision]:
        rows = self._conn.execute(
            "SELECT * FROM teacher_decisions WHERE report_id=? ORDER BY created_at, decision_id",
            (report_id,)).fetchall()
        return [TeacherDecision(
            decision_id=r["decision_id"], report_id=r["report_id"], teacher_id=r["teacher_id"],
            outcome=DecisionOutcome(r["outcome"]), rationale=r["rationale"],
            created_at=datetime.fromisoformat(r["created_at"])) for r in rows]