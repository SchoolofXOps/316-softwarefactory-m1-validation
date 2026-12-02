"""analysis_report.py: one line per measurement of each AnalysisRun, and how long it took to decide.

Reads the JSON of `kubectl get analysisruns -o json` from a file or from standard input:
  k -n courseflow get analysisruns -o json | python deep-dive/m10/analysis_report.py
  python deep-dive/m10/analysis_report.py recorded-run/04-bad-change-aborted/analysisruns.json
Standard library only.
"""

import json
import sys
from datetime import datetime


def seconds(start, end):
    if not start or not end:
        return None
    parse = lambda t: datetime.fromisoformat(t.replace("Z", "+00:00"))  # noqa: E731
    return round((parse(end) - parse(start)).total_seconds())


def runs(data):
    if isinstance(data, dict) and "items" in data:
        return data["items"]
    return data if isinstance(data, list) else [data]


def main():
    text = open(sys.argv[1]).read() if len(sys.argv) > 1 else sys.stdin.read()
    for run in runs(json.loads(text)):
        name = run.get("metadata", {}).get("name") or run.get("name")
        status = run.get("status", run)
        started = status.get("startedAt")
        print(f"{name}: {status.get('phase')}")
        last = None
        for metric in status.get("metricResults", []):
            for number, m in enumerate(metric.get("measurements", []), 1):
                after = seconds(started, m.get("finishedAt"))
                print(
                    f"  {metric['name']} #{number}: {m.get('phase'):<12} "
                    f"value={m.get('value', '-'):<24}"
                    f" decided {after}s after the run started"
                )
                last = m.get("finishedAt")
            counts = {
                k: metric.get(k) or 0 for k in ("successful", "failed", "inconclusive", "error")
            }
            print(f"  counts: {counts}, measured {metric.get('count') or 0} time(s)")
        if last:
            print(f"  the run decided {seconds(started, last)}s after it started")


if __name__ == "__main__":
    main()
