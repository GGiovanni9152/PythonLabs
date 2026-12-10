import json
import sys

from school.jobs.observability import triage


def main(path: str) -> None:
    with open(path, encoding="utf-8") as f:
        events = [json.loads(line) for line in f if line.strip()]
    problems = triage(events)
    if not problems:
        print("проблемных заданий не найдено")
        return
    for p in problems:
        print(f"{p['job_id']}  status={p['status']}  reason={p['reason']}  "
              f"attempt={p.get('attempt_no')}  corr={p.get('correlation_id')}")


if __name__ == "__main__":
    main(sys.argv[1])