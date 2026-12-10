from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum


class DecisionOutcome(str, Enum):
    NO_ISSUE = "no_issue"
    NEEDS_CLARIFICATION = "needs_clarification"
    POLICY_VIOLATION = "policy_violation"


class DecisionValidationError(Exception):
    """permanent: некорректное решение человека"""


class DecisionNotFoundError(Exception):
    """Объект недоступен или не существует"""


@dataclass(frozen=True, slots=True)
class TeacherDecision:
    decision_id: str
    report_id: str
    teacher_id: str
    outcome: DecisionOutcome
    rationale: str
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @staticmethod
    def create(report_id: str, teacher_id: str, outcome: str, rationale: str) -> "TeacherDecision":
        try:
            parsed = DecisionOutcome(outcome)
        except ValueError:
            raise DecisionValidationError(f"unknown outcome: {outcome}") from None
        text = (rationale or "").strip()
        if parsed is DecisionOutcome.POLICY_VIOLATION and not text:
            raise DecisionValidationError("policy_violation requires non-empty rationale")
        return TeacherDecision(str(uuid.uuid4()), report_id, teacher_id, parsed, text)