# Lane: `spatial_v2_v11/audit_orchard_restore_draft` — Cross-Check Orchard Restore Kit Against All 8 Launchers (Trinity-Only, Read-Only)

## Context
Once the user confirms Orchard `/project/community` recovery (`SAVED_USER_QUESTIONS.md#L341`), we want `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/orchard_restore_draft/rebuild_orchard_envs.sh` to restore ALL dependencies cleanly in ONE shot with ZERO path/env-var/import mismatches across our 8 Orchard job types!

## Your Job (Read-Only Cross-Check — ZERO Orchard SSH, ZERO Repo Edits)
1. Read:
   - `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/orchard_restore_draft/rebuild_orchard_envs.sh`
   - `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/orchard_restore_draft/e_sv_requirements.txt`
   - `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/orchard_restore_draft/e_lb_requirements.txt`
   - `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh`
   - ALL Orchard launchers in `spatial_v2/orchard_*.sh`, `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh`, and `work_nav_e2e_vla/orchard_{train_nav_vla,nav_s2_launch,eval_nav_launch}.sh`.
2. Build an exact **Path & Env-Var Compatibility Matrix** verifying EVERY path each launcher reads from `/project/community/jjyeung/...`:
   - `gcloud` config path (`orchard_submit_gcs.sh` + all launchers)
   - `e_sv` path (`.../45e92888780e/envs/e_sv`) and `e_lb` path (`.../45e92888780e/envs/e_lb`)
   - `Qwen3.5-9B` HF snapshot path (exact layout: `cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a` vs `orch_qwen_stage/qwen35_9b_model` vs `HF_HOME`!) — CHECK if `rebuild_orchard_envs.sh` puts Qwen in the EXACT path every launcher expects!
   - Stage-4a LIBERO paths (`V/src/LIBERO-master`, `V/src/LIBERO-plus-main`, `V/data/lerobot/...`, `V/kit/subsets/d5_s0.json`, `V/kit/plus_camera_ids.json`, `V/cfg/{libero,plus}/config.yaml`, `st/gl`, `osmesa`, `EVAL_KIT_SHIMS=0`)!
   - Also check `rebuild_orchard_envs.sh` itself for bugs: missing `--break-system-packages` / `uv` flags, Python 3.10.22 availability in `uv`, PyTorch `cu124` + `cpu` index URLs, `transformers==5.3.0` + `torch==2.6.0` compatibility, `pack` tar paths & GCS upload rate/flags (`gcloud_orchard.sh` vs Orchard `gcloud`), and whether `rebuild_orchard_envs.sh` contains any `rm` commands or unsafe patterns!
3. Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit_orchard_restore_draft.md` with:
   - Verdict (`PASS` or `NEEDS_PATCH`),
   - Exact Compatibility Matrix across all 8 launchers,
   - Ranked list of concrete bugs/mismatches (`P0` / `P1` / `P2`) with exact file:line citations.

## Hard Constraints
- **Read-only on repo and draft** (only write the audit report `audit_orchard_restore_draft.md`).
- **DO NOT SSH to Orchard, DO NOT scan `/home` or `/data*`, ZERO deletions, ZERO Git.**
- Return a concise `<= 15`-line summary when done.
