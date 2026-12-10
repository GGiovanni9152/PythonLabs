from __future__ import annotations

import json
import sys
import uuid
from typing import Any

ALLOWED_FIELDS = frozenset({
    "event", "correlation_id", "job_id", "attempt_no", "status",
    "duration_ms", "error_code", "analyzer_id", "analyzer_version",
    "retry_count", "kind",
})

TERMINAL_EVENTS = frozenset({"job_finished", "job_interrupted", "job_recovered"})
PROBLEM_STATUSES = frozenset({"failed", "timeout", "cancelled"})


def new_correlation_id() -> str:
    return uuid.uuid4().hex[:16]


class JsonLineLogger:
    def __init__(self, sink: Any = None) -> None:
        self._sink = sink if sink is not None else sys.stdout

    def emit(self, **fields: Any) -> dict:
        event = {k: v for k, v in fields.items() if k in ALLOWED_FIELDS and v is not None}
        if "duration_ms" in event:
            event["duration_ms"] = round(float(event["duration_ms"]), 3)
        if isinstance(self._sink, list):
            self._sink.append(event)
        else:
            self._sink.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
        return event


class JobObserver:
    def __init__(self, logger: JsonLineLogger) -> None:
        self._log = logger

    def started(self, job) -> None:
        self._log.emit(event="job_started", correlation_id=job.correlation_id,
                       job_id=job.job_id, attempt_no=job.attempt_no, status="running",
                       analyzer_id=job.analyzer_id, analyzer_version=job.analyzer_version)

    def attempt_failed(self, job, rec) -> None:
        self._log.emit(event="attempt_failed", correlation_id=job.correlation_id,
                       job_id=job.job_id, attempt_no=rec.attempt, status="failed",
                       error_code=rec.error_code, kind=rec.kind.value,
                       duration_ms=rec.duration_ms, analyzer_version=job.analyzer_version)

    def finished(self, job, status: str, duration_ms: float,
                 error_code: str | None, retry_count: int) -> None:
        self._log.emit(event="job_finished", correlation_id=job.correlation_id,
                       job_id=job.job_id, attempt_no=job.attempt_no, status=status,
                       duration_ms=duration_ms, error_code=error_code,
                       retry_count=retry_count, analyzer_version=job.analyzer_version)

    def interrupted(self, job, error_code: str = "crash") -> None:
        self._log.emit(event="job_interrupted", correlation_id=job.correlation_id,
                       job_id=job.job_id, attempt_no=job.attempt_no, status="running",
                       error_code=error_code, analyzer_version=job.analyzer_version)

    def recovered(self, action: dict, correlation_id: str | None = None) -> None:
        reconciled = action.get("action") == "reconciled_succeeded"
        self._log.emit(event="job_recovered", job_id=action.get("job_id"),
                       correlation_id=correlation_id,
                       status="succeeded" if reconciled else "failed",
                       error_code=None if reconciled else "interrupted")


def triage(events: list[dict]) -> list[dict]:
    started: dict[str, dict] = {}
    terminal: dict[str, dict] = {}
    for e in events:
        ev = e.get("event")
        jid = e.get("job_id")
        if not jid:
            continue
        if ev == "job_started":
            started[jid] = e
        elif ev in TERMINAL_EVENTS:
            terminal[jid] = e

    problems: list[dict] = []
    for jid, e in terminal.items():
        if e.get("status") in PROBLEM_STATUSES or e.get("error_code"):
            problems.append({
                "job_id": jid,
                "status": e.get("status"),
                "reason": e.get("error_code"),
                "attempt_no": e.get("attempt_no"),
                "correlation_id": e.get("correlation_id") or started.get(jid, {}).get("correlation_id"),
            })
    for jid in started.keys() - terminal.keys():
        problems.append({
            "job_id": jid,
            "status": "unfinished",
            "reason": "no_terminal_event",
            "attempt_no": started[jid].get("attempt_no"),
            "correlation_id": started[jid].get("correlation_id"),
        })
    return problems


def load_events(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]