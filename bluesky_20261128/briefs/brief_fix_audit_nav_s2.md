# Lane: `spatial_v2_v11/fix_audit_nav_s2` — Remediate Remaining Stage-4b Nav Bridge P1 Findings from Astra-6.2 Audit

## Source Audit
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit_spatial_v2_v11_codex.md` line 36 (`work_nav_e2e_vla/spatial_v2_nav_bridge.py` & `train_nav_vla.py`) and line 23 (`forward_unified` `allow_full_prompt_slots=False` default).

## Scope (ONLY `work_nav_e2e_vla/` — NEVER edit `spatial_v2/` or `work_vla_libero_s2/`!)

## Exact Required Fixes
1. **Refuse fresh random nav head on eval (`spatial_v2_nav_bridge.py:200-216,948-981`, `eval_nav_closed_loop.py`):**
   - When loading a checkpoint for evaluation (`eval_nav_closed_loop.py` / `load_for_eval`), require a trained nav head (`nav_head_trained=True` / non-missing `nav_head.*` keys in the bundle/checkpoint) and **FAIL CLOSED** if someone passes an untrained QA-only bundle (unless an explicit unit-test-only flag `allow_untrained_nav_head=True` is passed).
2. **Fixed training history length across ranks (`spatial_v2_nav_bridge.py:727-735`):**
   - Eliminate rank-local trimming that changes history tensor length across FSDP2 ranks; pad/bucket to fixed configured `history_len` (`8` frames for `4g+4r`) with an explicit attention/valid mask so all ranks execute identical collective shapes!
3. **Numerical pre/post-export parity check (`train_nav_vla.py:912-944`, `spatial_v2_nav_bridge.py`):**
   - Upgrade the FSDP2 `--verify-cold-reload` check for `spatial_v2` so it captures pre-export logits on a fixed deterministic input before export and asserts exact numerical parity (`max_abs_diff < 1e-5`, not just `torch.isfinite`) after cold-reloading the exported bundle!
4. **Explicit `allow_full_prompt_slots=True` for verified prompt-only navigation calls (`spatial_v2_nav_bridge.py`):**
   - Pass explicit `allow_full_prompt_slots=True` ONLY where `spatial_v2_nav_bridge.py` passes verified instruction-only prompts (zero gold action/answer tokens!) into `forward_unified`, matching the new fail-closed `allow_full_prompt_slots=False` default in `spatial_v2/stage2_model.py`.
5. **Default leak-free `EXCLUDE_SCENES` in `work_nav_e2e_vla/orchard_nav_s2_launch.sh`:**
   - Default `EXCLUDE_SCENES="${EXCLUDE_SCENES:-1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F}"` (matching `orchard_train_nav_vla.sh`!), and pass `--exclude-scenes "$EXCLUDE_SCENES"` when non-empty and `!= NONE`.
   - Preserve frozen base Qwen ViT if `--freeze-qwen-vision` is passed (do not let `trainable_scope=full` silently re-enable frozen base vision params when `--freeze-qwen-vision` is active!).
6. **Tests & Verification:**
   - Update `work_nav_e2e_vla/test_nav_s2_bridge.py` to test ALL fixes above (refusal on untrained QA bundle at eval, fixed-shape history buckets under 2-rank FSDP2, pre/post-export numerical parity, frozen-vision preservation).
   - Sync ONLY modified files in `work_nav_e2e_vla/` to `trinity-2-28.ib` via `.ib` tar pipe.
   - Run ALL nav tests (`test_nav_s2_bridge.py`, `test_nav_qwen35_fsdp2.py`, `test_nav_e2e.py`) on `trinity-2-28.ib` (`CUDA_VISIBLE_DEVICES=""`) using `/scratch/jjyeung/envs/p1cpu/bin/python -B -m pytest -q` until 100% PASS.
   - Run `bash -n /scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/orchard_nav_s2_launch.sh` and `orchard_train_nav_vla.sh`.
   - Report back in <= 12 lines.

## Hard Constraints
- NEVER edit `spatial_v2/` or `work_vla_libero_s2/`.
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands.
- NEVER touch GPUs on `trinity-2-28`.
