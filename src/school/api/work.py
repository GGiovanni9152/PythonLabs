from school.ai.fallback import ResilientAnalyzer
from school.jobs.model_adapter import ModelUnavailableError


def make_api_work(baseline, model_guarded=None, mode="baseline", limits=None, text_of=None):
    if mode != "model" or model_guarded is None:
        async def work(job):
            return {"analyzer_id": "local_baseline", "requested_analyzer_id": job.analyzer_id,
                    "fallback_used": False, "review_required": False,
                    "processing_error": None, "baseline_output": await baseline.analyze(job)}
        return work
    resilient = ResilientAnalyzer(model_guarded, baseline.analyze,
                                  limits=limits, text_of=text_of)
    return resilient.analyze