# Lane: `spatial_v2_v11/inv_orchard_recovery` — Read-Only Orchard Recovery & Self-Contained GCS Inventory (ZERO Orchard Touches)

## Context
Orchard `/project/community/jjyeung/` suffered an active deletion sweep on `2026-11-30 09:00–09:08 EST` (`gcloud/`, `45e92888780e/envs/{e_sv,e_lb}`, `cache/hf/hub/models--Qwen--Qwen3.5-9B`, `vla_libero`, etc. vanished). All Orchard SSH/submissions are PAUSED awaiting user guidance (`SAVED_USER_QUESTIONS.md#L341`).
Prepare a complete, exact, byte-accounted **Read-Only Inventory & Recovery Blueprint** using ONLY local Trinity `/scratch` + GCS metadata (`gcloud_orchard.sh`) so that the instant the user approves, we can restore Orchard cleanly and minimize/eliminate future `/project/community` fragility!

## Exact Read-Only Checks
1. **Audit every `/project/community` reference across our entire repo** (`/scratch/jjyeung/repo_distill_push/`):
   - Inspect `spatial_v2/orchard_submit_gcs.sh`, all `spatial_v2/orchard_*.sh`, all `work_vla_libero_s2/orchard_*.sh`, all `work_nav_e2e_vla/orchard_*.sh`, and any other scripts referencing `/project/community`, `/project/`, `e_sv`, `e_lb`, `gcloud`, `Qwen3.5-9B`, `m544`, `DA3`, `libero`, `cache/hf`.
   - Group every dependency by stage: (a) Submission wrapper (`orchard_submit_gcs.sh`), (b) Stage-2 train, (c) Stage-3 train, (d) 6-Bench QA Eval, (e) Stage-4a LIBERO Train + Eval, (f) Stage-4b R2R-CE Train + Eval.
2. **Inventory GCS `gs://cmu-gpucloud-jjyeung/` (metadata only — bounded top-2-level `storage ls -l` via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`):**
   - List top-level prefixes and immediate children under:
     - `gs://cmu-gpucloud-jjyeung/`
     - `gs://cmu-gpucloud-jjyeung/spatial_v2/`
     - `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/`
     - `gs://cmu-gpucloud-jjyeung/vla_libero/`
     - `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/`
     - `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/`
     - `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval_assets/`
     - Any `models/`, `envs/`, `weights/`, `checkpoints/`, `eval_bench/` prefixes found at top level!
   - Confirm exact sizes & existence of: base weights (`Qwen3.5-9B`, `m544`, `DA3`?), Stage-2/3 data tars, 6-bench QA eval tars, LIBERO dataset/code/env tars, R2R-CE data/eval/Habitat/Mesa tars, and our completed `N0`/`N1` bundles.
3. **Inventory local `trinity-2-18:/scratch/jjyeung/` (exact `-maxdepth 2` only — ZERO `/home` or `/data*` scans!):**
   - Check `/scratch/jjyeung/gcloud_cfg_orchard/` (confirm active account & credentials intact), and check what top-level directories exist directly in `/scratch/jjyeung/` (`ls -la /scratch/jjyeung` only — NO recursive `du`!).
   - Check `spatial_v2/` and `work_vla_libero_s2/` and `work_nav_e2e_vla/` scripts to find exact `requirements.txt` / `pip freeze` / `conda` / env-build scripts for `e_sv` and `e_lb` if any exist in the repo or `bluesky_20261128/`!
4. **Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/orchard_recovery_inventory.md` containing:**
   - **Table 1 — Every `/project/community` dependency across all 8 job types** (exact path, which scripts read it, size estimate, whether an intact copy ALREADY exists in GCS / HF / Trinity `/scratch`).
   - **Table 2 — What Survived on GCS** (exact URIs & sizes of every dataset, code tar, env tar, and completed baseline checkpoint).
   - **Table 3 — Two Clean Recovery Options for User Decision:**
     - **Option A (Fastest Restoration to `/project/community` or new persistent dir):** Exact step-by-step restore commands & sizes (`gcloud` config `<1 MB`, rebuild `e_sv` + `e_lb` on Orchard directly from PyPI/wheels in `~15 min`, pull `Qwen3.5-9B` + `DA3` directly on Orchard from HF into `/tmp` or persistent cache, `m544` from GCS if stored there — zero Trinity NFS IO!).
     - **Option B (Zero-`/project/community` GCS-Self-Contained Mode):** Keep ONLY tiny `gcloud` auth (`<1 MB`) in Orchard `$HOME` (or new Orchard persistent path), stage relocatable `e_sv.tar.zst` + `e_lb.tar.zst` + `Qwen3.5-9B` + `DA3` + `LIBERO` in `gs://cmu-gpucloud-jjyeung/orchard_runtime/` (built directly on an Orchard compute node and pushed Orchard->GCS so ZERO Trinity outbound bandwidth!), and patch `orchard_submit_gcs.sh` + launchers so jobs pull everything straight from GCS to node-local `/tmp`!
   - **Exact Risk / Missing-Piece Checklist:** Explicitly call out any asset that is NOT on GCS and NOT on public HF (e.g., `m544` weights, LIBERO `vla_libero` custom files, etc.) and where its surviving copy lives!

## Hard Constraints
- **DO NOT SSH to Orchard or run ANY Orchard command!**
- **DO NOT scan `/home` or `/data*`** (NO `find`, `du`, `ls -R`, `grep -r` over NFS!). Only inspect `/scratch/jjyeung/repo_distill_push/`, `/scratch/jjyeung/orch_home_distill/`, top-level `ls -la /scratch/jjyeung`, and GCS via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
- **ZERO edits to code, ZERO uploads, ZERO downloads, ZERO deletions, ZERO Git.**
- Return a concise `<= 15`-line summary when done.
