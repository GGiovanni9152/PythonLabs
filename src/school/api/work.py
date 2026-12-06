from school.jobs.model_adapter import ModelUnavailableError


def make_api_work(baseline, model_guarded=None, mode: str = "baseline",
                  fallback_on_unavailable: bool = True):
    async def work(job) -> dict:
        if mode == "model" and model_guarded is not None:
            try:
                res = await model_guarded.infer([{"submission_id": job.submission_id}])
                return {"source": "model", "model": res[0]}
            except ModelUnavailableError:
                if not fallback_on_unavailable:
                    raise
        return {"source": "baseline", "baseline": await baseline.analyze(job)}
    return work