from __future__ import annotations

import json
import os
from pathlib import Path

from school.ai.fallback import ResilientAnalyzer
from school.ai.limits import InputLimits
from school.api.app import create_app
from school.jobs.adapters import SlowAdapter
from school.jobs.executor import JobExecutor
from school.jobs.model_adapter import BatchConfig, GuardedModelAdapter, StubModelAdapter
from school.jobs.observability import JobObserver, JsonLineLogger
from school.jobs.retry import RetryPolicy
from school.jobs.storage import SqliteStore


def _env_int(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


def _env_float(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


def build_app():
    db = os.getenv("LAB4_DB", "data/lab4.sqlite")
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    store = SqliteStore(db)

    observer = JobObserver(JsonLineLogger())
    for action in store.recovery_actions:
        observer.recovered(action)

    mode = os.getenv("MODE", "baseline")
    baseline = SlowAdapter(delay=_env_float("BASELINE_DELAY", 0.01))

    model = None
    if mode == "stub":
        model = GuardedModelAdapter(
            StubModelAdapter(),
            concurrency_limit=_env_int("MODEL_CONCURRENCY", 2),
            timeout=_env_float("MODEL_TIMEOUT", 5.0),
            batch_config=BatchConfig(_env_int("BATCH_SIZE", 8)))
    elif mode == "provider":
        from school.ai.provider import build_provider_from_env 
        model = GuardedModelAdapter(
            build_provider_from_env(),
            concurrency_limit=_env_int("MODEL_CONCURRENCY", 2),
            timeout=_env_float("MODEL_TIMEOUT", 15.0),
            batch_config=BatchConfig(_env_int("BATCH_SIZE", 4)))
    elif mode != "baseline":
        raise RuntimeError(f"unknown MODE={mode}")

    limits = InputLimits(max_chars=_env_int("MAX_CHARS", 20_000),
                         max_lines=_env_int("MAX_LINES", 2_000))

    async def work(job):
        payload = await store.get_submission(job.submission_id) or {}
        text = f"{payload.get('text', '')}\n{payload.get('code', '')}".strip()
        if model is None:
            return {"analyzer_id": "local_baseline", "requested_analyzer_id": job.analyzer_id,
                    "fallback_used": False, "review_required": False, "processing_error": None,
                    "baseline_output": await baseline.analyze(job), "model_output": None}
        analyzer = ResilientAnalyzer(model, baseline.analyze, limits=limits, text_of=lambda _: text)
        return await analyzer.analyze(job)

    executor = JobExecutor(
        store, work,
        concurrency_limit=_env_int("CONCURRENCY", 4),
        queue_limit=_env_int("QUEUE_LIMIT", 100),
        default_timeout=_env_float("TIMEOUT", 30.0),
        retry_policy=RetryPolicy(
            max_attempts=_env_int("MAX_ATTEMPTS", 3),
            base_delay=_env_float("BASE_DELAY", 0.1),
            max_delay=_env_float("MAX_DELAY", 5.0),
            jitter=os.getenv("JITTER", "full")),
        observer=observer)

    teachers = json.loads(os.getenv("TEACHERS", '{"t1": ["a1"]}'))
    return create_app(store, executor, {k: set(v) for k, v in teachers.items()})


app = build_app()