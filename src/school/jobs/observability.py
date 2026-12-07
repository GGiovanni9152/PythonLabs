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