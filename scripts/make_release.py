import hashlib
import json
import platform
import sys
from importlib import metadata
from pathlib import Path

SEED = 42
PROMPT_VERSION = "rubric-v1"
ARTIFACTS = ["data/rubric.json", "configs/similarity_v1.json", "configs/similarity_v2.json",
             "data/lab2_entries.jsonl", "data/lab2_pairs.jsonl"]
DEPS = ["fastapi", "uvicorn", "pydantic", "httpx", "pytest", "mlflow"]


def sha256(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def main() -> None:
    from school.llm.service import PREAMBLE
    manifest = {
        "release_id": "lab4-release-1",
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "mode_offline_default": "stub",
        "seed": SEED,
        "prompt_version": PROMPT_VERSION,
        "prompt_sha256": hashlib.sha256(PREAMBLE.encode()).hexdigest(),
        "dependencies": {d: (metadata.version(d) if _has(d) else "absent") for d in DEPS},
        "artifacts": {a: sha256(Path(a)) for a in ARTIFACTS},
        "eval_set": {"entries": "data/lab2_entries.jsonl", "pairs": "data/lab2_pairs.jsonl", "seed": SEED},
        "limits": {"concurrency": 4, "queue": 100, "timeout_s": 30,
                   "max_attempts": 3, "max_chars": 20000},
    }
    Path("release").mkdir(exist_ok=True)
    Path("release/manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                             encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


def _has(dist: str) -> bool:
    try:
        metadata.version(dist)
        return True
    except metadata.PackageNotFoundError:
        return False


if __name__ == "__main__":
    main()