from __future__ import annotations

from school.domain.teacher import DecisionNotFoundError, TeacherDecision, DecisionOutcome

class DecisionService:
    def __init__(self, store, teacher_assignments: dict[str, set[str]] | None = None) -> None:
        self._store = store
        self._teachers = teacher_assignments or {}

    async def _check_teacher(self, report_id: str, teacher_id: str) -> None:
        job = await self._store.get(report_id)
        if job is None or await self._store.get_report(report_id) is None:
            raise DecisionNotFoundError("report not found")
        payload = await self._store.get_submission(job.submission_id) or {}
        if payload.get("assignment_id") not in self._teachers.get(teacher_id, set()):
            raise DecisionNotFoundError("report not found")

    async def record(self, report_id: str, teacher_id: str,
                     outcome: str, rationale: str) -> TeacherDecision:
        await self._check_teacher(report_id, teacher_id)
        decision = TeacherDecision.create(report_id, teacher_id, outcome, rationale)
        await self._store.add_decision(decision)
        return decision

    async def history(self, report_id: str, teacher_id: str) -> list[TeacherDecision]:
        await self._check_teacher(report_id, teacher_id)
        return await self._store.list_decisions(report_id)

    async def student_feedback(self, submission_id: str) -> list[dict]:
        out = []
        for r in await self._store.list_reports(submission_id):
            decisions = await self._store.list_decisions(r["job_id"])
            out.append({
                "job_id": r["job_id"],
                "report": r["report"],
                "decisions": [{
                    "decision_id": d.decision_id,
                    "outcome": d.outcome.value,
                    "created_at": d.created_at.isoformat(),
                    "feedback": d.rationale if d.outcome is DecisionOutcome.NEEDS_CLARIFICATION else None,
                } for d in decisions],
            })
        return out