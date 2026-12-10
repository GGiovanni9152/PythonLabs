from __future__ import annotations

import asyncio
import sqlite3
from enum import Enum

from pydantic import ValidationError

from school.domain.errors import SubmissionError
from school.jobs.errors import QueueFullError
from school.jobs.model_adapter import ModelError, ModelErrorCode
from school.jobs.storage import IdempotencyConflictError, ResultConflictError, SubmissionConflictError
from school.ai.limits import InputTooLargeError

class FailureKind(str, Enum):
    PERMANENT = "permanent"
    TRANSIENT = "transient"


def classify(exc: BaseException) -> FailureKind:
    if isinstance(exc, ModelError):
        return (
                FailureKind.TRANSIENT
                if exc.code in (ModelErrorCode.TIMEOUT, ModelErrorCode.UNAVAILABLE)
                else FailureKind.PERMANENT
            )
    if isinstance(exc, sqlite3.OperationalError):
        return (
                FailureKind.TRANSIENT
                if "locked" in str(exc).lower() or "busy" in str(exc).lower()
                else FailureKind.PERMANENT
            )
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, ConnectionError, OSError)):
        return FailureKind.TRANSIENT
    return FailureKind.PERMANENT


def error_code(exc: BaseException) -> str:
    if isinstance(exc, InputTooLargeError):
        return "input_too_large"
    if isinstance(exc, ModelError):
        return exc.code.value
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "job_timeout"
    if isinstance(exc, sqlite3.OperationalError):
        return "storage_busy"
    if isinstance(exc, (ConnectionError, OSError)):
        return "unavailable"
    if isinstance(exc, ValidationError):
        return "invalid_schema"
    if isinstance(exc, SyntaxError):
        return "invalid_code"
    if isinstance(exc, SubmissionError):
        return exc.code
    if isinstance(exc, IdempotencyConflictError):
        return "idempotency_conflict"
    if isinstance(exc, SubmissionConflictError):
        return "submission_conflict"
    if isinstance(exc, ResultConflictError):
        return "result_conflict"
    if isinstance(exc, QueueFullError):
        return "queue_full"
    return "internal_error"