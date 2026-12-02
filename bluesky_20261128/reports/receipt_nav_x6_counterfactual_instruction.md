# Receipt: arm X6, counterfactual-instruction labels at decision points, built and queued held

Lane `spatial_v2_v11/nav_x6_counterfactual_instruction`, trinity-2-18, 2026-12-02 03:31 to 04:10 ET. Paths are relative to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Event file: `logs/nav_x6/status.txt`.

## Status at hand-back
- **X6 is job `179078`** (`a15_navx_bA_v6cf`), submitted 03:54:46 ET, verified `PENDING JobHeldUser`, `advanced`, 4 GPUs, limit 2:20:00. This lane did not release it. Release: `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release 179078'`.
- A detached death watch, a gated trace submitter, a gated probe queue and a probe finisher are running (table below).
- The Codex cross-check returned FIX-FIRST. Its one MAJOR finding affects 5 of 1,668 items, and their labels still follow the probe's rule. I kept the job. The answers are below.

## Design (fixed 2026-12-02 03:40 ET, before any code ran on any result; `stage/nav_x6/x6_design.txt`, sha256 `17fe341a...`)
No X2, X3, X5 or probe read-out was opened.
- **Frames.** At a decision node b of training episode e, the frames from e's closest approach to b (t_b, within 1.5 m) to t_b+2 that are in the decision-frame table (`8f3b3cb1...`; demonstrated move, within 1.5 m of b). No frame before the node is used: before t_b, e and the partner still share the arrival edge, so both instructions call for the same move. From t_b on, the history is the same whichever instruction is given, and the routes continue to different nodes. Same-start pairs use frames 0-2, with the start as the node.
- **Partner.** A training episode of the same scene that ran a -> b -> c' with c' != c and a different trajectory, never a paraphrase and never another scene. Each draw picks a frame uniformly, then one of that frame's valid partners uniformly.
- **Label rule.** The move toward c' from e's stored pose at t: left if the bearing is above +15 deg, right if below -15 deg, else forward. This is the probe's `implied_move`. STOP, remaining-distance and subgoal targets are masked.
- **Share.** On each rank, every 8th micro-batch (staggered by rank) has its 2 demonstration slots replaced by a counterfactual item and its factual twin: the same frames and window, with e's own instruction and targets. Each step therefore holds exactly 2 counterfactual items and 2 twins: 1/16 + 1/16 of the 32 demonstration slots, and the 32 on-policy slots are unchanged. 300 steps give **600 counterfactual items and 600 twins**. Both items of a pair carry move weight 4 (= KEYFRAME_WEIGHT).
- Everything else equals X2: 300 steps from step 1250 (`7bf83fe6...`), the v5 on-policy shards at 0.5, KEYFRAME_WEIGHT=4, HISTORY_WINDOW_MAX=60, HISTORY_WINDOW_PROB=0.5, seed 17 and warmup 15. DECISION_FRAME_WEIGHT is off.
- **Success and kill** (section C rank 1, unchanged): success is dpref > 0 on at least 0.70 of train_cal_dev decision points or subgoal toward the partner at least 0.70, and P(own | own) - P(own | swapped) at least 0.20; kill is both at most 0.55; closed-loop oracle success within -3 of X2's.

## The table (`stage/nav_x6/make_cf_table.py` -> `stage/nav_x6/navx_cf_table_train10pct.json`, sha256 `c091c489bf56c3858756c56578dcb3a9d26bba99873892879a8225d86a0bae70`; log `logs/nav_x6/tests/make_cf_table_run1.log`)
- **Inputs.** Training files only. The builder re-derives the 548 decision nodes and the 2,899 decision frames and requires them to equal the pinned table.
- **Motion and sign checks** on every training step: all 10,048 left turns change the heading by +15 deg, and all 9,660 right turns by -15 deg. The median forward step is 0.25 m along the heading. Applied to e's own next node, the yaw rule reproduces e's demonstrated move on 80.5% of the candidate frames (1,451 of 1,803; the stop rule was below 60%).
- **Rejections.** 2,616 candidate items, 1,668 valid, **948 rejected**. By first failing check: 414 failed the rule-on-own-route check (G1), 285 the distance check (G4), 191 the 20 deg separation check (G3) and 58 the contrast check (G2). The heads-toward (G5) and node-order (G6) checks rejected none. Another 1,096 table frames lie before their node and are excluded by design.
- **Valid set.** 1,149 frames in 391 episodes, 384 partner episodes and at most 6 partners per frame; 99 frames come from same-start pairs. Counterfactual labels: forward 76, left 799, right 793. At the same frames, e's own moves are forward 855, left 144, right 150.

## Code (base: the `nav_e2e_code_v6dec.tar.zst` tree, X5's)
- **Base choice.** The change touches no line that X5 or X4 touched, so it is the same size on v6dec or v6comb2. v6dec lets X5 and X6 run one tree that differs only in flags, and its X2 path was tested equal to v6d by the X4/X5 lanes.
- **Diffs.** Against the base: `stage/nav_x6/nav_e2e_code_v6cf_vs_v6dec.diff` (6 files, including the table and its builder under `manifests/`). Code only: `stage/nav_x6/x6_code_v1.diff`, 518 lines.
- `nav_dataset.py` (+199):
  - The table is bound to the loaded training demonstrations. A table naming any other episode is refused (held-out, evaluation, on-policy-only or unknown).
  - Every item is re-derived from the episode file it trains on: pose, demonstrated move, label, own-route rule, distances, scene, trajectory and instruction text.
  - Pair items sit at virtual indices beyond `len(samples)`, which encode frame, partner and window. The regular path is untouched. `nav_collate_fn` adds `stop_valid` and `cf_kind` only to batches that hold a pair.
- `nav_policy.py` (+27 -3): `stop_valid` gives a masked-mean STOP loss. `None` keeps the old loss.
- `train_nav_vla.py` (+82 -4):
  - New flags `--cf-table-json`, `--cf-pair-every` and `--cf-move-weight`, which go together.
  - The pair schedule lives in `OnPolicyMixStepSampler`. The replaced X2 draws are skipped, and pairs use their own seeded stream.
  - Counts appear in the step logs and `run_summary`, along with the table sha256.
- `orchard_train_nav_vla.sh` (+18): `CF_PAIR_EVERY`, `CF_MOVE_WEIGHT` and `CF_TABLE_SHA256`. The pin is required and checked; a wrong pin exits 4.

## Checks (all pass)
- **Real data on trinity-2-18** (`stage/nav_x6/tests/test_x6_local.py`, log `logs/nav_x6/tests/test_x6_local_run2.log`; 150 training episodes, v5 shards s0-s2, 84 held-out files):
  - **Table against the files.** 146 frames and 194 partner labels re-derived from the real episode files. All 431 named episodes are in training scenes, no partner is from another scene, and no partner shares e's trajectory.
  - **(a) Content.** 140 counterfactual items and 128 twins (32 frames, windows 0/1/3/60). Each counterfactual item carries the partner's instruction and e's frame history, which equals the twin's and e's own demonstration item. Its label is re-derived from the file and differs from the demonstrated move. STOP, distance and subgoal are masked. The twin's targets equal e's demonstration item, and both items weigh 4.
  - **(b) Shares.** 4 ranks x 302 steps, on the local table and on the full table's 1,149 frames. Every step holds exactly 2 counterfactual items and 2 twins, and each pair shares its frame and window. The replaced slots were demonstration slots; every other slot equals X2's draw, and every micro-batch keeps 2 on-policy slots. 600 + 600 in 300 steps; about 449 of the 1,149 frames get drawn.
  - **(c) Feature off.** 2,804 items are identical to the base in every key, dtype and value, with the same window stream. Sampler draws and the collated batch are identical too, and with the table on, regular items still equal the base.
  - **(d) Refusals.** All of these are refused:
    - a held-out `train_cal_dev` episode present in the shard dir (as partner and as e);
    - an unknown or evaluation-split id;
    - the full table against a 150-episode run;
    - a flipped label, a shifted pose, an off-by-one frame or an altered instruction;
    - a partner from another scene;
    - a duplicated frame, a wrong `episodes_named` or a wrong schema;
    - a weight below 1.

    No local episode was available to test the same-trajectory refusal; the builder excludes such partners.
  - **(e) STOP mask.** The masked STOP loss equals the plain loss over the valid items.
- **Launcher block, run verbatim** (`stage/nav_x6/tests/test_x6_launcher_block.sh`, log `logs/nav_x6/tests/test_x6_launcher_block_run1.log`): the X6 configuration passes, and the defaults add no flags. A wrong pin, a missing pin, pairs without the on-policy mix, a weight or a pin without pairs, a non-integer schedule and a negative weight are all refused.
- **Tiny-model trainer CLI** (trinity-2-28, p1cpu, FSDP2 on 2 CPU ranks; `stage/nav_x6/tests/test_x6_cli.py`, log `logs/nav_x6/tests/test_x6_cli_run1.log`):
  - A 2-step run with pairs completes and exports. Rank 0 sees 1 pair in step 1 and none in step 2, the losses are finite, and `run_summary` records the table sha256 and the schedule.
  - The X2 form is unchanged.
  - The full table and pairs without a table are both refused.

## Tar, job script, job
- **Tar.** `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_x6/code/nav_e2e_code_v6cf.tar.zst`, sha256 `55c6aa6bf75baecbb6f522d781c605a70078dfbcbe9853a35817977f867d7d61` (new prefix). The GCS copy was re-downloaded and compared; the tar equals the staged tree.
- **Scripts.** `logs/nav_explore/bA_v6cf/{env.sh,dry.sh,submit.sh}`, generated by `stage/nav_x6/make_x6_job.sh`.
- **Dry run.** `stage/nav_x6/dry_x6.sh` passed at 03:54:22 ET (`dry_check_x6.txt`): no new job, last `--time=02:20:00`, `--hold`, and the checked env.
- **sbatch line:** `sbatch --parsable --job-name=a15_cot_apnav --partition=advanced --qos=adv_4gpu_qos --nodes=1 --ntasks=1 --mem=512G --account=mt01 --gres=gpu:4 --cpus-per-task=64 --time=1-00:00:00 --no-requeue --output=/tmp/a15_cot_apnav_%j.out --error=/tmp/a15_cot_apnav_%j.err --export=ALL -J a15_navx_bA_v6cf -p advanced --qos=adv_4gpu_qos --gres=gpu:4 --cpus-per-task=64 --mem=512G --time=02:20:00 --no-requeue --hold --wrap <payload>`.
- **Limit.** 300 x 12 s = 60 min, plus about 20 min of staging, validation and export (X2 took 56:31 for 300 steps at 8.77 s), plus 60 min spare = 140 min.
- **Run.** RUN_ID `nav_e2e_N0_v6cf_kf4_win60_cf8w4_s17_k300`; the output prefix was empty.
- **Submission.** Submitted once with `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < logs/nav_explore/bA_v6cf/submit.sh` -> `179078`.

## Detached processes (setsid nohup; none releases, cancels or changes a job; none deletes)
| pid | script | status | ends when |
|---|---|---|---|
| 3807168 | `stage/nav_x6/watch_x6.sh 179078` (copy of X5's watch) | `logs/nav_x6/x6_watch_status.txt`; writes `JOB_RUNNING x6`, completion or `TRAIN_FAILED x6 <state>`, then `WATCH_EXIT` to `logs/nav_x6/status.txt` | the job ends, or 4 ssh failures in a row, or 40 h pending |
| 3810611 | `stage/nav_x6/submit_queue_x6.sh` (copy of X5's) | `logs/nav_x6/submit_queue_x6_status.txt`; `TRACES_SUBMITTED x6` lines | three traces `nav_x6t_p{0,1,2}_gen` submitted (gated by `go_x6.sh` on the GCS marker, steps 300 and the bundle files; fewer than 5 of our `general` jobs); starts `stage/nav_x6/watch_x6_trace.sh` (`logs/nav_v5_trace/x6_trace_watch_status.txt`) |
| 3810610 | `stage/nav_x6/probe_queue_x6.sh` | `logs/nav_x6/probe_queue_status.txt`; `PROBES_ARMED x6` | probe `x6` submitted through `stage/nav_x4/probe/{make_probe_job,go_probe,watch_probe}.sh`, with weights from X6's `run_summary.json` |
| 3810612 | `stage/nav_x6/finish_probes_x6.sh` | `logs/nav_x6/finish_probes_x6.log`; one `PROBE_RESULT x6 ...` line (against s1250, t300, x2 and x5 when fetched) in `logs/nav_x6/status.txt`; read-out `logs/nav_x6/probe_readout_x6.txt` | the probe ends or is given up |

**Trace jobs.** Built in `logs/nav_v5_trace/nav_x6t_p{0,1,2}_gen/`; they differ from X5's only in the bundle, run id, output prefix (`.../eval/diag_N0_x6_caldev_trace/`, empty) and job name. A gated-demo dry run of p0 passed at 03:57:48 ET.

## Cross-check: Codex gpt-6.2-astra, high effort, read-only, under lanemsg `spatial_v2_v11/nav_x6_codex` (`stage/nav_x6/codex_read/final_x6_v1.md`, verdict FIX-FIRST)
1. **MAJOR: G5 for forward labels tested the bearing before the step, not after it.** I agree. 5 of the 76 forward items have a post-step bearing of 15.1-17.2 deg (`6696/22`, `600/38`, `6610/26`, `10219/50`, `10695/31`). Their labels are the probe's rule from the frame's pose (bearing 13.1-14.9 deg), and forward still shortens the distance to c', which meets the brief's "heads toward" test. They are 0.3% of the items, at most about 3 of the 600 draws. **I kept job 179078 and did not resubmit.** A rebuild would change 5 items, and cancelling would also fire the watch's failure line, which ends the trace and probe queues.
2. **MINOR: the shortcut risk.** Frames after t_b train a recovery move from a choice already visible in the history, and a partner's earlier landmarks may contradict that history. A policy could learn "instruction mismatches history -> turn", since 1,592 of the 1,668 labels are turns.
   - The recovery label is intended: the twin makes the frame alone uninformative.
   - Left and right are balanced (799/793), so the direction still has to come from the instruction or from the visible layout.
   - This can inflate the probe. **Reading rule:** compare turn-taking at the decision frames under the matched partner's instruction with turn-taking under the probe's other-scene instruction (sweep rows at the same frames). If the two are equal, the effect is mismatch detection, not route reading, and the closed-loop trace decides.
3. **MINOR: window draws shift for on-policy items too**, not only for demonstrations. I agree. The design note understated it. The arms are recipe-matched, not bitwise paired (as for X4).
4. **MINOR: runtime does not prove that `next` lies on the partner's path.** I agree. The builder checks node order from the R2R reference paths, the reviewer confirmed that selection, and the launcher pins the table digest.
5-7. **Notes.** The pose, sign, action ids and splits check out. A pair takes 80-100% of its own micro-batch's move loss (by design). Draws are with replacement, so the design's phrase "every valid partner instruction is used" overstates: about 449 of the 1,149 frames get drawn in 300 steps. With the feature off, the base path is unchanged. The X6 env sets `CF_MOVE_WEIGHT=4` explicitly.

## Not determined
- Whether X6 runs tonight: this depends on the orchestrator's release and the 4-GPU order (X5 is 179072, ahead of it).
- Whether a probe gain at decision points comes from reading the route or from detecting a mismatch (cross-check item 2; see the reading rule).
- The run's real step time with pairs. A pair adds no samples, so it should match X2's.
- That every table frame matches its shard file on Orchard. 146 of the 1,149 frames were checked against local files; the rest were checked against the training summary built from the same shards. The trainer re-derives every item at start and refuses the whole table on any mismatch, so the failure mode is a stop at start, not a wrong label.

## Remaining steps by hand (once events arrive in `logs/nav_x6/status.txt`)
1. **Traces.** When `logs/nav_v5_trace/x6_trace_watch_status.txt` says `all three terminal; all COMPLETED=1`, run `bash stage/nav_x6/fetch_results_x6.sh nav_x6t_p0_gen nav_x6t_p1_gen nav_x6t_p2_gen`. On an infrastructure failure, resubmit once with `bash stage/nav_x6/go_x6.sh nav_x6t_p<k>_gen submit`, then restart `stage/nav_x6/watch_x6_trace.sh x6`. On a parity failure, stop.
2. **Read-out against X2** (the arm X6 differs from in one change; fetch X2's results first with `fetch_results_x23.sh`):
   ```
   /scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -I -B stage/nav_v5_trace/readout_x23.py \
     --trace logs/nav_v5_trace/results/nav_x6t_p{0,1,2}_gen \
     --reference logs/nav_v5_trace/results/nav_x2t_p{0,1,2}_gen/episodes.jsonl --ref-label x2 \
     --json logs/nav_x6/readout_x6_vs_x2.json | tee logs/nav_x6/readout_x6_vs_x2.txt
   ```
   Repeat with X5's results (`--ref-label x5`) for the X6-versus-X5 comparison. Paired outcomes: `stage/nav_v5_trace/paired_outcomes_t300.py --cand <X6's three episodes.jsonl> --ref <X2's>`.
3. **Probe.** `PROBE_RESULT x6 ...` arrives by itself. By hand: `bash stage/nav_x4/probe/fetch_probe.sh x6`, then `python -I -B stage/nav_x4/probe/readout_probe.py s1250 t300 x2 x5 x6`. Judge against the success and kill rule above, then apply the reading rule of cross-check item 2.
4. **If X6 is cancelled or resubmitted by anyone**, restart the watch with the new id: `setsid nohup bash stage/nav_x6/watch_x6.sh <jobid> > logs/nav_x6/watch_x6.nohup2 2>&1 < /dev/null &`. If the watch has already written `TRAIN_FAILED x6`, the two queues will have exited: rebuild them under new names that gate on the new id's events.

## Files
- `stage/nav_x6/`: the design, the table builder and table, `code_v6cf/` (tree), `v6dec_extract/` (base), the tar and its `.sha256`, the diffs, `build_tar.sh`, `make_x6_job.sh`, `dry_x6.sh`, `watch_x6.sh`, `make_trace_job_x6.sh`, `go_x6.sh`, `submit_queue_x6.sh`, `watch_x6_trace.sh`, `fetch_results_x6.sh`, `probe_queue_x6.sh`, `finish_probes_x6.sh`, `tests/` and `codex_read/`.
- `logs/nav_x6/`: status file, tests and the logs of the detached processes. `logs/nav_explore/bA_v6cf/`: job scripts, dry check and submission. `logs/nav_v5_trace/nav_x6t_p{0,1,2}_gen/`: trace job dirs.
- Test data: `/scratch/jjyeung/nav_x6_tests_20261202/` on trinity-2-18 and trinity-2-28.
