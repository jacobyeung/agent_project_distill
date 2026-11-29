# Independent Hostile Read-Only Audit: Stage-2 Host-RAM Fix (#27), Nav `transformers 5.3.0` Fix (#29), and Zero-`/project`-Write Orchard Launchers (#30)

## Role & Scope (Strictly Read-Only — Output Full Report to Stdout)
You are an independent hostile auditor (`gemini-4-carbon`) cross-checking three recent changes before production `4x H100` launches on Orchard (`torch==2.6.0+cu124`, `transformers==5.3.0`, `/project/community` 99% full).
Report ONLY verified P0 (will crash, corrupt weights/metrics, or break reproducibility) and P1 (material risk, race condition, or subtle defect) findings with exact `file:line` citations, plus an explicit PASS/CONDITIONAL/FAIL verdict per component. Do NOT propose redesigns or style nits.

## Exact Files to Audit
1. **Stage-2 Host-RAM OOM Fix (`#27`):**
   - `spatial_v2/train_stage2.py` (focus on staggered 4-rank student+DA3 load, `_malloc_trim(0)`, `forkserver` DataLoader workers, `del data_iter` epoch rollover, per-rank/child/cgroup RSS logging, `faulthandler`, periodic checkpointing if any, FSDP2 interactions).
   - `spatial_v2/tests/test_spatial_v2_v1.py` (check that the new host-RAM / `forkserver` tests actually exercise real behavior rather than trivial mocks).
2. **Zero-`/project`-Write Orchard Launchers + Submit Helper (`#30`):**
   - `spatial_v2/orchard_submit_gcs.sh` (check `sbatch --wrap` quoting, `nav_s2`/`train_nav` `--account=mt01` & `--gres=gpu:4` vs `--gpus-per-node=4`, `ORCH_MIRROR_PID` handoff & `EXIT`/`TERM`/`INT` traps, `base64` payload decoding, `ORCH_LOG_OUT`/`ORCH_LOG_ERR` path consistency when `SBATCH_EXTRA` overrides `-J`, `EXCLUDE_SCENES` comma preservation via `--export=ALL`, zero `/project` or `/home` writes).
   - `spatial_v2/orchard_stage2_launch.sh`
   - `spatial_v2/orchard_stage3_launch.sh`
   - `spatial_v2/orchard_eval_qa_launch.sh`
   - `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh`
   - `work_nav_e2e_vla/orchard_nav_s2_launch.sh`
   - `work_nav_e2e_vla/orchard_train_nav_vla.sh`
   Check EVERY launcher for:
   - Any remaining write to `/project` or `/home` (caches, logs, `gcloud`, `HF_HOME`, `TMPDIR`, `XDG_*`, `MPLCONFIGDIR`, `TORCH_HOME`, `TRITON_CACHE_DIR`).
   - Any `set -euo pipefail` trap/exit-code bugs in `orch_log_exit` or `kill "${ORCH_MIRROR_PID}"` (e.g., race with subshell exit, leaked child loop holding Slurm step open after job ends, `bash` `exec` inheriting open FDs).
   - Any conflict between `orchard_submit_gcs.sh` flags and the launcher's own env/defaults (e.g., `CODE_ROOT` already extracted by submit helper vs launcher re-downloading `GCS_CODE_TAR`, double extraction, wrong `PYTHONPATH`).
3. **Nav `transformers 5.3.0` Compat Fix (`#29`):**
   - `work_nav_e2e_vla/nav_policy.py` (check `_create_causal_mask_compat`, `_update_linear_attn_mask_compat`, decoder `cache_position` passing, tuple unwrapping, FP32 GDN preservation, `build_tiny_qwen35_config`).

## Output Format (Concise Markdown to Stdout)
- **Summary Verdict:** `[PASS | CONDITIONAL | FAIL]` per area (Stage-2 Host-RAM, Orchard Launchers/Submit Helper, Nav `5.3.0`).
- **P0 Findings:** exact `file:line`, failure mechanism, exact trigger condition.
- **P1 Findings:** exact `file:line`, failure mechanism, exact trigger condition.
- **Verified Clean Checks:** short bulleted checklist of checks that passed inspection.
