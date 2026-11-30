# Receipt: Orchard N0_v4 full run (`NAV_RECIPE=v4`, 2,500 steps), job 177653: FAILED (SIGBUS at step ~1902)

**Status: FAILED, no retry (zero-retry rule).** Slurm job `177653` (`a15_nav_n0v4`, `advanced`, orchard-community-1, 4× H100) ran 10:36:00Z–13:27:43Z (`02:51:44`), `FAILED 1:0`. Rank 0 (PID 32405) received **Signal 7 (SIGBUS)** after step 1902 of 2500. torchrun sent SIGTERM to ranks 1–3. No Python traceback.

**No artifacts survived.** `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v4_10pct_s17_k2500/` is empty (`ls` matches no objects). The launcher uploads to GCS only at the end. The step-1500 `best_bundle/` (18.8 GB `policy_weights.safetensors` + config + `best_val.json`, confirmed on job-local `/tmp` at the step-250 export) was lost with the job's private `/tmp`. No `TRAIN_COMPLETE`, `run_summary.json`, `final_bundle/` or cold-reload parity exists.

## Submission
- Preflight: `squeue` showed only `174491`/`174492` (preempt, untouched); `nav_e2e_code_v4_fsdp2.tar.zst.sha256 = b15a1108…` on GCS; dry run showed `--mem=512G`, `GCS_CODE_TAR` taken from env. Submitted once at 10:21:53Z; job id in `logs/nav_n0_v4_full2500_submit.txt`.

## Step-30 checks (all pass)
| Check | Value |
|---|---|
| Recipe | `NAV_RECIPE=v4`, flags `--stop-radius-m 1.0 --use-rem-dist-head --rem-dist-weight 0.5 --stop-label-smoothing 0.05 --val-every 250`; `stop_uses_polar_cond=false` |
| FP32 GDN | `gated_deltanet_fp32_count=72` |
| Data | 59,111 samples / 56 scenes; 5/5 `EXCLUDE_SCENES`; val 4,840 samples (84 terminal STOP, 463 near-1 m) |
| Soft STOP | `main_bucket_sizes.stop=5701` (`soft_stop_target`, radius 1.0 m) |
| Quota | stop/forward/left/right = 1/9/3/3; recovery mix 0.18 |
| Losses | finite every logged step (0 non-finite over 1,902 steps) |
| Peak VRAM | 35.50 GiB (< 50) |
| RSS | batch `MaxRSS` 173,841,836K = 165.8 GiB (< 250/512) |
| Speed | median 4.81 s/step (v3: 4.77) |

## Step-250 check (pass)
First FSDP2 in-loop `train_cal_dev` validation finished in 130 s with no deadlock; it logged all four metrics as finite and exported `best_bundle/` (verified on node via `srun --overlap`).

## Validation history (steps 250–1750; the run died before 2000)
| Step | term STOP AUROC | near-1 m STOP AUROC | rem-dist MAE (m) | move3 acc | composite | best | best_val_step | val_s |
|---|---|---|---|---|---|---|---|---|
| 250 | 0.8986 | 0.9074 | 2.040 | 0.7178 | 0.7874 | ✓ | 250 | 130 |
| 500 | 0.8830 | 0.9069 | 2.018 | 0.7336 | 0.7928 | ✓ | 500 | 126 |
| 750 | 0.8901 | 0.9042 | 1.906 | 0.7525 | 0.8016 | ✓ | 750 | 124 |
| 1000 | 0.8926 | 0.9135 | 1.879 | 0.7174 | 0.7968 | | 750 | 77 |
| 1250 | 0.9039 | 0.9107 | 1.969 | 0.7412 | 0.7989 | | 750 | 77 |
| 1500 | 0.9076 | 0.9302 | 2.017 | 0.7456 | **0.8081** | ✓ | 1500 | 124 |
| 1750 | 0.9051 | 0.9212 | 1.904 | 0.7424 | 0.8072 | | 1500 | 77 |

Terminal-STOP probability median rose from 0.42 (step 250) to 0.86 (step 1750), while the non-terminal median held at 0.05. Training-window STOP recall was 0.86–1.0 at precision 0.12–0.30 (prediction fraction about 6% against a GT fraction of about 1%).

## Training convergence (100-step window means)
| Steps | loss | rem_dist_loss | train_acc |
|---|---|---|---|
| 1–100 | 1.338 | 0.2228 | 0.631 |
| 401–500 | 0.941 | 0.0860 | 0.724 |
| 901–1000 | 0.762 | 0.0515 | 0.779 |
| 1401–1500 | 0.636 | 0.0236 | 0.810 |
| 1801–1902 | 0.507 | 0.0146 | 0.862 |

## Root-cause diagnosis
- **Signal:** SIGBUS in the rank-0 main trainer process, not a Python exception or OOM. RSS (165.8 GiB) and VRAM (35.5 GiB) stayed flat, and the failure came 152 steps after the last validation (1750) and 1,598 steps after the last `best_bundle` write. The bundle export and the validation loop are therefore unlikely triggers.
- **Shared-memory path:** `train_nav_vla.py:1007-1015` builds a `DataLoader` with `num_workers=2` (default, `:789`) and `pin_memory=True`, using PyTorch's default `file_descriptor` sharing strategy, which carries batches through `/dev/shm`. A main process gets SIGBUS when it touches a shm-backed page that the kernel cannot supply (exhausted `/dev/shm`/tmpfs) or after a host memory fault.
- **Shared node:** orchard-community-1 was shared with another user's vLLM job, and `/dev/shm` is node-wide.
- **Most likely cause (not provable after the fact):** `/dev/shm` exhaustion or a host memory error on orchard-community-1. The job allocation is gone, so neither `df /dev/shm` nor `dmesg` can be checked. The v3 recipe ran the same loader for 2,500 steps without error (job 177444).
- **Code/recipe:** nothing in the v4 recipe points to a deterministic bug. Every v4-specific path (soft STOP, `rem_dist_head`, in-loop val, `best_bundle` export) ran cleanly for 1,900 steps.

## Recommendations for the orchestrator (not executed)
1. Rerun as-is (cluster-killed rerun → needs approval per rules). Optionally pin away from orchard-community-1 (`--exclude=orchard-community-1`) and add `df -h /dev/shm` to the launcher heartbeat.
2. Upload `best_bundle/` to `GCS_DST` at each export, so a mid-run death keeps the best checkpoint. This is a code change and needs a new build and cross-check.
3. Optional hardening: `torch.multiprocessing.set_sharing_strategy("file_system")` or `num_workers=0`.

## Files
- `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n0_v4_full2500/job_177653.out`, `job_177653.err` (full GCS live logs), `sacct_final.txt`, `poll_events.log`
- `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n0_v4_full2500_submit.txt`
- Read-only code copy used for diagnosis: `logs/nav_n0_v4_full2500/code_v4_readonly/` (sha `b15a1108…`)
