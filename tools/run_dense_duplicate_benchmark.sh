#!/bin/bash
set -euo pipefail
python="${1:?Pass the Python interpreter}"
export QT_QPA_PLATFORM=offscreen
results="$RUNNER_TEMP/dense-duplicates.jsonl"
: > "$results"
for count in 10000 50000 100000; do
  for profile in onegroup pairs; do
    if [[ "$count" == 100000 && "$profile" == pairs ]]; then
      continue
    fi
    for trial in 1 2 3; do
      "$python" -B -m tools.dense_duplicate_benchmark --count "$count" --profile "$profile" | tee -a "$results"
    done
  done
done
"$python" -B - "$results" <<'PY'
import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median

groups = defaultdict(list)
for line in Path(sys.argv[1]).read_text().splitlines():
    result = json.loads(line)
    if result.get("instrumented") is not False:
        raise SystemExit("Instrumented run cannot be included in timing medians")
    groups[result["count"], result["profile"]].append(result)
if len(groups) != 5 or any(len(samples) != 3 for samples in groups.values()):
    raise SystemExit("Incomplete dense benchmark matrix")
for (count, profile), samples in sorted(groups.items()):
    print(json.dumps({
        "count": count, "profile": profile, "samples": len(samples),
        "median_milliseconds": {
            key: median(sample["milliseconds"][key] for sample in samples)
            for key in samples[0]["milliseconds"]
        },
        "median_peak_rss_mib": median(
            max(sample["peak_rss_by_stage_mib"].values()) for sample in samples
        ),
    }, sort_keys=True))
PY
echo "Synthetic offscreen Qt benchmark; no file scan, Trash or binary artifact publication."

# Diagnostic profiles are separate from the 15 timing samples above.
for profile in onegroup pairs; do
  "$python" -B -m tools.dense_duplicate_benchmark --count 10000 --profile "$profile" --instrument
done
echo "Separate cProfile diagnostics completed; excluded from timing medians."
