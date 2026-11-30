# Lane: `spatial_v2_v11/orchard_nav_n1_watch_finish` — Resume Monitoring `N1` (`JOB 177539`, `2,500` Steps) Through Completion & Write Receipt

## Context
Official Stage-4b `N1` (`m544`, `2,500` steps, `SEED=17`) is currently RUNNING smoothly on Orchard `4× H100` (`orchard-community-1`, **`JOB 177539`**) at step `~1,488/2,500` (`loss 0.349`, flat `35.5 GiB` VRAM, flat `183 GiB` RSS, `ETA ~03:05–03:15 EST` / `08:05–08:15Z`). The prior launcher lane exited when its background poller hit the 2-hour limit (~`1h25m` remain, well inside a fresh 2-hour shell window).

## Exact Procedure
1. **Do NOT submit any new job!** Resume polling **`JOB 177539`** on a 5-minute cadence using the existing poller script:
   `/scratch/jjyeung/orch_home_distill/bluesky_20261128/scripts/poll_n1.sh 300 999999`
   (Inspect it briefly first if needed to confirm it appends cleanly to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n1_full2500/poll.log` and exits immediately on terminal state or any error marker.)
   - **STOP IMMEDIATELY ON FAILURE (ZERO automatic retries!):** Pull full GCS live logs (`gs://cmu-gpucloud-jjyeung/orchard_live_logs/nav_e2e_N1_10pct_s17_k2500/job_177539.{out,err}`) + `sacct`, diagnose exact root cause, write failure receipt, and stop.
2. **Verify All Acceptance Checks on `COMPLETED 0:0`:**
   - Download `run_summary.json`, `metrics.jsonl`, `TRAIN_COMPLETE` (and `final_bundle/nav_policy_config.json`) from `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N1_10pct_s17_k2500/` into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n1_full2500/` via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
   - Confirm via `gcloud_orchard.sh storage ls -l gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N1_10pct_s17_k2500/final_bundle/` that `policy_weights.safetensors` (`~18.8 GB`, sha256/md5 recorded) and `nav_policy_config.json` are present, plus `TRAIN_COMPLETE`.
   - Check final GCS live logs (`job_177539.{out,err}`) for `72/72` FP32 GDN, `59,111` samples / `56` scenes (`5/5` `EXCLUDE_SCENES`), `proprio_mode=none`, `1/3/2/2` quota, `recovery_mix_frac=0.18`, `nonfinite_steps=0`, cold-reload parity (`passed=true`, `max_abs_diff`), and zero `/project` or `/home` writes.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_nav_n1_full2500.md` matching the detail of `receipt_orchard_nav_n0_full2500.md` (include side-by-side comparison vs `N0` training curves/window confusion/cold-reload parity).
   - Clean up ALL background shells before returning and report back in `<= 15` lines.

## Hard Constraints
- **DO NOT submit any Slurm job, DO NOT touch `174491` or `174492`, DO NOT launch Stage-2.**
- **ZERO automatic retries, ZERO writes to `/project` or `/home`, ZERO code edits, ZERO deletions, ZERO Git.**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.**
