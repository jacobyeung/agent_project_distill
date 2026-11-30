# Receipt: Orchard N1_v4 full run (`NAV_RECIPE=v4`, 2,500 steps), job 177683: FAILED at startup (1 s), no retry

**Status: FAILED, not resubmitted (zero-retry rule).** Slurm job `177683` (`a15_nav_n1v4`, `advanced`, `mt01`, 4× H100, orchard-community-0) started 2026-11-30T14:04:56Z and ended 14:04:57Z, `FAILED 1:0`, elapsed `00:00:01`. Training never started. No step-30, step-250, val_history, best_bundle, final_bundle, or cold-reload parity results exist.

## Preflight (all pass)
- `squeue -u jjyeung`: only `174491`/`174492` (preempt, PENDING, untouched); 0 active advanced/general jobs.
- `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst.sha256` = `1e7a0546cd99c1132a5f8ee987a4be51c291f1f74230573d6f21da5eac596d8d` (matches).
- `GCS_DST` `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N1_v4_10pct_s17_k2500/` empty before submit.
- Dry run: `--partition=advanced --qos=adv_4gpu_qos --mem=512G --account=mt01 --gres=gpu:4 --cpus-per-task=64`; the later `-J a15_nav_n1v4 --time=14:00:00` overrides the defaults (confirmed in `scontrol`: TimeLimit 14:00:00).
- Submitted once at 2026-11-30T14:02:47Z; job ID in `logs/nav_n1_v4_full2500_submit.txt`.

## Root cause
The wrapped payload in `spatial_v2/orchard_submit_gcs.sh` runs, under `set -euo pipefail`:
`cp -r /project/community/jjyeung/gcloud/. "${CLOUDSDK_CONFIG}/"`.
`/project/community/jjyeung/gcloud` **no longer exists** (`ls: cannot access ... No such file or directory`, checked from the login node at about 14:08Z). The `cp` fails, the shell exits 1 within a second, and the EXIT-trap `flush` cannot upload because it has no gcloud credentials. That is why `gs://cmu-gpucloud-jjyeung/orchard_live_logs/nav_e2e_N1_v4_10pct_s17_k2500/` is empty.
- The parent `/project/community/jjyeung/` mtime is `2026-11-30T09:00:58` local (14:00:58Z), the same second as `lv_slot_1122/`. Something removed or renamed `gcloud/` about 4 min before the job started. N0_v4 (`177653`) used the same directory successfully at 10:36Z.
- No other directory in `/project/community/jjyeung/` (depth 1) has a name containing `gcl` or `cloud`. `/home/jjyeung/.config/gcloud` exists on the login node; I did not check whether it holds the same service credentials.
- The node-local Slurm stderr (`/tmp/a15_cot_apnav_177683.err` on orchard-community-0) cannot be read: `pam_slurm_adopt` denies ssh without an active job. The diagnosis therefore rests on the 1 s runtime, the missing directory, and the empty live-log prefix. The diagnosis is near-certain but was not confirmed from the job's own stderr.

## Fix options for the orchestrator (not executed; each needs your OK)
1. Restore `/project/community/jjyeung/gcloud` (a write to `/project`, which this lane may not do), then resubmit the identical command. The brief's command is unchanged and ready.
2. Or point the payload at another readable credential directory. That is a code change to `orchard_submit_gcs.sh` and needs a new build and cross-check.
3. Before restoring, find out which lane or agent changed `/project/community/jjyeung/` at 14:00:58Z (likely the `lv_slot_1122` / preempt `174491`/`174492` owner), so it does not delete the directory again.
4. Every Orchard launcher that uses `orchard_submit_gcs.sh` (stage2, stage3, eval_qa, vla, nav, eval_nav) fails the same way until this is fixed.

## Files
- `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n1_v4_full2500_submit.txt`
- `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n1_v4_full2500/poll.log`
- Poller: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n1_v4_poll.sh`
