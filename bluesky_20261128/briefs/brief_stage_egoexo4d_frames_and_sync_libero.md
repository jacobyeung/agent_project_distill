# Lane: `spatial_v2_v11/stage_egoexo4d_frames_and_sync_libero` — Persist Volatile 235 MiB Ego-Exo4D Frames to GCS & Update Reconciled LIBERO Numbers

## Exact Tasks
1. **Archive & upload volatile Ego-Exo4D held-out frames (`235 MiB`) from `trinity-1-3:/dev/shm/jjyeung_t2_heldout_work/frames/` to GCS:**
   - In ONE batched SSH to `trinity-1-3.ib` (or `trinity-1-3`), also run a 1-line check `ls -d /scratch/jjyeung/lv_pt_1122 /scratch/jjyeung/lv_build_1122 2>/dev/null || true` AND stream `tar -cf - -C /dev/shm/jjyeung_t2_heldout_work frames` over `.ib` straight to `trinity-2-18:/scratch/jjyeung/stage3_eval_assets/egoexo4d_2ab_frames.tar` (zero NFS IO!).
   - Verify the tar holds `6,119` `.jpg` + `64` `calib.json` (or exact counts matching `/scratch/jjyeung/stage3_eval_assets/egoexo4d_2ab.jsonl` `media.frames` — run a quick Python check verifying 100% of `media.frames` paths in `egoexo4d_2ab.jsonl` exist inside `egoexo4d_2ab_frames.tar`!).
   - Compute `sha256sum` -> `egoexo4d_2ab_frames.tar.sha256`.
   - Upload BOTH `egoexo4d_2ab_frames.tar` and `egoexo4d_2ab_frames.tar.sha256` to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/media/` using `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh` (throttled `<= 7 MB/s` or `pv -L 7m` if piped; `gcloud storage cp` with `-o 'Storage:parallel_composite_upload_threshold=0'` or single-stream upload — 235 MiB takes ~35 s!). Verify remote byte size matches local.
2. **Update `/data2/jjyeung/agent_project_data/distill_design/SPATIAL_V2_FINDINGS_AND_WINNERS.md` with reconciled Orchard per-episode LIBERO counts:**
   - Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_remaining_3bench_and_libero_audit.md` lines 1–15.
   - Check `SPATIAL_V2_FINDINGS_AND_WINNERS.md` (`rg -n "13.2|876|749|626|LIBERO"`).
   - Replace any stale `-13.2 pp` / `85.0% / 71.8%` citation with the exact verified Orchard per-episode counts:
     - `LIBERO-Spatial` (`n=500`): `B0` `436/500 (87.20%)` vs `B1` `425/500 (85.00%)` (`-2.20 pp`, McNemar `p=0.272`).
     - `LIBERO-Plus +Cam` (`n=376`): `B0` `313/376 (83.24%)` vs `B1` `201/376 (53.46%)` (`-29.79 pp`, McNemar `p=8.7e-21`, discordant `134 vs 22`).
     - Pooled (`n=876`): `B0` `749/876 (85.50%)` vs `B1` `626/876 (71.46%)` (**`-14.04 pp`**, discordant **`181 vs 58`**, McNemar exact **`p=6.6e-16`**).
   - Follow `.claude/skills/no-archaeology/SKILL.md` (replace stale text cleanly, do NOT narrate revision history).
3. Write a concise 10-line summary receipt to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_egoexo4d_frames_and_libero_sync.md` and report back in `<= 10` lines.

## Hard Constraints
- **DO NOT touch any `.py` or `.sh` code files.**
- **ZERO file deletions (`rm`, `rmdir`, `unlink`, etc.), ZERO Git commands, ZERO Orchard/Slurm submissions, ZERO SSH to `trinity-0-13` or `trinity-3-30`.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
