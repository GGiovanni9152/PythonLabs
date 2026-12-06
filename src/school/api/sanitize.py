from typing import Any

_SECRET = ("api_key", "apikey", "token", "secret", "password", "authorization", "base_url")


def sanitize(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: ("[REDACTED]" if any(s in k.lower() for s in _SECRET) else sanitize(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [sanitize(x) for x in obj]
    return obj