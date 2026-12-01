Read-only recheck (same rules as before: modify nothing, write only under /tmp, no ssh / sbatch / gcloud / git / GPU; Python via `/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -I -B`).

Your earlier review is /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5_trace/codex_read/final.md (VERDICT: ISSUES, 6 points). Changes made since:
- Point 1: a blank-ended trace episode's row navrun metrics (NE, OSR, TL, SR, SPL, nDTW, min_dist_to_goal_m) now use the path and goal distances up to the last valid state (the position where the blank frame was rendered is excluded), so the calibration curve's no-STOP outcome no longer sees that endpoint.
- Point 6: the merge applies the 5-episode cap over all shards.
- Points 2, 3, 5 in the wrapper read-out: reference blocked share falls back to the row collision counts (labelled); any traced step without p_stop or remaining-distance prediction gives `INVALID INPUT` and no verdict; criteria on an incomplete population are labelled `(partial n/84, no decision)`.
- Point 4 (the launcher's printed `[summary]` line omits the count): not changed (it would be a third change to the code tar); summary.json, eval_summary.json and eval_meta.json carry the count and the read-out prints it.

Files: new diff /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5_trace/nav_v5t2_vs_v5b.diff (patched tree build/new/, unpatched build/orig/ under the same directory); read-out /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5_trace/readout_v5t.py; tests stage/nav_v5_trace/tests/ (two new merge cases, row-metric checks), the rerun's check log /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_v5_trace/tests_v5t2/check.log; read-out self-tests logs/nav_v5_trace/readout_selftest/.

Question: are points 1, 2, 3, 5, 6 fixed without new defects, and do the two code changes now alter any episode's trace or score other than as the ruling states? End with `VERDICT: OK` or `VERDICT: ISSUES` and a numbered list. Be brief.
