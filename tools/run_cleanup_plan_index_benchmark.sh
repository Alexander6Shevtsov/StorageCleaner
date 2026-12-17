#!/usr/bin/env bash
set -euo pipefail

python_executable="${1:?Supply the Python executable}"
results="$RUNNER_TEMP/cleanup-plan-index.jsonl"
: > "$results"
for count in 100000 500000; do
  for profile in sparse onegroup dense; do
    if [[ "$count" == 500000 && "$profile" == dense ]]; then
      continue
    fi
    for trial in 1 2 3; do
      for method in full selected; do
        "$python_executable" -B -m tools.cleanup_plan_index_benchmark \
          --count "$count" --profile "$profile" --method "$method" | tee -a "$results"
      done
    done
  done
done
"$python_executable" -B - "$results" <<'PY'
import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median

groups = defaultdict(list)
for line in Path(sys.argv[1]).read_text().splitlines():
    result = json.loads(line)
    groups[result["count"], result["profile"], result["method"]].append(result)
if len(groups) != 10 or any(len(samples) != 3 for samples in groups.values()):
    raise SystemExit("Incomplete benchmark matrix")
for (count, profile, method), samples in sorted(groups.items()):
    print(json.dumps({
        "count": count, "profile": profile, "method": method,
        "samples": len(samples),
        "median_seconds": median(sample["seconds"] for sample in samples),
        "median_peak_rss_mib": median(sample["peak_rss_mib"] for sample in samples),
        "median_additional_peak_rss_mib": median(
            sample["additional_peak_rss_mib"] for sample in samples
        ),
    }))
PY
echo "Synthetic project-model benchmarks only; no binary artifacts uploaded."
