from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from school.ai.limits import InputLimits
from school.jobs.model_adapter import ModelError, ModelErrorCode


@dataclass(frozen=True, slots=True)
class ProcessingError:
    code: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


def _evidence_ok(criteria: list[dict], line_count: int) -> bool:
    for c in criteria:
        for ln in c.get("evidence", []):
            if not isinstance(ln, int) or not (1 <= ln <= line_count):
                return False
    return True


class ResilientAnalyzer:
    def __init__(self, model, baseline: Callable[[Any], Awaitable[dict]],
                 *, model_id: str = "model_stub", baseline_id: str = "local_baseline",
                 limits: InputLimits | None = None, text_of: Callable[[Any], str] | None = None) -> None:
        self._model, self._baseline = model, baseline
        self._model_id, self._baseline_id = model_id, baseline_id
        self._limits = limits or InputLimits()
        self._text_of = text_of or (lambda job: "")

    def _pack(self, *, analyzer_id: str, requested: str, fallback: bool,
              review: bool, error: ProcessingError | None,
              baseline_out: dict | None, model_out: Any | None) -> dict:
        return {
            "analyzer_id": analyzer_id,
            "requested_analyzer_id": requested,
            "fallback_used": fallback,
            "review_required": review,
            "processing_error": error.as_dict() if error else None,
            "baseline_output": baseline_out,
            "model_output": model_out,
        }

    async def analyze(self, job) -> dict:
        requested = job.analyzer_id
        text = self._text_of(job)

        bad = self._limits.violation(text)
        if bad:
            return self._pack(analyzer_id=self._baseline_id, requested=requested,
                              fallback=True, review=True,
                              error=ProcessingError("input_too_large", bad),
                              baseline_out=await self._baseline(job), model_out=None)

        try:
            raw = await self._model.infer([{"submission_id": job.submission_id, "text": text}])
        except (ConnectionError, OSError) as e:
            return self._pack(analyzer_id=self._baseline_id, requested=requested,
                              fallback=True, review=True,
                              error=ProcessingError("model_unavailable", str(e)),
                              baseline_out=await self._baseline(job), model_out=None)
        except TimeoutError as e:
            return self._pack(analyzer_id=self._baseline_id, requested=requested,
                              fallback=True, review=True,
                              error=ProcessingError("model_timeout", str(e)),
                              baseline_out=await self._baseline(job), model_out=None)
        except ModelError as e:
            return self._pack(analyzer_id=self._baseline_id, requested=requested,
                              fallback=True, review=True,
                              error=ProcessingError(e.code.value, str(e)),
                              baseline_out=await self._baseline(job), model_out=None)

        if not raw:
            return self._pack(analyzer_id=self._baseline_id, requested=requested,
                              fallback=True, review=True,
                              error=ProcessingError("model_invalid_response", "empty model output"),
                              baseline_out=await self._baseline(job), model_out=None)

        item = raw[0]
        if isinstance(item, str):
            try:
                item = json.loads(item)
            except json.JSONDecodeError as e:
                return self._pack(analyzer_id=self._baseline_id, requested=requested,
                                  fallback=True, review=True,
                                  error=ProcessingError("model_invalid_json", str(e)),
                                  baseline_out=await self._baseline(job), model_out=None)
        if not isinstance(item, dict):
            return self._pack(analyzer_id=self._baseline_id, requested=requested,
                              fallback=True, review=True,
                              error=ProcessingError("model_invalid_response",
                                                    "model output is not an object"),
                              baseline_out=await self._baseline(job), model_out=None)

        criteria = item.get("criteria", [])
        if criteria and not _evidence_ok(criteria, text.count("\n") + 1):
            return self._pack(analyzer_id=self._baseline_id, requested=requested,
                              fallback=True, review=True,
                              error=ProcessingError("bad_evidence",
                                                    "evidence references non-existent lines"),
                              baseline_out=await self._baseline(job), model_out=None)

        return self._pack(analyzer_id=self._model_id, requested=requested,
                          fallback=False, review=False, error=None,
                          baseline_out=None, model_out=item)