import asyncio
from dataclasses import replace

from school.ai.fallback import ResilientAnalyzer
from school.ai.limits import InputLimits
from school.jobs.model_adapter import GuardedModelAdapter, InvalidModelAdapter, UnavailableModelAdapter, StubModelAdapter
from school.jobs.models import AnalysisJob


class JsonGarbageAdapter:
    adapter_id = "garbage"
    async def infer(self, batch):
        return ["{not json" for _ in batch]


class BadEvidenceAdapter:
    adapter_id = "bad_ev"
    async def infer(self, batch):
        return [{"criteria": [{"criterion_id": "func", "evidence": [999]}]} for _ in batch]

class NonObjectAdapter:
    adapter_id = "non_object"
    async def infer(self, batch):
        return ["[1, 2]"] * len(batch)

async def baseline(job):
    return {"score": 0.0, "source": "baseline"}


def make(text="line1\nline2"):
    j = AnalysisJob.create("s", "h", "model_stub", "c")
    return j, text


def run(inner, text="line1\nline2", limits=None):
    async def main():
        j, t = make(text)
        r = ResilientAnalyzer(inner, baseline, limits=limits, text_of=lambda job: t)
        return await r.analyze(j)
    return asyncio.run(main())


def test_unavailable_falls_back_and_is_labeled():
    out = run(UnavailableModelAdapter())
    assert out["fallback_used"] is True
    assert out["analyzer_id"] == "local_baseline" 
    assert out["requested_analyzer_id"] == "model_stub"
    assert out["review_required"] is True
    assert out["processing_error"]["code"] == "model_unavailable"
    assert out["model_output"] is None


def test_too_long_input():
    out = run(StubModelAdapter(), text="x" * 50, limits=InputLimits(max_chars=10))
    assert out["processing_error"]["code"] == "input_too_large"
    assert out["analyzer_id"] == "local_baseline" and out["review_required"] is True


def test_invalid_json():
    out = run(JsonGarbageAdapter())
    assert out["processing_error"]["code"] == "model_invalid_json"
    assert out["fallback_used"] is True and out["review_required"] is True


def test_bad_evidence():
    out = run(BadEvidenceAdapter())
    assert out["processing_error"]["code"] == "bad_evidence"
    assert out["review_required"] is True


def test_invalid_structure():
    out = run(NonObjectAdapter())
    assert out["processing_error"]["code"] == "model_invalid_response"
    assert out["fallback_used"] is True and out["review_required"] is True


def test_valid_model_not_marked_as_fallback():
    out = run(StubModelAdapter())
    assert out["analyzer_id"] == "model_stub"
    assert out["fallback_used"] is False and out["review_required"] is False
    assert out["processing_error"] is None