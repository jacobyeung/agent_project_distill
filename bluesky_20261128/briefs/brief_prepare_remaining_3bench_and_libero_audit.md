# Lane: `spatial_v2_v11/prepare_remaining_3bench_and_libero_audit` — Settle LIBERO `-13.2` vs `-14.04` & Stage Remaining 3/7 Eval Manifests (`resti_clean`, `hd_epic`, `egoexo4d_2ab`)

## Goal
Close the LIBERO `B0`/`B1` discrepancy from Orchard logs and normalize+stage the remaining 3/7 Spatial QA benchmark manifests (`resti_clean`, `hd_epic`, `egoexo4d_2ab`) into `/scratch/jjyeung/stage3_eval_assets/` and `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/manifests/` without touching `spatial_v2/` code or running any Orchard job.

## Exact Tasks
1. **Settle LIBERO `B0` (`176727`) vs `B1` (`176717`) `-13.2 pp` vs `-14.04 pp` (1 read-only Orchard SSH):**
   - Use `/scratch/jjyeung/orch_home_distill/bluesky_20261128/.orch_ssh.sh` (or the standard Orchard SSH config) for ONE read-only batched command checking `/project/community/jjyeung/45e92888780e/` and any saved logs/results for `176717` and `176727` (`compare_arms.py` output, per-task breakdowns, discordant counts, McNemar p-value).
   - **ZERO writes on Orchard** (`/project/community` and `/home` are 100% full!).
   - Record exact explanation of `-13.2 pp` vs `-14.04 pp` (`749/876` vs `626/876`) in the receipt.
2. **Build & stage `resti_clean.jsonl` + `resti_lineage_exclusions.json`:**
   - Read `spatial_v2/eval_7bench_qa.py` to match its exact expected JSONL schema AND its exact expected `lineage_exclusions` JSON schema (`eval_7bench_qa.py` fails closed on `resti_clean` without a valid lineage exclusion manifest — match its exact parser!).
   - Inspect `trinity-2-18:/scratch/jjyeung/stage3_eval_assets/raw_2_23/KEY_resti1782.json` and `/data2/jjyeung/agent_project_data/external_benchmarks/sti_bench/qa.parquet`.
   - Build an exact, auditable `resti_lineage_exclusions.json` by checking every ReSTI scene/video ID against ALL Stage-2/3 training scenes (`trinity-2-28.ib:/scratch/jjyeung/orch_n30/nvkey1/work/excl/K1_SPLIT.json`, `benchmark_scene_exclusions.json`, `trinity-2-28.ib:/scratch/jjyeung/stage2_gcs_pack/` manifests, and `spatial_v2/manifests/`).
   - Write `/scratch/jjyeung/stage3_eval_assets/resti_clean.jsonl` and `/scratch/jjyeung/stage3_eval_assets/resti_lineage_exclusions.json`, verify `eval_7bench_qa.py` loads them cleanly in CPU dry-run, and upload both + `.sha256` to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/manifests/` via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
3. **Build & stage `hd_epic.jsonl` (`152` registered Qs):**
   - Copy ONLY the two small JSONL files (`hdepic_fl_152.jsonl` + `KEYS_p9_fl.jsonl`, `< 1 MB`) from `trinity-2-28.ib` to `/scratch/jjyeung/stage3_eval_assets/raw_hdepic/`.
   - Join by `qid`, verify `152/152` exact gold match (5-way MCQ letter + text), write `/scratch/jjyeung/stage3_eval_assets/hd_epic.jsonl`, verify `eval_7bench_qa.py` loads it cleanly, and upload `hd_epic.jsonl` + `.sha256` to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/manifests/`.
   - Also check (via exact paths on `trinity-2-28.ib` / `/data2`, NO broad NFS scan) where the media frames/videos for the 12 HD-EPIC recordings live and their exact total byte size (do NOT upload media yet; just report path + exact size!).
4. **Build & stage `egoexo4d_2ab.jsonl` (`205` held-out Qs / `64` takes):**
   - Run ONE batched read-only SSH to `trinity-1-3.ib` (or `trinity-1-3`) inspecting `/scratch/jjyeung/ego_tracks/track2_v2_clean/` (`ls -la`, exact paths to `QUESTIONS_PUBLIC_V2.jsonl`, `KEYS_PRIVATE.jsonl`, and exact media/frames path + `du -sh` on that local `/scratch` or `/dev/shm` subdir only!).
   - Pull ONLY the small question/key JSONL files (`< 5 MB`) to `/scratch/jjyeung/stage3_eval_assets/raw_egoexo4d/`, join by `qid`, verify `205/205` gold match, write `/scratch/jjyeung/stage3_eval_assets/egoexo4d_2ab.jsonl`, verify `eval_7bench_qa.py` loads it cleanly, and upload `egoexo4d_2ab.jsonl` + `.sha256` to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/manifests/`.
   - Report the exact media size for Ego-Exo4D 205 held-out (6,119 frames vs raw videos) so the orchestrator can decide staging next.
5. **Write Receipt:**
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_remaining_3bench_and_libero_audit.md` with exact counts, SHA-256s, media sizes, and any remaining blockers. Report back in `<= 15` lines.

## Hard Constraints
- **DO NOT edit ANY files inside `spatial_v2/`, `work_vla_libero_s2/`, or `work_nav_e2e_vla/`** (another lane is concurrently editing `.sh` files and repacking code tarballs!). Write ONLY under `/scratch/jjyeung/stage3_eval_assets/` and the single report file `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_remaining_3bench_and_libero_audit.md`.
- **DO NOT SSH to `trinity-0-13`.**
- **NO broad NFS scans** (`find`, `du`, `ls -R`, `grep -r`, bare `rg` over `/home` or `/data*`).
- **NO media transfers > 10 MB** (JSONLs only; media staging is a separate step).
- **ZERO file deletions (`rm`, `rmdir`, `unlink`, etc.), ZERO Git commands, ZERO Orchard/Slurm job submissions.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
