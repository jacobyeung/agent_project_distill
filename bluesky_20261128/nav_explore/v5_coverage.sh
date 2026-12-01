#!/usr/bin/env bash
# Lane nav_explore_1201 (read only): summarise what the v5 on-policy collection covers, from its per-episode index
# records on GCS (no shard frames downloaded), for the comparison with policy-free DART data (plan rank 1).
# Writes logs/nav_explore/v5_coverage.txt. No deletion; reads only the other lane's published index files.
set -uo pipefail
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
L=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_explore
T=${L}/v5_coverage_idx; mkdir -p "${T}"
for s in 0 1 2; do
  (cd /tmp && timeout 120 ${G} storage cp "gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_v5/onpolicy_collect/nav5_collect_s${s}/onpolicy_shard/index.json" "${T}/s${s}.json" >/dev/null 2>&1) \
    || echo "slice ${s}: index not available yet"
done
/scratch/jjyeung/envs/planner_local_v1/bin/python -I -B - "${T}" <<'PY' | tee "${L}/v5_coverage.txt"
import json, sys
from pathlib import Path
recs = []
for p in sorted(Path(sys.argv[1]).glob("s*.json")):
    recs += json.loads(p.read_text())["episodes"]
if not recs:
    sys.exit("no v5 collection index yet")
tot = lambda k: sum(int(r.get(k) or 0) for r in recs)
n = tot("num_steps")
print(f"v5 on-policy collection: {len(recs)} episodes, {n} states, train states {tot('train_states')}")
for k in ("blocked_forward", "states_after_blocked_forward", "off_path_1m_states", "off_path_3m_states", "stop_target_states",
          "follower_stop_states", "follower_fail_states", "policy_forward", "policy_matches_follower"):
    print(f"  {k:30s} {tot(k):6d}  ({tot(k) / max(n, 1):.3f} of states)")
reached = sum(1 for r in recs if (r.get("min_geodesic_m") is not None and r["min_geodesic_m"] <= 1.0))
print(f"  episodes whose states come within 1 m of the goal: {reached}/{len(recs)}")
PY
