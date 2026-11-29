# Receipt: Orchard eval_qa smoke (`vsti450,dsi`, `s3_v11_smoke10`). Job 177264 FAILED 1:0

## Outcome
- Submitted once at 2026-11-29T16:31:49Z: job `177264` (`a15_s3_evsmk`, `advanced`/`adv_4gpu_qos`, 4 GPU, 512G, 2 h) on `orchard-community-0`.
- `sacct`: `FAILED 1:0` after `00:05:06` (start 16:31:49Z, end 16:36:55Z). The run was not retried.
- `177264.batch`: MaxRSS 229,312,016 KiB (218.7 GiB of 512 GiB), MaxDiskWrite 57,966 MB, MaxDiskRead 275,214 MB, TotalCPU 18:21.
- GCS: nothing uploaded. `eval7/s3_smoke10_eval_vsti_dsi/` and `orchard_live_logs/s3_smoke10_eval_vsti_dsi/` are both empty, so no `merged_receipt.json`, `merged_tables.md` or `eval7_receipts_*.tar` exists. Acceptance checks 1–5 cannot pass.

## What the evidence shows
- Before submission: the GCS code tar `spatial_v2_code_s3_v11.tar.zst` (sha 9be97bc3…) is byte-identical to local `eval_7bench_qa.py`, `orchard_eval_qa_launch.sh`, `stage3_data.py`, `stage2_model.py` and `manifests/dsi_scene_to_relpath.json`. The dry run printed the expected sbatch line.
- Probe at 16:32:30Z (srun --overlap, /proc fds): code staged, import preflight running, no errors.
- Disk writes of about 58 GB match the full staging: bundle 43.3 GB, vsibench tar plus extract about 11.5 GB, dsi_bench_videos tar plus extract about 5.7 GB, dsi_frames 0.1 GB.
  - So the launcher passed the bundle SHA check, and media download, `sha256sum -c` and extraction all succeeded.
- Disk reads of about 275 GB fit the launcher's bundle SHA (43 GB) plus four per-shard `verify_sealed_bundle` SHAs (4 × 43 GB) plus the tar reads.
  - So all 4 shards started.
- **Inference:** a 218.7 GiB peak fits 4 × 43 GB of CPU-resident weights plus about 58 GB of tmpfs. That suggests the shards passed `preflight_media` (it runs before `load_adapter`) and failed during or just after the cold load, or on the first items (input builder, decode, or CUDA OOM). The run ended about 1.5–2 min after the shards started, far too soon for 1,450 items to finish, so merge and upload were never reached.
- **The exact error is unrecoverable.** The launcher writes the shard tail and `FATAL` line to Slurm `--output`/`--error`. slurmstepd opens those files in the host `/tmp`, while the job sees a private `job_container` `/tmp`. As a result:
  - The live mirror's `[ -f "$ORCH_LOG_OUT" ]` check is false, so it never uploads.
  - `WORK_ROOT/logs/shard*.log` sat in the private `/tmp`, which Slurm removed at job end.
  - `srun --overlap` is refused once the job has expired, and `pam_slurm_adopt` denies ssh to the node.

## Root cause
- **Proven:** the failure path has no log egress, because the launcher uploads nothing to GCS unless the merge succeeds.
- **Unproven:** the shard error itself. The likeliest stage is cold load or first-item generation, not media layout.

## Fix needed before any rerun (code edits were outside this lane's scope; none made)
1. Write the launcher's own stdout/stderr through `exec > >(tee "$WORK_ROOT/launcher.log") 2>&1` inside the job, or `tee` it to a path the job can see.
2. On any non-zero EXIT, tar `${LOG_DIR}` and upload it to `${GCS_OUT_URI}/fail_logs/` before exiting.
3. Or start the mirror on `${LOG_DIR}/shard*.log` rather than `ORCH_LOG_OUT`.
After that, one resubmission of the same command gives the exact traceback.

Artifacts: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/eval_qa_smoke/{dryrun.txt,probe1.txt,monitor.log,sacct_fail.txt,sacct_tres.txt}`, `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/eval_qa_smoke_submit.txt`.
