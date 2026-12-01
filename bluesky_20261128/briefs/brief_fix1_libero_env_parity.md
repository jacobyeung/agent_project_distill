# Lane: `spatial_v2_v11/libero_env_parity_fix1` — fix the audited defects in the LIBERO environment-parity jobs, prove the setup on a throwaway job, resubmit held

Workspace: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` (relative paths resolve here). You run on `trinity-2-18`. Record times with `TZ=America/New_York date`.

## Why this lane exists

Two 1-GPU Orchard jobs, `178215` (`B0`) and `178216` (`B1`), are queued in the held state. They re-run two banked robot-manipulation baseline evaluations (LIBERO-Spatial 500 episodes, camera-shift `+Cam` 376 episodes) in a rebuilt cluster environment, to learn whether the environment alone moves the scores before a new model is compared with those baselines. An independent reviewer (a different model family) read the build and returned FAIL: two defects make both jobs crash for certain, and two more can make a job hang for hours while holding the only `general` GPU this account gets. The jobs have not started (they would start about 08:15 ET on 2026-12-01), so everything can still be fixed. A setup failure discovered at 08:15 ET would cost half a day; discovered now it costs nothing.

Read first:
- `reports/audit_libero_env_parity_build_neon.md` — the review (its findings are claims until you confirm them in the code)
- `reports/receipt_libero_env_parity_build.md` — the builder's receipt (how the jobs were built and submitted, the exact commands)
- `briefs/brief_orchard_libero_env_parity_b0_b1.md` — the original brief; its hard constraints still apply
- `stage/libero_env_parity/` — the build: `code_v1/libero_env_parity/libero_parity_launch.sh`, `orchard_submit_parity.sh`, `watch_parity.sh`, the preserved evaluation kit, the requirements files

## Orchestrator rulings on the review's findings

Confirm each against the code before changing anything; if a finding is wrong, say why and skip it.

| # | Finding | Ruling |
|---|---|---|
| 1 | The job-local policy-server environment has no `setuptools`, so `triton` and then `fla` fail to import | FIX. Pin `setuptools` at the version the rebuilt `e_sv` environment uses (see `reports/receipt_orchard_restore_20261130.md`; the same defect was hit and fixed there). |
| 2 | The launcher applies `overlay.diff` but never appends the kit's `overlay_extra.py` to `data_config.py`, so the dataset mixture the checkpoints name (`vll_libero_spatial_d5_s0`) is not registered and the policy server dies at start | FIX exactly as the kit's own `setup_stack.sh` does it, and add a check before any checkpoint download that the mixture name each arm's `config.yaml` needs is registered. |
| 3 | After the policy server binds, a stalled server makes the client wait forever; before it binds, a 20-minute wait falls through instead of failing; the trap misses `TERM` | FIX at the launcher level only, without editing the sealed evaluation files (`vl_eval.py`, `vl_server.py`, `eval_ckpt.sh` beyond the existing two-line path edit): wrap each evaluation cell in `timeout` (set from the banked per-cell runtime with generous slack, and so that both cells plus setup fit the 6-hour limit), fail the cell if the server is not answering after its start window, add a no-progress check (no new finished episode for 20 minutes ends the cell with a clear message), and trap `TERM` so logs and partial results upload. |
| 4 | With no internet on the compute node, the package install falls back to a 133-package loop with no timeout and swallowed errors | FIX: probe the package index and GitHub with a 10-second timeout before installing and exit with a clear message if unreachable; set a network timeout for the installer; stop the fallback after 3 consecutive failures. |
| 5 | The new model's evaluation uses simulator seed 17 without seeding NumPy, the baselines used seed 7 with NumPy seeded | DO NOT change anything for this lane's jobs (they must match the banked runs: seed 7). Answer in your receipt, from `orchard_vla_libero_s2_launch.sh` and `eval_spatial_v2_libero.py` under `/scratch/jjyeung/repo_distill_push/` (read only): is the evaluation seed a separate setting from the training seed, can it be set to 7 by an environment variable without a code change, and what in the simulator loop actually consumes the seed or NumPy's global random state (so we know whether the mismatch can change an episode's outcome). |
| 6 | `compare.py --allow-partial` also silences duplicate episode keys and task-name mismatches | FIX: duplicates and name mismatches always stop the script. Re-run its self-tests (`B0` vs itself: zero flips; banked `B0` vs `B1`: 87.20/85.00 and 83.24/53.46). |
| 7 | Six small companion files beside each checkpoint are not verified | FIX: verify each against the checksum GCS records for it (the builder saved object metadata under `logs/libero_env_parity/gcs_meta/`) and fail before the evaluation starts on a mismatch. |

## Procedure

1. Make the fixes in a NEW directory `stage/libero_env_parity/code_v3/` (copy `code_v1` and edit the copy; keep `code_v1` untouched), and write `stage/libero_env_parity/code_v3_vs_v1.diff`. Add a `PARITY_SETUP_ONLY=1` mode to the launcher: it runs everything up to and including the pre-download checks (connectivity probe, environment build, imports of the policy-server stack including `triton` and `fla`, the mixture-registration check, the simulator-side import and one rendered frame if that needs no GPU) and exits 0 with a line `PARITY_SETUP_OK`, without downloading a checkpoint and without evaluating.
2. Static checks on Trinity: `bash -n`; every embedded Python block parses; `compare.py` self-tests.
3. Build the code tar as the builder did, upload it under a NEW name beside the old one (`.../eval_env_parity_20261130/code/libero_parity_code_v3.tar.zst` plus its `.sha256`); never overwrite `v2`.
4. **Throwaway setup job.** Submit ONE `PARITY_SETUP_ONLY=1` job to the `preempt` partition (it cannot disturb anything: no checkpoint, no results; if it is preempted nothing is lost). Ask for the least it needs: no GPU if the partition accepts a CPU-only job, otherwise one GPU; 45 minutes; output to a new prefix `.../eval_env_parity_20261130/setup_probe/`. Watch it at a 1-minute cadence. If it runs: it either prints `PARITY_SETUP_OK` (the fixes and the compute-node internet question are proven) or fails, in which case fix and repeat at most twice more, then stop and report. If it has not started within 30 minutes, leave it queued, note its id, and go on. Do not submit anything to `preempt` that needs to finish.
5. **Swap the held jobs.** Only after step 3 and a clean dry run of both arms with the v3 tar: `scancel 178215 178216` (they are this lane's jobs, held, never started), then submit the `B0` and `B1` jobs once each with the v3 tar, HELD (`--hold`), same partition, resources and output prefixes as before (the output prefixes are still empty). Confirm both show `PENDING` with reason `JobHeldUser`. The `general` partition accepts five submitted jobs per user; another lane will submit one more there at about 01:10 ET, so do not leave more than two of yours queued on `general`.
6. Watchdogs: the old ones (pids `1815689`, `1815692`) will write `WATCH_EXIT` when their jobs are cancelled; start new ones for the new job ids with the same script and status-file names suffixed `_v3` (`logs/libero_env_parity_b0_v3_watch_status.txt`, `..._b1_v3_...`).
7. Write `reports/receipt_libero_env_parity_fix1.md`: per finding, confirmed or not, with file and line, and what changed; the diff path; the tar name and hash; the setup-probe job id and outcome (or "still queued"); the new job ids and held state; watchdog pids and files; the answer to finding 5; anything still unverified. Append the new job ids to `logs/libero_env_parity_submit.txt`.

Launch and monitoring cadence: after any submission check job state and log progress every 1 minute; two empty one-minute checks on a running job mean diagnose at once; once stable, every 5 minutes.

## Hard constraints
- No Git. No deletions of any kind (queue a `- [ ]` row in `/home/jjyeung/agent_project/agent/PENDING_USER_COMMANDS.md` instead). No edits under `/scratch/jjyeung/repo_distill_push`, no edits to `code_v1`, to the preserved kit's sealed evaluation files, or to anything outside `stage/libero_env_parity/`, `logs/libero_env_parity*`, `watch/` and `reports/`. Zero writes on Orchard `/project` or `/home`.
- Plain `ssh orchard` (no custom ControlPath), at most 2 sessions, one poll a minute. GCS only through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`. Never write into banked baseline prefixes. No checkpoint downloads to Trinity.
- The only jobs you may cancel are `178215`, `178216` and setup-probe jobs you submit yourself. Never touch `178221`, `177944`, `178246`, `178017`, `174491`, `174492` or any job you did not submit. Never submit to `advanced`. Never release a held job; the orchestrator does that.
- If the orchestrator messages you mid-run, answer and continue. Do not hand back before step 7, except on a stop condition in step 4.

## Report (at most 20 lines)
Per finding: confirmed or not, and fixed or not. The v3 tar hash. Setup-probe job: id, partition, CPU-only or GPU, outcome and the decisive log line. New `B0`/`B1` job ids and their held state; the old ids' final state. Watchdog pids and files. The answer on the seed question. What remains unverified.
