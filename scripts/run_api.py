import os
from pathlib import Path

import uvicorn

from school.api.app import create_app
from school.api.work import make_api_work
from school.jobs.adapters import SlowAdapter
from school.jobs.executor import JobExecutor
from school.jobs.model_adapter import BatchConfig, GuardedModelAdapter, StubModelAdapter
from school.jobs.storage import SqliteStore


def build_app():
    db = os.getenv("LAB3_DB", "data/lab3.sqlite")
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    store = SqliteStore(db) 

    baseline = SlowAdapter(delay=1.0) 
    guarded = GuardedModelAdapter(
        StubModelAdapter(), concurrency_limit=2, timeout=5.0, batch_config=BatchConfig(8))
    work = make_api_work(baseline, guarded, mode=os.getenv("LAB3_MODE", "baseline"))

    ex = JobExecutor(store, work, concurrency_limit=4, queue_limit=100, default_timeout=30.0)
    return create_app(store, ex, teacher_assignments={"t1": {"a1"}})


app = build_app()

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)