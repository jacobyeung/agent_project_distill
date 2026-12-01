# Lane: `spatial_v2_v11/libero_three_pass_protocol` — design the LIBERO comparison so it can resolve a real difference, build it ahead, start the baseline passes

Workspace: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` (relative paths resolve here). You run on `trinity-2-18`. Record times with `TZ=America/New_York date`.

## Why

The campaign must show that one new checkpoint (Qwen3.5-9B with a geometry branch distilled in) beats two baselines, the plain backbone (`B0`) and a naive spatial-QA fine-tune (`B1`), on three kinds of task. One of the three is robot manipulation: each arm is fine-tuned the same way on LIBERO and scored closed-loop on LIBERO-Spatial and on the LIBERO-Plus camera-shift suite. Nothing can be claimed there yet, for two reasons.

1. **One pass per arm cannot resolve the differences we expect.** Today two identical passes of the banked `B0` policy in the rebuilt environment differed from each other on about 60 episodes, as much as either differed from the banked run (`reports/receipt_libero_confirm_2pass.md`; the simulator itself was cleared in `reports/debug_libero_env_shift.md`). A single pass per arm shows gaps of about 6 points or more and nothing smaller.
2. **The new checkpoint has no LIBERO fine-tune yet.** Tonight's retrained Stage-3 checkpoint (`gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v12b_cov/consolidated_bundle`, exported at about 19:05 ET) goes through a gate at about 21:00 ET. If it passes, its LIBERO fine-tune should start on the next free turn of the 4-GPU slot, not after another round of preparation.

The orchestrator's ruling so far, which you turn into a protocol or correct with reasons: three passes per arm, with three client seeds shared across arms, in the rebuilt environment, paired by episode and seed; the banked single passes are history.

## What to produce

**A. The protocol** (`reports/design_libero_three_pass_protocol.md`), written and time-stamped before any pass under it has finished:
- The arms and exactly which fine-tuned policy checkpoints they are, where each lives, and how each was trained. Say plainly whether the three arms were (or will be) fine-tuned with the same recipe, data, steps and code, and what differs. `do_not_redo` in the manifest (`/scratch/jjyeung/repo_distill_push/bluesky_20261128/handoff_liveness.json`; read it with a small Python filter for "libero", never whole) names the banked baseline jobs; `reports/receipt_build_libero_4gpu_eval.md`, `reports/receipt_libero_env_parity_build.md`, `reports/receipt_libero_env_parity_fix1.md` and the `receipt_orchard_vla_libero_*` files describe the evaluation and training builds.
- Whether the arms pass through the same evaluation path. The manifest notes that the banked baselines were scored with an older kit that the new checkpoint's evaluation code cannot load. If two code paths remain, list every difference that could move a success rate (action post-processing, history, image size, episode list, step limits) and say how the protocol removes or measures each.
- Where the run-to-run variation comes from (action sampling, simulator initial states, GPU non-determinism, client timing). This decides what a "seed" can and cannot pin. If a seed does not make a pass reproducible, say so, and treat passes as replicates rather than pretending they are paired by seed.
- Suites, episode lists and counts; the number of passes; the statistic (paired by episode across arms, passes as a second level); the decision rule for "beats", stated before any result; and the smallest difference the design can detect, computed from the two-pass data on disk. If three passes cannot detect a difference of 3 points, say how many would.
- Cost per pass and per arm from measured times, and a schedule under the cluster's limits (below).

**B. Built ahead, each with a self-checking dry run and its time limit checked against measured time per episode or step, with a margin:**
- The passes for the two baselines under the protocol (start from `stage/libero_env_parity/orchard_submit_parity_v3.sh` and the watchdog template `watch_parity_v3.sh` beside it; code tar `libero_parity_code_v3r2.tar.zst`, sha256 `6669e87e…`).
- The LIBERO fine-tune of the new checkpoint: one submit script that takes the bundle URI and weights sha256 as arguments (the sha appears in `logs/gate_v2/v12b_lane_status.txt` on a line `ACCEPT_PASS weights_sha256=<64 hex>` at about 19:10 ET; that file belongs to another lane, read only). Start from `briefs/brief_orchard_vla_libero_s2_full10k.md` and the smoke receipts `reports/receipt_orchard_vla_libero_s2_smoke20*.md`. 4 GPUs on `advanced` with `--qos=adv_4gpu_qos`, `--hold`, `--no-requeue`. Check the time limit against steps times the measured seconds per step plus export: a running job's limit cannot be raised on this cluster. **Do not submit it.** The orchestrator submits it after the gate's outcome.
- The passes for the new checkpoint's fine-tuned policy, ready for when that fine-tune ends.

**C. Start what can start.** As soon as the protocol's first version is written and its cross-check is running (do not wait for the verdict), you may submit baseline passes on Orchard's `preempt` partition only: at most 2 queued or running at a time, each either short enough or resumable so that a preemption loses little, each with a detached watchdog (`setsid nohup`, status file under `logs/libero_3pass/`, last line `WATCH_EXIT`). If the cross-check confirms a defect, fix it and redo only the affected passes. Nothing on `general` tonight (the gate and the navigation traces need its single running slot until about midnight ET) and nothing on `advanced`.

**D. Cross-check by another model family**, started when the protocol's first version exists: Codex `gpt-6.2-astra`, high effort, read-only sandbox, wrapped with `lanemsg register spatial_v2_v11/libero_3pass_codex` and `lanemsg run … -- codex …` (`stage/gate_v2/codex_read/` holds a working invocation from this morning). Ask: is any arm favoured by the evaluation path or the episode lists; does the statistic match the design; is the decision rule fixed before results; can the smallest detectable difference be trusted; what is missing. Fix what it confirms; record what you reject and why. Output at most 40 lines to `reports/review_libero_three_pass_codex.md`.

## Cluster limits
- `general`: one running job and five submitted jobs per user, 1 GPU, 12 hours. `advanced`: one 4-GPU job per user; tonight's chain holds it until about 06:00 ET (navigation fine-tune, then a control fine-tune). `preempt`: 1-GPU jobs, start times uncertain today.
- Every submission gets a self-checking dry run first (passes only if the first non-warning output line is `DRY RUN (not submitted):` and `squeue -u jjyeung` shows no new job). `ssh -o BatchMode=yes -o ConnectTimeout=45` under `timeout 90`; plain `ssh orchard`, at most 2 sessions, one poll a minute.
- Never hold, release, cancel or change a job you did not submit. `174491` and `174492` are never touched. Jobs named `a15_s3_*`, `a15_nav*`, `a15_b1p_*`, `a15_r0_*` and the gate's jobs belong to other lanes.
- If the permission classifier refuses an `ssh orchard` command, do not try another route and do not ask anyone to run it: record the exact command in your receipt and carry on with the parts that do not need it.

## Limits
- No contact with held-out evaluation results beyond what the receipts already report; no setting is chosen by looking at an arm's score.
- No Git. No deletions of any kind, by you or by scripts you run (read scripts for cleanup lines and exit traps first; queue a `- [ ]` row in `/home/jjyeung/agent_project/agent/PENDING_USER_COMMANDS.md` if something must go). Write any file whose text contains deletion command words with the Write tool, not a shell heredoc.
- No edits under `/scratch/jjyeung/repo_distill_push` or to existing workspace files; new files under `stage/libero_3pass/`, `logs/libero_3pass/`, `briefs/` and `reports/`. Changed code goes in a staged copy and a new code tar under a new GCS name, with the diff kept.
- Zero writes on Orchard `/project` or `/home`. GCS only through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, new prefixes only. No weight downloads to Trinity.
- If the orchestrator messages you mid-run, answer and continue. If two attempts at the same step fail for the same reason, record it and move on.

## Deliverables and timing
- Within about 75 minutes: the protocol's first version, and the fine-tune submit script for the new checkpoint with its dry run (the script is needed first; the gate's outcome is expected at about 21:00 ET).
- Then the baseline passes built and started on `preempt`, the cross-check answered, and the receipt `reports/receipt_libero_three_pass_build.md`.
- Copy the final protocol to `/data2/jjyeung/agent_project_data/distill_design/LIBERO_THREE_PASS_PROTOCOL_20261201.md` (plain `cp`) and append one line to `/data2/jjyeung/agent_project_data/distill_design/INDEX.md` in the style of the existing lines.
- Hand back when the fine-tune script is ready, the baseline passes are submitted or shown to be blocked, and the cross-check is answered (aim: within 3 hours).

## Report (at most 20 lines)
The protocol in five lines (arms, passes, statistic, decision rule, smallest detectable difference); whether the arms share one evaluation path and what remains different; where the run-to-run variation comes from; cost and schedule; the exact command that submits the new checkpoint's fine-tune, its time limit and the measured basis for it; job ids of anything submitted; the cross-check's main objection and your answer; what you could not determine.
