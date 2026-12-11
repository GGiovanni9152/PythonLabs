import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    with_mlflow = "--mlflow" in sys.argv
    Path("data/release").mkdir(parents=True, exist_ok=True)
    Path("out/mlflow").mkdir(parents=True, exist_ok=True)

    api_env = dict(os.environ,
                   LAB4_DB="data/release/api.sqlite",
                   LAB4_MODE=os.getenv("MODE", "stub"),
                   LAB4_TEACHERS='{"t1": ["a1"]}',
                   MLFLOW_TRACKING_URI="http://127.0.0.1:5000" if with_mlflow else "")
    procs = []
    if with_mlflow:
        ml_env = dict(os.environ, MLFLOW_BACKEND_STORE_URI="sqlite:///out/mlflow/mlflow.db")
        procs.append(subprocess.Popen(
            [sys.executable, "-m", "mlflow", "server", "--host", "127.0.0.1", "--port", "5000",
             "--backend-store-uri", "sqlite:///out/mlflow/mlflow.db",
             "--default-artifact-root", "out/mlflow/artifacts"], env=ml_env, cwd=ROOT))
        time.sleep(3)

    procs.append(subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "school.api.asgi:app",
         "--host", "127.0.0.1", "--port", "8000"], env=api_env, cwd=ROOT))

    print("API: http://127.0.0.1:8000  MLflow:", "http://127.0.0.1:5000" if with_mlflow else "выключен")
    try:
        procs[-1].wait()
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            p.wait(timeout=10)


if __name__ == "__main__":
    main()