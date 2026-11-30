# Read-Only Re-Audit #7b — Verify All 9 Audit #7 Fixes + SIGBUS/Mid-Run GCS Sync Hardening (`work_nav_e2e_vla`, Checkpoint `#60`)

## Scope & Mode
You are running in `--read-only` mode (print your report directly to stdout; do NOT attempt to write files, edit code, run Git write commands, delete anything, or submit Slurm jobs).
Start by reading the exact diffs under:
- `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_code_v4_audit7/diffs/`
- `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_code_v4_sigbus/diffs/`
plus `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit7_nav_v4_recipe.md`, `receipt_fix_audit7_nav_v4.md`, and `receipt_harden_nav_v4_sigbus_and_gcs_best.md`, then read targeted context lines in `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/` as needed.

## Checklist
1. Verify each of the 9 Audit #7 findings (`P0-1..P0-4`, `P1-1..P1-5`) is **CLOSED** with no regression (pay special attention to `factorized_smoothed_stop_bce` in `spatial_v2_nav_bridge.py`, `assert_trace_allowed` / `assert_trace_scenes_allowed`, `MERGE_EQUAL_READY_KEYS`, and `BEST_BUNDLE_READY.json` verification).
2. Audit the 3 new SIGBUS / mid-run GCS sync hardenings (`faulthandler`, `file_system` sharing + `NUM_WORKERS=0`, `--gcs-best-dst` mid-run upload):
   - Can rank-0 mid-run GCS sync (up to 300 s) cause an NCCL / FSDP2 barrier timeout or deadlock across ranks `1..3`?
   - Does the `WRITING` -> files/tokenizer -> `BEST_BUNDLE_READY.json` upload order prevent torn reads on GCS without using ANY delete/rm flag?
   - Does `train_nav_vla.py` or either launcher write anything outside `/tmp` or GCS?
   - Are there any new P0 or P1 bugs?

## Output Format (under 65 lines)
- Verdict: `PASS` / `PASS WITH P1s` / `FAIL — P0s FOUND`
- Compact table (`P0-1..P0-4`, `P1-1..P1-5`, `SIGBUS/GCS-sync`: CLOSED/OPEN + `file:line`).
- Any newly introduced verified P0 or P1 findings ONLY (exact `file:line` + concrete failure mode).
