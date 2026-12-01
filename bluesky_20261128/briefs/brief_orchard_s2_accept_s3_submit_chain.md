# Lane: `spatial_v2_v11/s2_accept_s3_submit_chain` — submit Stage-3 the moment Stage-2's bundle is verified, release the held navigation job, write the Stage-2 acceptance receipt

Workspace: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` (all relative paths below resolve here). You run on `trinity-2-18`. Use `TZ=America/New_York date` for every time you record.

## Why this lane exists

This account gets ONE 4-GPU job at a time on Orchard (`advanced` partition, 4× H100). Stage-2 of the Spatial-V2 v1.1 chain (job `177941`, 1,000 steps) reached step 955 at 22:02 ET at about 20 s/step, so training ends about 22:17 ET; the job then exports a consolidated bundle, verifies it by an offline cold reload, and uploads it to GCS. When that job exits, its four GPUs are free for any user. Every minute Stage-3 is not already in the queue is a minute another user's job can take the node and push our chain back by hours. Stage-3 produces the ONE checkpoint that every downstream proof uses (the six-benchmark QA eval, LIBERO manipulation, R2R-CE navigation), so it goes first; the navigation baseline `N0_v4` (job `177944`) is held by us until Stage-3 has the slot.

The user's standing rule: Orchard submissions never wait for the user. Submit, then report.

## State the orchestrator verified at 22:03 ET

| Job | What | State |
|---|---|---|
| `177941` | Stage-2, `advanced`, `orchard-community-4` | RUNNING, step 955/1000. Watchdog pid `1570705` on this node writes `logs/s2_v11_full1000_watch_status.txt` once a minute and ends with a `WATCH_EXIT` line. Leave the watchdog alone. |
| `177944` | `N0_v4` navigation baseline | PENDING, reason `JobHeldUser` (our hold). Its watchdog is pid `1572985`. |
| `178011`, `178017` | baseline QA evals on the 1-GPU `general` partition | RUNNING / PENDING. Other lanes own them. Never touch. |
| `174491`, `174492` | old `preempt` jobs | Never touch. |

## Procedure

### Step 0 — now, before the bundle exists (build ahead)
1. Read `briefs/brief_orchard_stage3_full600.md` (the launch command, the checks, the receipt) and step 3 of `briefs/brief_orchard_stage2_full1000.md` (the Stage-2 acceptance list). One line of the Stage-3 brief is out of date: its preflight asks for zero active `advanced`/`general` jobs. The four jobs in the table above are expected; do not wait for them.
2. Read `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_stage3_launch.sh` and the export/upload section of the Stage-2 launcher in the same directory. Establish from the code, not from the briefs: (a) which file's hash `EXPECTED_S2_BUNDLE_SHA256` is compared against inside the Stage-3 job, (b) which GCS object under `gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final/` carries that value, and (c) which object Stage-2 uploads LAST (the sign that the upload is complete). The earlier Stage-3 smoke (job `177244`) passed this check; its receipt under `reports/` shows how the value was obtained then. A wrong reading of (a) costs a failed job and the slot.
3. Confirm the Stage-3 code tar sidecar `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst.sha256` starts with `159e269e`.
4. Run the dry run (`ORCH_SUBMIT_DRY_RUN=1`, command in the Stage-3 brief) with a placeholder 64-hex value and check the generated job: code tar `spatial_v2_code_s3_v11.tar.zst`, `--mem=512G`, 4 GPUs on `advanced`, `--time=06:00:00`, job name `a15_s3_final`. If the dry run refuses a placeholder, repeat it with the real value at Step 2.

### Step 1 — wait for the bundle
Once a minute: one listing of `gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final/` (and `consolidated_bundle/` under it) through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, and one read of the tail of `logs/s2_v11_full1000_watch_status.txt`.

Expected and harmless: the job's memory accounting rises about 41 GiB at every 250-step save (file cache; process memory stays near 5.3 GiB). It read 229 GiB at step 950 and about 270 GiB after the step-1000 save is normal. Never cancel `177941`.

### Step 2 — submit Stage-3 ONCE
Submit as soon as all three hold; do NOT wait for `177941` to reach `COMPLETED` (Stage-3 simply pends on the per-user GPU limit until Stage-2 exits):
- the hash object from Step 0(b) and the last-uploaded object from Step 0(c) both exist;
- the hash is 64 hex characters and agrees with the same hash recorded in `bundle_manifest.json` or `run_summary.json`;
- the Stage-2 log or `run_summary.json` shows the offline cold-reload verification passed with `da3_metric_exported=false` and `72/72` FP32 GDN.

Do not download bundle weights to Trinity; the Stage-3 job verifies the hash itself and fails closed. Use the exact command in the Stage-3 brief with `EXPECTED_S2_BUNDLE_SHA256` filled in. Save the job id, the submit time and the hash to `logs/s3_v11_final_submit.txt`.

### Step 3 — detached watchdog for Stage-3
Copy `watch/s2_v11_full1000_watch.sh` to `watch/s3_v11_final_watch.sh` and adapt it (job id, run id `s3_v11_final`, 600 steps, live-log URI `gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_v11_final`, status file `logs/s3_v11_final_watch_status.txt`). Start it with `setsid nohup` so it outlives you. It writes one status line a minute (state, node, step/600, rate, process memory, memory accounting, peak VRAM), ends with a `WATCH_EXIT` line carrying the `sacct` state, and never cancels anything. Report its pid.

### Step 4 — release the navigation baseline behind Stage-3
When `squeue` shows the Stage-3 job RUNNING: `ssh orchard scontrol release 177944`, then confirm its reason is no longer `JobHeldUser`. Release only after Stage-3 is RUNNING, so the older job cannot start ahead of it. If Stage-3 is still PENDING 20 minutes after `177941` has left the queue, do not release; record the pending reason and which job holds the GPUs, and say so in your report.

### Step 5 — Stage-2 acceptance receipt (while Stage-3 stages)
After `177941` shows `COMPLETED 0:0`, do step 3 of the Stage-2 brief: download only the small files (`run_summary.json`, `bundle_manifest.json`, `train_log.jsonl`, the hash file) into `logs/s2_v11_full1000/` and write `reports/receipt_orchard_s2_v11_full1000.md`. Add `sacct` elapsed and MaxRSS, the loss curve at steps 1/250/500/750/1000, and the memory-accounting readings at each save with the note that process memory stayed flat.

If acceptance finds the bundle invalid (cold-reload parity failed, wrong flags) after Stage-3 was submitted: `scancel` the Stage-3 job you submitted, release `177944`, and report with the evidence.

### Step 6 — watch Stage-3 through its first 30 steps, then hand back
One-minute checks from job start through step 30: the log shows the expected Stage-2 hash accepted, `EXPECT_E05_ROWS=4641`, `base_vision_trainable=0`, finite loss and gradient norms, peak VRAM, process memory. Then hand back; the watchdog and the orchestrator cover the remaining 2.3–3.2 hours.

## Failure branches (zero automatic retries in every case)
- **Stage-2 ends `FAILED`, `OUT_OF_MEMORY` or `TIMEOUT`, or no bundle appears within 40 minutes of step 1000:** release `177944` at once so the slot is not idle, pull the live logs and `sacct`, write `reports/receipt_orchard_s2_v11_full1000_FAILURE.md` with the root cause, hand back. Do not relaunch Stage-2.
- **Stage-3 fails at start or in its first 30 steps:** pull logs and `sacct`, release `177944`, hand back with the diagnosis. Do not resubmit.

## Hard constraints
- No Git. No deletions of any kind (queue a `- [ ]` row in `/home/jjyeung/agent_project/agent/PENDING_USER_COMMANDS.md` instead). No edits under `/scratch/jjyeung/repo_distill_push` (read only). Zero writes on Orchard `/project` or `/home`.
- Reach Orchard with plain `ssh orchard` (no custom ControlPath), at most 4 sessions, at most one poll a minute. GCS only through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
- Never touch `174491`, `174492`, `178011`, `178017`. Never cancel `177941` or `177944`.
- If the orchestrator messages you mid-run, answer and continue. Do not hand back before Step 6 completes or a failure branch ends.

## Report (at most 20 lines)
Stage-3 job id and submit time; the `EXPECTED_S2_BUNDLE_SHA256` used and where it came from; watchdog pid and status file; when `177944` was released and its state after; Stage-2 receipt path and verdict (elapsed, MaxRSS, final loss, cold-reload result); Stage-3 first-30-step facts (rate, memory, VRAM); anything that did not match this brief.
