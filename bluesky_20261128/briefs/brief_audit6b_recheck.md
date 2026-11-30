# Read-Only Re-Audit #6b — Verify All 6 Neon Audit #6 Fixes (`work_nav_e2e_vla`, Checkpoint `#53`)

## Scope & Mode
You are running in `--read-only` mode (print your report directly to stdout; do NOT attempt to write files, edit code, run Git write commands, delete anything, or submit Slurm jobs).
Inspect `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/{orchard_eval_nav_launch.sh,eval_nav_closed_loop.py,test_nav_eval_orchard.py}` against the 6 findings in `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit6_orchard_nav_mesa_egl.md` and the remediation summary in `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_audit6_mesa_egl.md`.

## Checklist
1. **P0-1 (`HABITAT_GPU_MODE=mesa`):** Confirm explicit `mesa` runs `probe_mesa` with exact worker env parity (`PROBE_PP_PREFIX`, `MESA_JSON`, `LIBGL_ALWAYS_SOFTWARE=1`, `LP_NUM_THREADS`) and fails closed (`exit 4`) before bundle pull/worker launch.
2. **P0-2 (runtime blank-frame guard):** Confirm `evaluate_closed_loop` fails closed on `step == 0` blank frame (every episode including after scene reload) and `>= 3` consecutive blank step frames, counts 1–2 dark frames in `blank_frames_seen`, writes no `EVAL_COMPLETE`/meta on failure, and has no crash/regression on non-blank frames.
3. **P1-1 (renderer provenance + merge parity):** Confirm all 6 fields (`habitat_gpu_mode`, `libgl_always_software`, `egl_vendor_files`, `habitat_numba`, `lp_num_threads`, `blank_frames_seen`) are populated in `w{i}_meta.json`, `eval_meta.json`, `summary.json`, and `eval_summary.json`, and `MERGE_EQUAL_META_KEYS` rejects mixed-renderer shards.
4. **P1-2 (`LP_NUM_THREADS`):** Confirm bounded `[1, 8]` default in `mesa` mode (both `auto->mesa` and explicit `mesa`), explicit override respected, invalid `<= 0` rejected, and probe+workers match.
5. **P1-3 (relative/missing `MESA_*` paths):** Confirm `abs_path` before `cd "${WORK_ROOT}"` and fail-closed `exit 4` on missing explicit `MESA_EGL_VENDOR_JSON` or `MESA_LLVMPIPE_DIR`.
6. **P1-4 (`stage_shipped_mesa`):** Confirm `extract_zst_tar` is guarded (`|| exit 4`) even inside `if ... && probe_mesa`, and check whether the NotFound regex or any new regression creates a P0 or P1.

## Output Format (under 50 lines)
- Verdict: `PASS` / `PASS WITH P1s` / `FAIL — P0s FOUND`
- Per-item status table (`P0-1`, `P0-2`, `P1-1..P1-4`: CLOSED / OPEN + `file:line`).
- Any newly introduced verified P0 or P1 bugs ONLY (cite exact `file:line` and concrete failure mode; omit nitpicks).
