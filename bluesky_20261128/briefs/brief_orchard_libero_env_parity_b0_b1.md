# Lane: `spatial_v2_v11/libero_env_parity_b0_b1` — does the rebuilt Orchard LIBERO environment reproduce the banked baseline evaluations?

Workspace: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` (relative paths resolve here). You run on `trinity-2-18`. Record times with `TZ=America/New_York date`.

## Why this lane exists

The campaign's manipulation claim is that one Spatial-V2 checkpoint, fine-tuned on LIBERO, beats two baselines on LIBERO-Spatial (500 episodes) and on LIBERO-Plus camera-shift (`+Cam`, 376 episodes). The baseline numbers are already banked:

| Baseline | Eval job | LIBERO-Spatial | `+Cam` |
|---|---|---|---|
| `B0` (plain backbone, fine-tuned on LIBERO) | `176727` | 87.20% | 83.24% |
| `B1` (`m544` naive fine-tune, then LIBERO) | `176717` | 85.00% | 53.46% |

Those evaluations ran in an Orchard software environment that was deleted on 2026-11-30 and rebuilt the same day. The rebuilt LIBERO environment (`e_lb`) differs in ways that can change rendered pixels: the software renderer OSMesa now comes from mesalib 25.0 (`osmesa/env_m250`), a small module called `wand` is a reconstructed stub, and `scikit-image` 0.21.0 and `future` were added (details: `reports/receipt_orchard_restore_20261130.md`). The Spatial-V2 model will be evaluated in the rebuilt environment about 40 hours from now. If the environment alone moves scores, comparing a new-environment result with old-environment baselines would be invalid, and `+Cam` is the rendering-sensitive score (30 points separate the two baselines there).

The same question was already answered for the QA benchmarks: re-running `B0` in the rebuilt environment changed 3–12% of answers and moved scores by up to 0.34 points, so the ruling there is that the new model must beat the higher of the banked and the rebuilt-environment reading. This lane produces the same evidence for LIBERO, for both baselines.

## What to build and launch

Re-run the banked `B0` LIBERO evaluation, then the banked `B1` evaluation, in the rebuilt environment: same fine-tuned policy checkpoints, same episodes, same seeds and initial states, same evaluation code. Then compare episode by episode with the banked results.

Resources: the 4-GPU slot is taken by the training chain for the next two days. Use the 1-GPU `general` partition (`general_qos`: one running job per user, 12 hours maximum). Job `178011` runs there until about 22:35 ET and job `178017` (about 2.5 hours) is queued behind it; your jobs queue behind those and must not disturb them. The QA lanes ran 1-GPU `general` jobs through the same submit helper by overriding the partition with `SBATCH_EXTRA`; `reports/receipt_eval_env_parity_b0_qa.md` and `reports/receipt_eval_sameenv_b1_6bench.md` show the pattern, including the watchdog.

### Step 1 — read (no submissions yet)
- `briefs/brief_orchard_eval_vla_libero_s2_full876.md` (the evaluation the Spatial-V2 model will get: `EVAL_WORKERS=4`, 500 + 376 = 876 episodes, about 1.2 hours on 4 H100s) and the receipts of the two banked baseline evaluations under `reports/` (search file names for `libero`, depth 1).
- The LIBERO launcher and eval code inside `/scratch/jjyeung/repo_distill_push/` that those briefs name (read only). The code tar on GCS is `gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst` (sha256 starts `a89f2e0f`).
- One bounded listing of the banked baseline outputs on GCS under `gs://cmu-gpucloud-jjyeung/vla_libero/` (depth 2) through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.

Establish and write down: (a) where the `B0` and `B1` fine-tuned policy checkpoints are on GCS and their recorded hashes; (b) where the banked per-episode results are, and the key that identifies one episode (suite, task, initial-state index, seed, camera variant); (c) which code tar and which settings produced the banked numbers, and whether the code tar that the Spatial-V2 evaluation will use can evaluate the `B0` and `B1` checkpoints unchanged. Prefer the evaluation code path the Spatial-V2 evaluation will use; if it cannot load the baseline checkpoints, use the code that produced the banked numbers and say so. (d) What in the evaluation is random between runs (policy sampling, simulator seeding, worker scheduling) and whether the banked run fixed it.

### Step 2 — build
- A launch command (or thin wrapper, kept under `stage/libero_env_parity/`) that runs the `B0` evaluation on one GPU in `general`, with outputs to a NEW GCS prefix `gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/b0/` and live logs under `gs://cmu-gpucloud-jjyeung/orchard_live_logs/`. Never write into the banked baseline prefixes. Same for `B1` under `.../b1/`.
- Size the job from the banked run's measured rate. If 876 episodes do not fit in 12 hours on one GPU, split into two jobs per baseline and run `+Cam` (376 episodes) first, because it is the rendering-sensitive half.
- `logs/libero_env_parity/compare.py`: pairs banked and new results by the episode key, and prints per suite: both success rates, episodes that flipped in each direction, exact McNemar p-value, and a per-task table for `+Cam`. Test it now by comparing the banked `B0` results with themselves (zero flips) and banked `B0` with banked `B1` (must reproduce 87.20/85.00 and 83.24/53.46).
- A detached watchdog (`setsid nohup`, pattern in `watch/`) per submitted job writing `logs/libero_env_parity_<arm>_watch_status.txt` once a minute for the first 10 minutes of running and every 5 minutes after, ending with a `WATCH_EXIT` line that carries the `sacct` state. It never cancels anything.

### Step 3 — dry run, then submit HELD
Dry run first (`ORCH_SUBMIT_DRY_RUN=1`) and check the generated job: partition `general`, one GPU, time within 12 hours, the intended code tar and checkpoint. Then submit the `B0` job once and the `B1` job once, both in the held state (add `--hold` to `SBATCH_EXTRA`) and confirm each shows `PENDING` with reason `JobHeldUser`. Why held: the six-benchmark QA evaluation of the new Stage-3 checkpoint needs the same single `general` GPU from about 01:45 ET for about 5 hours and is the campaign's first result, so it goes ahead of these jobs; if yours were free to start when `178017` ends (about 01:10 ET) they would block it for hours. The orchestrator releases them (`scontrol release <id>`) once the QA evaluation is running. If the scheduler refuses a further pending job, record the refusal and leave `B1` (or the second half) unsubmitted with the exact command ready in your receipt. Save job ids to `logs/libero_env_parity_submit.txt`. While a job is held or pending, the watchdog writes one line every 5 minutes.

Launch does not wait for a review. A different model will read your build after you hand back; note anything you are unsure of so that read can target it.

### Step 4 — hand back
Do not wait for the jobs to run (they are held; the orchestrator releases them in the early morning). Hand back once jobs are queued held, watchdogs are running and `compare.py` is tested. Write `reports/receipt_libero_env_parity_build.md` with: the facts from Step 1, the exact submit commands, job ids, watchdog pids and status files, the expected runtime, how to run the comparison when each job ends, and every difference between the banked evaluation and this re-run that you could not remove.

## Hard constraints
- No Git. No deletions of any kind (queue a `- [ ]` row in `/home/jjyeung/agent_project/agent/PENDING_USER_COMMANDS.md` instead). No edits under `/scratch/jjyeung/repo_distill_push` (read only; put wrappers under `stage/libero_env_parity/`). Zero writes on Orchard `/project` or `/home`.
- Plain `ssh orchard` (no custom ControlPath), at most 2 sessions for this lane, at most one poll a minute. GCS only through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`. Do not download policy checkpoints to Trinity; small result files only.
- Never touch jobs `174491`, `174492`, `177941`, `177944`, `178011`, `178017`, or any Stage-3 job (`a15_s3_final`). Never submit to `advanced`. Zero automatic retries: if a submission or an early job step fails, diagnose, record, hand back.
- If the orchestrator messages you mid-run, answer and continue.

## Report (at most 20 lines)
Job ids and queue order; expected start and runtime; watchdog pids and status files; where new results will land; the `compare.py` self-test output (the four reproduced baseline numbers); every remaining difference from the banked evaluation; anything you could not establish.
