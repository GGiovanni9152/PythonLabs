from __future__ import annotations

import os
from typing import Any


class ProviderModelAdapter:
    adapter_id = "provider"

    def __init__(self, url: str, api_key: str, model: str, timeout: float) -> None:
        self._url, self._key, self._model, self._timeout = url, api_key, model, timeout

    async def infer(self, batch: list[dict[str, Any]]) -> list[dict[str, Any]]:
        import httpx
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.post(
                    self._url,
                    json={"model": self._model, "batch": batch},
                    headers={"Authorization": f"Bearer {self._key}"})
                resp.raise_for_status()
                return resp.json()["results"]
        except httpx.TimeoutException as e:
            raise TimeoutError("provider timeout") from e
        except httpx.HTTPError as e:
            raise ConnectionError("provider unavailable") from e


def build_provider_from_env() -> ProviderModelAdapter:
    url = os.getenv("PROVIDER_URL")
    key = os.getenv("PROVIDER_API_KEY")
    if not url or not key:
        raise RuntimeError("provider mode requires PROVIDER_URL and PROVIDER_API_KEY")
    return ProviderModelAdapter(url, key,
                                os.getenv("PROVIDER_MODEL", "default"),
                                float(os.getenv("MODEL_TIMEOUT", "15")))