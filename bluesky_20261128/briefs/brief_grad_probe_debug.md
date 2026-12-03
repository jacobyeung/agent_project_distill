# Lane: `spatial_v2_v11/grad_probe_debug` — the gradient probe's smoke failed its replay gate and does not fit its time limit: find the cause, fix it without loosening a gate, re-prove it, run it

Workspace: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` (relative paths resolve here). You run on `trinity-2-18`. Record times with `TZ=America/New_York date`; write the zone as `EST` in status lines.

## Why

The Spatial-V2 question-answering checkpoint loses relative-direction questions to a plain fine-tune on the same rows; the loss sits in the language model's lower layers after Stage 2, and the training cause is unknown. A screening probe was built to order the candidate fixes before about 43 GPU-hours of our only 4-GPU block are spent (design `reports/design_grad_probe.md`, decision table and addenda `stage/grad_probe/DECISION_TABLE*.md`, code `stage/grad_probe/{probe,job,tests}/`, launch receipt `reports/receipt_grad_probe_launch.md`; read all of them). That choice is made at about 18:00 EST today. The probe's result is useful only if it exists by about 16:00 EST and only if its validity gates pass as written.

Its smoke ran this morning (job `179939`, 1 GPU on `general`, bf16; `SMOKE FAIL` line in `logs/grad_probe_launch/status.txt`; outputs under `gs://cmu-gpucloud-jjyeung/spatial_v2/grad_probe_20261203/`, live log and check lines in `logs/grad_probe_launch/watch.log`):

- **Replay gate failed.** At the Stage-2 start checkpoint, step 1: loss 9.73649 against the trainer's logged 9.73839; `l_lm` 1.93311 against 1.93459; `l_geo` 4.11103 against 4.11145; `l_sf2`, `l_qmg`, `l_zhi` equal to five decimals; **`grad_norm` 132.58 against the logged 64.66**, a factor of 2.05.
- **Run time.** The smoke took 1,663 s (step 1 alone 636 s; the 8-row reference 542 s); the projected full run is 4.00 h against a 4 h limit, so it was not submitted.
- The gradient-decomposition gate passed (95th percentile 0.0219 against 0.03, worst 0.0234), peak GPU memory 63.9 GiB, host 180.6 GiB.

The production Stage 2 ran on four GPUs with FSDP2 and FP32 masters; the probe replays on one GPU in bf16. A factor of two in the gradient norm with near-equal losses is what one rank's gradient against the average of four ranks' near-orthogonal gradients would give, but that is a guess: establish the cause from the trainer's code and the smoke's own outputs, not from this sentence.

## What to do

1. **Root cause of the replay mismatch**, proven: what the trainer's logged `grad_norm` and losses at step 1 are computed over (which ranks' samples, before or after the all-reduce, before or after the clip, which dtype), what the probe replayed, and why the three losses that agree exactly agree while `l_lm` and `l_geo` differ in the fourth digit. Reproduce the factor on the tiny model with the trainer's own multi-rank path if the unit harness can emulate it; if it cannot, say what evidence stands in for that.
2. **The fix, without loosening any gate.** The replay tolerance, the decomposition thresholds, the reference-stability gate and every outcome rule of the decision table stay exactly as fixed before the smoke. If the probe replayed the wrong thing (for example one rank of four), make it replay the right thing and show the gate's own numbers. If the gate as written cannot be met by any faithful replay on the available hardware (for example because bf16 on one GPU cannot reproduce an FP32 four-rank step to its tolerance), say so plainly: then the honest outcome is that the 1-GPU probe is PROBE_INVALID by its own rule, and the options are a four-GPU FP32 probe job or no probe. Do not redefine "exact".
3. **Run time.** The full probe must finish inside its limit with margin. Options to weigh, none of which may change what is measured: one job per checkpoint (start and end) on `general`; a four-GPU job that runs the ranks or the checkpoints side by side (about one hour of the 4-GPU block, placed in the orchestrator's release chain); removing waste found by profiling (staging, repeated loads). State the measured cost of each part from the smoke and the projected time of the chosen layout.
4. **Re-prove and run.** Unit tests for the fix; the self-checking dry run; then a new smoke under a new label. If it passes its gates and the projection fits: the full probe. Read-out exactly as before (`stage/grad_probe/probe/gp_decide.py`, the job's own `GRAD_PROBE_DECISION` line must equal the recomputed one). A detached pipeline with a status file does everything that outlasts your session (the launch lane's `stage/grad_probe_launch/gp_pipeline.sh` is the pattern).
5. **Time box.** If no faithful smoke can pass by about 13:00 EST, stop, write `PROBE_ABANDONED <one line: why>` and report what the decision can still rest on. A wrong probe is worse than none.

## Submissions this brief authorises
- On `general` (`-p general -q general_qos`, 1 GPU, no `--nice`): at most two smoke jobs and the full probe (one job, or two if split per checkpoint), plus at most one unchanged re-run of any of them after an infrastructure failure. Count ours first (`squeue -u jjyeung -h -p general | wc -l`); at 5 wait and poll every 3 minutes.
- On `advanced`: **only** a four-GPU job submitted with `--hold` and never released by you (the orchestrator places it in the release chain), and only if item 3 shows four GPUs are needed. Never a 1-GPU job on `advanced` and never an unheld one: tonight's 4-GPU jobs run there back to back and a loose job of ours costs the node. Status `PROBE4_SUBMITTED <jobid> HELD expected <minutes>`.
- You hold, release, cancel or change no job that is not yours (`174491` and `174492` are never touched; every other job in the queue belongs to another lane or to the chain).

## Limits
- The decision table, its addenda and every threshold are frozen; new files record what you changed in the code and why (`stage/grad_probe_v5/` for a new probe tar; nothing in `stage/grad_probe/` or `stage/grad_probe_launch/` is edited). A new probe tar gets a new sha and a diff against v4.
- The probe reads training-pool rows only; no R0-dev or R1-dev file; no benchmark data; no training job.
- Orchard: plain `ssh orchard`, `ssh -o BatchMode=yes -o ConnectTimeout=45` under `timeout 90` (150 for submissions), at most 2 sessions at a time, one poll a minute. GCS only through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, new prefixes only; no weight downloads to Trinity; downloads of small result files only.
- If the permission classifier refuses an `ssh orchard` command, do not try another route and do not ask anyone to run it: write `BLOCKED classifier` with the exact command and carry on with what remains.
- Trinity: compute nodes only; no broad scans of `/home` or `/data*` (`find`, `du`, `ls -R`, `grep -r`, bare `rg`); exact paths; no GPU on Trinity is needed; if a session or copy dies or hangs, stop without retry loops and report.
- No Git. No deletions of any kind, by you or by scripts you run. Write any file whose text contains deletion command words with the Write tool, not a shell heredoc. New files under `stage/grad_probe_v5/`, `logs/grad_probe_v5/` and `reports/`; nothing under `/scratch/jjyeung/repo_distill_push`.
- You will be made to hand back after a stretch of waiting: every later submission, watch and read-out is a detached process with a status file, anchored waits (`^[0-9-]+ [0-9:]+ E[SD]?T KEYWORD` plus the job id) and a death watch.

## Launch and monitoring cadence
After each submission check every minute that the job exists and, once it runs, that its log advances; two empty one-minute checks on a running job mean debug at once. Once stably progressing, every 5 minutes (the detached watcher takes this over), dropping back to one minute if a signal regresses.

## Cross-check
Before the full probe is submitted: one hostile read of the root cause and the fix by another model family (Codex `gpt-6.2-astra`, high effort, read-only, wrapped with `lanemsg register spatial_v2_v11/grad_probe_debug_codex` and `lanemsg run … -- codex …`; if the Codex CLI is at its usage limit, the same model once through `/home/jjyeung/agent_project/agent/scripts/nv_agent.sh --read-only --model astra-6.2 --effort high`). Questions: is the replayed step now the trainer's step; was any gate, tolerance or outcome rule changed in effect; does the layout change alter what is measured. The smoke may run while the read is out; the full probe waits for it.

## Status file
`logs/grad_probe_v5/status.txt`, one line per event, ET time first. Keywords: `STARTED`, `ROOT_CAUSE <one line>`, `FIX <one line; tar sha>`, `UNIT <PASS|FAIL n/n>`, `SMOKE_SUBMITTED`, `SMOKE <PASS|FAIL …>`, `FULL_SUBMITTED`, `PROBE4_SUBMITTED`, `CROSSCHECK`, `PROBE_FAILED`, `GRAD_PROBE_DECISION`, `PROBE_ABANDONED`, `BLOCKED`.

## Report (at most 12 lines)
The root cause and its proof; the fix and what it leaves untouched; the layout and its measured or projected time; the new smoke's gates; the job ids and what the detached pipeline still has to do; when the decision is expected; the cross-check's main objection and your answer. Receipt: `reports/receipt_grad_probe_debug.md`.
