from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from pydantic import BaseModel

from school.api.sanitize import sanitize
from school.domain.teacher import DecisionNotFoundError, DecisionValidationError
from school.jobs.launch import LaunchService
from school.jobs.models import AnalysisJob
from school.jobs.storage import IdempotencyConflictError, SubmissionConflictError
from school.teaching.decisions import DecisionService


class SubmissionIn(BaseModel):
    submission_id: str
    student_id: str
    assignment_id: str
    text: str = ""
    code: str = ""
    ai_declaration: dict | None = None


class AnalysisIn(BaseModel):
    analyzer_id: str
    config_hash: str
    idempotency_key: str
    model_version: str | None = None
    analyzer_version: str | None = None
    mlflow_run_id: str | None = None


class DecisionIn(BaseModel):
    outcome: str
    rationale: str = ""


def submission_hash(text: str, code: str, ai_declaration: dict | None) -> str:
    blob = json.dumps({"text": text, "code": code, "ai_declaration": ai_declaration or {}},
                      sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


def create_app(store, executor, teacher_assignments: dict[str, set[str]] | None = None) -> FastAPI:
    app = FastAPI(title="school-analyzer")
    launch = LaunchService(store, executor)
    teachers = teacher_assignments or {}
    decisions = DecisionService(store, teachers)

    def identity(x_user_id: str = Header(...), x_role: str = Header("student")) -> tuple[str, str]:
        return x_user_id, x_role

    async def accessible_submission(sid: str, uid: str, role: str) -> dict:
        payload = await store.get_submission(sid)
        if payload is None:
            raise HTTPException(404, "not found")
        if role == "teacher":
            if payload.get("assignment_id") not in teachers.get(uid, set()):
                raise HTTPException(404, "not found")
        elif await store.get_submission_owner(sid) != uid:
            raise HTTPException(404, "not found")
        return payload

    async def accessible_job(job_id: str, uid: str, role: str) -> AnalysisJob:
        job = await store.get(job_id)
        if job is None:
            raise HTTPException(404, "not found")
        await accessible_submission(job.submission_id, uid, role)
        return job

    def job_view(job: AnalysisJob, report=None) -> dict:
        return sanitize({
            "job_id": job.job_id, "submission_id": job.submission_id,
            "status": job.status.value, "attempt_no": job.attempt_no,
            "analyzer_id": job.analyzer_id, "config_hash": job.config_hash,
            "model_version": job.model_version, "mlflow_run_id": job.mlflow_run_id,
            "error_code": job.error_code, "retry_count": job.retry_count, "result": report,
        })

    def decision_view(d) -> dict:
        return {"decision_id": d.decision_id, "report_id": d.report_id,
                "teacher_id": d.teacher_id, "outcome": d.outcome.value,
                "rationale": d.rationale, "created_at": d.created_at.isoformat()}

    @app.post("/submissions", status_code=201)
    async def create_submission(body: SubmissionIn, ident=Depends(identity)):
        uid, _ = ident
        h = submission_hash(body.text, body.code, body.ai_declaration)
        try:
            await store.save_submission(SimpleNamespace(**body.model_dump()), h, owner_id=uid)
        except SubmissionConflictError:
            raise HTTPException(409, "submission is immutable")
        return {"submission_id": body.submission_id, "submission_hash": h}

    @app.post("/submissions/{sid}/analysis", status_code=202)
    async def start_analysis(sid: str, body: AnalysisIn, response: Response,
                             ident=Depends(identity),
                             x_correlation_id: str | None = Header(None)):
        uid, role = ident
        payload = await accessible_submission(sid, uid, role)
        h = submission_hash(payload.get("text", ""), payload.get("code", ""),
                            payload.get("ai_declaration"))
        try:
            job = await launch.launch(SimpleNamespace(**payload), h, body.analyzer_id,
                                      body.config_hash, body.idempotency_key, owner_id=uid,
                                      model_version=body.model_version, mlflow_run_id=body.mlflow_run_id,
                                      correlation_id=x_correlation_id,
                                      analyzer_version=body.analyzer_version)
        except IdempotencyConflictError:
            raise HTTPException(409, "idempotency key reused with different payload")
        response.headers["Location"] = f"/jobs/{job.job_id}"
        return job_view(job)

    @app.get("/jobs/{job_id}")
    async def get_job(job_id: str, ident=Depends(identity)):
        uid, role = ident
        job = await accessible_job(job_id, uid, role)
        return job_view(job, await store.get_report(job_id))

    @app.get("/submissions/{sid}/reports")
    async def get_reports(sid: str, ident=Depends(identity)):
        uid, role = ident
        await accessible_submission(sid, uid, role)
        return sanitize(await store.list_reports(sid))

    @app.post("/jobs/{job_id}/cancel")
    async def cancel_job(job_id: str, ident=Depends(identity)):
        uid, role = ident
        job = await accessible_job(job_id, uid, role)
        job = await executor.cancel(job.job_id)
        return job_view(job, await store.get_report(job.job_id))


    @app.post("/reports/{report_id}/decisions", status_code=201)
    async def add_decision(report_id: str, body: DecisionIn, ident=Depends(identity)):
        uid, role = ident
        if role != "teacher":
            raise HTTPException(403, "only teacher may record a decision")
        try:
            d = await decisions.record(report_id, uid, body.outcome, body.rationale)
        except DecisionValidationError as e:
            raise HTTPException(422, str(e))
        except DecisionNotFoundError:
            raise HTTPException(404, "not found")
        return decision_view(d)

    @app.get("/reports/{report_id}/decisions")
    async def get_decisions(report_id: str, ident=Depends(identity)):
        uid, role = ident
        if role != "teacher":
            raise HTTPException(403, "only teacher may read decisions")
        try:
            items = await decisions.history(report_id, uid)
        except DecisionNotFoundError:
            raise HTTPException(404, "not found")
        return [decision_view(d) for d in items]


    @app.get("/submissions/{sid}/feedback")
    async def get_feedback(sid: str, ident=Depends(identity)):
        uid, role = ident
        await accessible_submission(sid, uid, role)
        return sanitize(await decisions.student_feedback(sid))

    return app