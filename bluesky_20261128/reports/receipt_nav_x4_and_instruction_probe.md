# Receipt: combined navigation arm X4, instruction-use probe, and training changes that could force instruction use

Lane `spatial_v2_v11/nav_x4_combined_and_instruction_probe`, trinity-2-18, 2026-12-01 23:05 ET to 2026-12-02 00:10 ET. Paths are relative to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`; status lines in `logs/nav_x4/status.txt`.

## Status at hand-back
- **X4 is built, tested and cross-checked; it is not submitted.** The orchestrator's 00:00 ET ruling asked this lane to submit the 300-step script. The permission classifier refused that command ("Destructive or Unwanted Actions"), and nothing was retried. Refused command: `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_explore/bA_v6comb/submit.sh`, then `scontrol release <jobid>` (the script submits held). A detached watchdog waits for that job by name in case another session submits it (see A.7).
- **The two probe jobs are submitted and pending.** 178986 (step 1250) and 178992 (v5 on-policy fine-tune) are on `general`, held by `QOSMaxJobsPerUserLimit`: another lane has a `general` job running under this user. They have not run, so there are no instruction-use numbers yet. A detached finisher appends one `PROBE_RESULT` line per bundle to `logs/nav_x4/status.txt` when both jobs end (see B.4).
- **The cheapest instruction-use change is built as X5**, held and not submitted (C).

## A. Combined arm X4

### A.1 Why the trainer refused, and what the check protects
The launcher (`orchard_train_nav_vla.sh`, v6d = the code X2 and X3 run) stages every URI in `ONPOLICY_SHARDS_GCS` and checks their **union** against the frozen manifest `r2rce_train_onpolicy_v5_manifest.json` (150 training episodes in 45 training scenes). The union may contain no duplicate, no missing episode and no extra episode. The v5 set (`nav5_collect_s0-2`) and the DART set (`dart_t0-2`) each cover the same 150 episodes. Together, every episode appears twice, so the check refuses them. The actual v6d check, run on the real shards, fails with `AssertionError: duplicate on-policy episodes ['10131', ...]` (`logs/nav_x4/tests/test_x4_local_v2_run1.log`).

The check protects three things:
1. **Held-out leakage.** The union must equal a manifest drawn from training scenes only. The dataset also refuses on-policy episodes outside the allowed scenes and any episode in a blocked evaluation scene. The trainer requires all five `train_cal_dev` scenes to be excluded.
2. **Double counting.** A shard staged twice would double its episodes' draw rate.
3. **Incomplete collections.** A missing slice is refused.

There is no index collision. The dataset keys episodes by position and caches them by position; each URI is staged into its own directory.

### A.2 The change (smallest form that keeps those protections)
The launcher now accepts a second shard set: `ONPOLICY_B_SHARDS_GCS` with `ONPOLICY_B_BATCH_FRAC`.
- Each set is checked on its own with the unchanged rule: its union must equal the manifest, with no duplicate, nothing missing, nothing extra and follower failures at most 5%.
- An episode id may repeat across the two sets, but a staged shard may not repeat.
- The trainer receives `--onpolicy-b-shard-dirs` and `--onpolicy-b-batch-frac`.
- The dataset appends set 1 after set 0 in the on-policy tail and tags every sample (`sample_onpolicy_set`). Set 1 goes through the same scene refusals and the same label code as set 0.
- `OnPolicyMixStepSampler` draws set 1 from its own pool, a fixed number per micro-batch. With no set 1, it makes the v5 draws exactly, draw for draw.

Code: `stage/nav_x4/code_v6comb2/`, with diffs `stage/nav_x4/nav_e2e_code_v6comb2_vs_v6d.diff` (3 files, 395 lines) and `..._vs_v6comb.diff` (v1 to v2). The tar is `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_x4/code/nav_e2e_code_v6comb2.tar.zst`, sha256 `7a29fa5ed58de3f2eef81ba8137fc910f1206f2b6a85dd40d0e6358cae3ba99a`; the GCS copy was re-downloaded and its hash checked. The v1 tar, `nav_e2e_code_v6comb.tar.zst` (`e8a1abaa...`), is superseded and was never used.

v2 adds hardening after the cross-check (A.5), all applied when two sets are used:
- DONE.json sha256 pins are required for all six shards. A pin fixes every file hash.
- Every episode file named by the index must be hashed in DONE.json and must lie inside the shard.
- Each episode's scene must equal the manifest's id-to-scene map.
- Each shard must record this manifest's sha256 and split key.
- The shipped evaluation blocklist must hash to the digest the manifest records.
- No episode-file digest may repeat across shards.
- `PYTHONOPTIMIZE` is unset before the checks.
- A set-B share without set-B URIs is refused, and so are set-B URIs without a share.
- URI lists are parsed once, with globbing off, and must be plain `gs://` URIs.
- The dataset refuses non-finite or negative geodesic distances on usable states. All 44,887 states are finite.

### A.3 Batch composition (fixed 2026-12-01 23:13 ET, before any X2 or X3 result; `stage/nav_x4/x4_batch_composition.txt`)
At 23:13 ET, X2 (178970) and X3 (178971) were both PENDING and had never started. Each micro-batch is:
- 2 samples from the v4 demonstration stream, unchanged from X2 and X3: demonstrations, with wall-recovery frames mixed into 18% of its non-STOP slots, quota 1:9:3:3;
- 1 v5 on-policy state;
- 1 DART recovery state.

Per optimizer step that is 32 + 16 + 16 samples. Reasons:
- The demonstration half matches X2 and X3: same sampler, same seed, the same demonstration draws in the same order (tested).
- The two sources get equal shares because each targets a failure that still binds, and nothing yet says which matters more. v5 states carry escape from being stuck (38% blocked forwards). DART states carry goal-region and past-goal states (29% STOP targets).
- Exact per-micro-batch counts mean neither source can be starved.

The cost: at 300 steps each source gets half the draws it gets in its own arm. The 600-step script restores the per-source count.

The arms are recipe-matched, not bitwise paired: the history-window draws follow the item sequence. They differ from X2 and X3 only in the data mix, the code tar (the single-set path is identical), `--hold`, the time limit, and the extended environment scrub.

### A.4 Checks (all pass)
- **Real shards, trinity-2-18** (`stage/nav_x4/tests/test_x4_local_v2.py`, log `logs/nav_x4/tests/test_x4_local_v2_run1.log`):
  - The per-shard hashes and the six pins pass; a wrong pin is refused.
  - A path outside the shard, an incomplete set, a doubled set, a mixed set with duplicates, a relabelled scene, another evaluation blocklist and re-indexed copies of the same files are all refused.
  - The tail is set 0 then set 1 (22,387 v5 states, then 22,500 DART states).
  - 150 items per source match their own episode file: frames by the causal rule, action, remaining distance = geodesic, STOP target. Demonstration move weight is 4 only on turn-change frames.
  - Without set B, the dataset equals v6d item for item.
  - Over 4 ranks × 302 steps, every micro-batch is 2 + 1 + 1, the demonstration half keeps the exact 1:9:3:3 quota, and its draws are identical to X2's. The sampler's refusals hold.
- **The launcher's real staging block, run verbatim with a fake gcloud on the real shards** (`stage/nav_x4/tests/test_x4_launcher_block.sh`, log `logs/nav_x4/tests/test_x4_launcher_block_run1.log`):
  - The X4 configuration passes, with 6 pins, scenes equal to the manifest, and 300 distinct episode files.
  - It refuses a share without URIs, URIs without a share, missing pins, a wrong pin count, a wrong pin and a glob URI.
  - With `PYTHONOPTIMIZE=1` a doubled set is still refused; v6d accepts it, which is the `-O` hole that X2 and X3 still have.
  - The X2-form trainer flags equal v6d's.
- **The generated `env.sh` values through the same block**: both scripts pass.
- **End-to-end trainer, trinity-2-28** (p1cpu, tiny Qwen3.5, FSDP2 on 2 CPU ranks; `logs/nav_x4/tests/test_x4_cli_run3_v2code_summary.txt`):
  - A 2-step fine-tune with both sets reports `per_microbatch {demo 2, onpolicy 1, onpolicy_b 1}` and the right state counts, and exports a final bundle (cold reload verified).
  - The X2 form is unchanged.
  - Four CLI refusals hold.

### A.5 Cross-check (Astra 6.2 on the NV gateway, high effort, read-only; served model verified)
Output: `stage/nav_x4/codex_read/astra_run/result.md`. The Codex CLI was over quota until 01:12 ET. **Verdict: BLOCKER.**

**Main objection.** The scene guard checks the shard index, not the payload. Held-out frames mislabelled as an allowed episode could reach training through either set. Astra notes this weakness is inherited from v6d and is no evidence that the six shards leaked.
**Answer.** I agree with this objection. v2 pins the six audited DONE.json files (so every payload hash is fixed) and adds the scene, manifest and blocklist checks (A.2). One gap remains. A pin authenticates bytes, not what they show. That the frames are training-scene frames rests on the collection audits: DART frames match the stored training frames at 43.7-44.9 dB, and both collections were scene-checked.

The other findings:
- **Distinct hashes ≠ distinct collections.** Fixed: payload digests must be distinct across shards, and the per-set pins fix each set's role.
- **Asserts vanish under `-O`.** Fixed.
- **A B share without B URIs silently trains 3/1/0.** Fixed.
- **A non-finite geodesic would become a 0 m target.** Fixed.
- **Notes accepted:**
  - The 50% is "demonstrations plus wall-recovery frames", not pure demonstrations.
  - The arms are recipe-matched, not bitwise paired.
  - The 600-step run is a separate experiment: its cosine schedule spans 600 steps and its best-export points are 250, 500 and 600.
  - Neither time limit is tight.
- **Not changed:** the inherited `<= 5%` follower-failure threshold against its `< 5%` comment; every set has 0 failures.

A Codex gpt-6.2-astra re-read of v2 is scheduled detached for 01:16 ET (`stage/nav_x4/codex_read/run_x4_codex_v2.sh`). Read it with `cat stage/nav_x4/codex_read/final_x4_v2.md`; start and end lines are in `stage/nav_x4/codex_read/started.txt`. I have not seen its result.

### A.6 Submit scripts (built; X4 300 steps was refused by the classifier; nothing submitted)
- **300 steps:** `logs/nav_explore/bA_v6comb/submit.sh` (sha256 `278f93e38fcbad61...`). RUN_ID `nav_e2e_N0_v6comb_kf4_win60_s17_k300`; `advanced`, 4 GPUs, `--hold`, `--time=03:00:00`.
  - Time limit: 300 steps × 12 s = 60 min, plus about 15 min of staging, validation and export (v5 took 14 min over 46 min of steps), plus 60 min spare = 135 min, under 180.
  - Fresh dry check PASS at 23:59:57 ET (`dry_check_x4.txt`); the output prefixes were empty.
- **600 steps:** `logs/nav_explore/bA_v6comb_k600/submit.sh` (`78db7261f6170fa6...`), `--time=04:00:00`. 120 + 18 + 60 = 198 min, under 240. Dry check PASS 23:51:59 ET. The orchestrator said not to submit it.
- **Commands** (re-run the dry check first):
  1. `bash stage/nav_x4/dry_x4.sh bA_v6comb 300 03:00:00`
  2. `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < logs/nav_explore/bA_v6comb/submit.sh`
  3. `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release <jobid>'`

  For 600 steps, use `bA_v6comb_k600` with `600 04:00:00`.

### A.7 Watch and trace for X4 (built, not submitted)
- **Watchdog.** `stage/nav_x4/watch_x4.sh` runs detached (pid 3536284; status `logs/nav_x4/x4_watch_status.txt`, last line `WATCH_EXIT`).
  - It looks for a job named `a15_navx_bA_v6comb` in this user's queue every 120 s, and gives up after 10 h.
  - Once it finds one, it appends to `logs/nav_x4/status.txt`: `X4_SUBMITTED <jobid> ...`, then `<date> <time> EST JOB_RUNNING x4 <jobid>`, then `<date> <time> EST TRAIN_COMPLETE x4`.
  - It then tracks step, step time, the projected end against the 3 h limit, the on-policy staging lines, tracebacks and stalls.
- **Trace tooling.** Copies of the X2/X3 lane's tools, with new names, job directories under `logs/nav_x4/trace/` and a new output prefix `gs://.../eval/diag_N0_x4_caldev_trace/`:
  - `stage/nav_x4/trace/make_trace_job_x4.sh`, `go_x4.sh`, `watch_x4_trace.sh`, `fetch_results_x4.sh`, `readout_x4.py`;
  - the gate is the unchanged `stage/nav_v5_trace/gate.sh`;
  - six job directories, `nav_x4t_p{0,1,2}_{gen,pre}`: v5t2 evaluator, 200 steps, STOP suppressed, 4 parity episodes, 58 min.
  - A gated-demo dry run of `nav_x4t_p0_gen` passed. The real gate refuses until X4's `TRAIN_COMPLETE` exists.
- **Per-step commands once `TRAIN_COMPLETE x4` appears:**
  1. `bash stage/nav_x4/trace/go_x4.sh nav_x4t_p0_gen submit`, then the same for `p1_gen` and `p2_gen`. Each call gates on the marker (steps 300, final_bundle files), counts this user's `general` jobs (refuses at 5), dry-runs, submits, and records the id in `logs/nav_x4/trace/jobs_x4.txt`. If `general` is full, use the `_pre` twin of a position, never both twins.
  2. `setsid nohup bash stage/nav_x4/trace/watch_x4_trace.sh > logs/nav_x4/trace/watch.nohup.log 2>&1 < /dev/null &` (status `logs/nav_x4/trace/x4_trace_watch_status.txt`).
  3. On a parity failure, stop. On an infrastructure failure, resubmit once with the same command (`stage/nav_v5_trace/RUNBOOK.md` step 5).
  4. `bash stage/nav_x4/trace/fetch_results_x4.sh nav_x4t_p0_gen nav_x4t_p1_gen nav_x4t_p2_gen`
  5. Against step 1250: `/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -I -B stage/nav_x4/trace/readout_x4.py --trace logs/nav_x4/trace/results/nav_x4t_p0_gen logs/nav_x4/trace/results/nav_x4t_p1_gen logs/nav_x4/trace/results/nav_x4t_p2_gen --json logs/nav_x4/trace/readout_x4.json | tee logs/nav_x4/trace/readout_x4.txt`
     Against v5: add `--reference logs/nav_v5_trace/results/nav5t_t300_p0_gen/episodes.jsonl logs/nav_v5_trace/results/nav5t_t300_p1_gen/episodes.jsonl logs/nav_v5_trace/results/nav5t_t300_p2_gen/episodes.jsonl --ref-label v5` and write `readout_x4_vs_v5.{json,txt}`.
     Against X2 or X3: their `logs/nav_v5_trace/results/nav_x{2,3}t_p*_gen/episodes.jsonl` with `--ref-label X2` or `X3`.
  6. The instruction probe on X4: `bash stage/nav_x4/probe/run_probe.sh x4 gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v6comb_kf4_win60_s17_k300/final_bundle <bundle_sha256 from its run_summary.json>`

## B. Instruction-use probe

### B.1 Design
One 1-GPU job on `general` with a 30-minute limit: the corrected-frame (v5t2) evaluator with a probe hook. Code tar `gs://.../nav_x4/code/nav_e2e_code_v5t2_instrprobe2.tar.zst`, sha256 `5ddc730045570d9ea74259e67042301b77216e6ced7f7c7322e10827aa8c274c`; diff `stage/nav_x4/nav_e2e_code_v5t2_instrprobe2_vs_v5t2.diff`.

Before the policy worker loads, `navx_instrprobe.py` does the following:
- It checks that the weights hash to the pinned value.
- It loads the bundle as the worker does (bf16).
- It runs all 84 `train_cal_dev` ground-truth trajectories (4,840 frames, from the training shards, i.e. the corrected frame pipeline). Each frame runs under its own instruction and under a partner's instruction, batched within an episode with no padding.
- Partners come from a fixed seeded permutation. Scenes and episodes are put in a seeded order (seed 20261201), and each episode takes the instruction 42 places further on. That shift exceeds the largest scene (20 episodes), so no partner shares a scene or a route, and none is a paraphrase.
- At the 27 matched-branch pairs (46 directed instances, all of which imply different moves), it runs the frame nearest the node, ±2, with the own and the partner's instruction.

Read-outs:
- the share of changed move decisions, by quarter, at turn starts and elsewhere, with 95% CIs over episodes;
- the stop-logit change, and near-1 m AUROC with each instruction;
- at decision points, P(own branch | own), P(own branch | swapped), the share of instances whose move preference shifts toward the partner's branch, and the share whose subgoal shifts toward it.

After the evaluator's own 4-episode parity check passes, the same swap is replayed through the evaluator's input path (Habitat 512 px, the training frame pipeline, the IPC worker) and compared frame by frame. That shows whether the 84-trajectory numbers hold on the evaluator's path. The reading rules were written before submission (23:40 ET): `stage/nav_x4/probe/PRESTATED.txt`.

Local test on the real 84 episodes with stub policies (`logs/nav_x4/tests/test_instrprobe_local_run1.log`):
- an instruction-blind stub gives exactly 0 on every change measure;
- an instruction-sensitive stub gives 0.53;
- synthetic decision-point rows score a follower at 1/0/1 and a blind policy at equal rates;
- the evaluator-side swap replay against a fake env and client passes the parity bars with flag agreement 1.0.

### B.2 Jobs
| bundle | job | state at 00:03 ET |
|---|---|---|
| step 1250 `best_bundle` (weights `7bf83fe6...`) | 178986 `a15_x4ip_s1250` | PENDING (QOSMaxJobsPerUserLimit) |
| v5 on-policy `final_bundle` (weights `6fa81586...`) | 178992 `a15_x4ip_t300` | PENDING (QOSMaxJobsPerUserLimit) |

Both were submitted 23:41-23:42 ET, after counting this user's jobs on `general` (1, then 3). Self-checking dry runs passed. Watchdog: `stage/nav_x4/probe/watch_probe.sh` (pid 3435923; status `logs/nav_x4/probe_watch_status.txt`; it polls once a minute until each job has run and printed its RESULT line; last line `WATCH_EXIT`).

### B.3 Numbers
**Not yet measured:** neither job had started at hand-back.

### B.4 Reading the pending results
- **Automatic.** The detached finisher `stage/nav_x4/probe/finish_probes.sh` (pid 3538736) waits for the watchdog's `WATCH_EXIT`. It then fetches both results, writes `logs/nav_x4/probe_results/readout_s1250_t300.{txt,json}`, and appends `PROBE_RESULT s1250 ...` and `PROBE_RESULT t300 ... vs s1250: change <diff> [CI]` to `logs/nav_x4/status.txt`.
- **By hand:**
  1. `bash stage/nav_x4/probe/fetch_probe.sh s1250; bash stage/nav_x4/probe/fetch_probe.sh t300`
  2. `/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -I -B stage/nav_x4/probe/readout_probe.py s1250 t300`
- **If a job fails on infrastructure** (node /tmp, preemption), resubmit once: `bash stage/nav_x4/probe/go_probe.sh <s1250|t300> submit`, then restart the watchdog with the new id: `setsid nohup bash stage/nav_x4/probe/watch_probe.sh logs/nav_x4/probe_watch_status.txt <jobid>:<name>`.
- **One-command recipe for the X2, X3, X4 and X5 lanes:** `bash stage/nav_x4/probe/run_probe.sh <name> <bundle gs:// uri> <weights sha256>`. It builds the job, counts jobs, dry-runs, submits and starts a watchdog; then run `fetch_probe.sh <name>` and `readout_probe.py s1250 t300 <name>`.

## C. Training changes that could force instruction use (ranked; criteria stated now, before any test)
Decision frames, from files only (`stage/nav_x4/c_decision/make_decision_frames.py`, table sha256 `8f3b3cb1...6d2`): in the 998 training episodes of the 10% subset, 548 of 3,966 interior path nodes (13.8%) are same-arrival-edge decision points. That gives 486 episodes and 2,899 frames (5.0%; 880 of them turn frames). 61 episodes share a start pose with a different first move.

| rank | change | evidence | cost | cheapest kill test | success (stated now) |
|---|---|---|---|---|---|
| 1 | **Counterfactual-instruction labels at decision points**: frames near a decision node of episode e, given the partner's instruction (the partner arrived the same way and left differently), labelled with the move toward the partner's next node (yaw rule, ±15°); remaining-distance, subgoal and STOP targets masked; mixed into the demonstration stream (e.g. 1 of 16 slots). The same frames get different labels depending only on the instruction, so neither memorizing the history nor the forward prior can fit them. | F3 (2.2% of turn-start decisions change); F8 (decision points exist in the subset, yet the head ignores the instruction); F11 (nothing masks the instruction from the head) | no new data; about 150 lines (item type, label table from files, sampler mix) plus tests; 300-step fine-tune ≈ 4 GPU-h; probe 0.5 GPU-h | head-only version on frozen step-1250 taps (1 GPU, about 40 min, the P-H pattern), then the probe's decision-point test | dpref > 0 on ≥ 0.70 or subgoal toward the partner ≥ 0.70 at train_cal_dev decision points, and P(own|own) − P(own|swapped) ≥ 0.20; kill: both ≤ 0.55; closed-loop oracle within −3 of its base arm |
| 2 | **Decision-frame weighting, BUILT as X5** (`logs/nav_explore/bA_v6opdec/`): X2 exactly plus move-loss weight 8 on demonstration decision frames (others: keyframe 4) | F8 frames get a larger gradient | no new data; built: tar `nav_e2e_code_v6dec.tar.zst` sha256 `25e87c42718a344322fd9bbd40d74587724dd56d89d0313b7de5562217521d9b`; ≈ 4 GPU-h + probe + 1.5 GPU-h trace | the probe on X5's bundle against X2's, same frames and partners | dpref > 0 ≥ 0.70 or toward ≥ 0.70, and the turn-start change share up ≥ 0.05 over X2 (CI excludes 0); kill: dpref and toward both ≤ 0.55; closed loop not below X2 − 3 (oracle, SR). Weakness: histories differ before the arrival edge, so the model can fit these frames by remembering the earlier route |
| 3 | **Full training split** (about 2.2× the decision points: 29.8% of interior nodes, 76% of episodes have one) | F8 | needs data: render the other ~9,000 training-scene episodes through the training frame pipeline (the CPU collector on trinity-2-28 handles about 22,500 states in 6 min, so about 2-3 h for ~520k frames, then about 8 GB to upload), then a fine-tune | the plan's rank-7 pilot (more routes vs more draws at fixed updates), plus the probe | more routes beat more draws by ≥ +4 oracle and ≥ +3 SR, and the probe's decision-point bars as in rank 1 |
| 4 | **Instruction-after-frames read-out** (retrain from base) | F11 (frame tokens see the instruction only through causal attention) | about 14 GPU-h | P-H's tap-sensitivity read-out (built, never run) | only if ranks 1-3 fail and the frame tokens barely change with the instruction |

X5 details:
- Checks: on real data, demonstration decision frames get weight 8, other turn-change frames 4, everything else 1, on-policy states 1; with the weight off, items equal X4 v2 (`logs/nav_x4/tests/test_x5_local_run1.log`). The tiny-model CLI run passes, and a table naming episodes the run does not train on is refused (`test_x5_cli_run1_summary.txt`). The launcher refuses a table whose sha256 differs from the pin.
- Script: dry check PASS 23:59 ET (`dry_check_x5.txt`), `--hold`, `--time=03:00:00`. Commands: `bash stage/nav_explore/dry_submit.sh bA_v6opdec dry`, then `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < logs/nav_explore/bA_v6opdec/submit.sh`, then `scontrol release <jobid>`. It is for the orchestrator; this lane never submits it.

## Not determined
- The instruction-use numbers for step 1250 and for the on-policy fine-tune, and so whether on-policy training changed instruction use: both jobs were queued and had not started.
- Whether X4 runs tonight: the classifier refused the submission.
- The Codex re-read of v2, scheduled for 01:16 ET.
- Whether decision weighting (X5) can force instruction use when histories differ before the decision node.
- That pinned shard bytes show training-scene content: this rests on the collection audits, not on a check at training time.

## Files
- `stage/nav_x4/`: `code_v6comb{,2}/`, `code_v6dec/`, `probe_tree{,2}/`, `probe_code/`; tars with `.sha256` and diffs; `x4_batch_composition.txt`; `make_x4_job.sh`, `make_x5_job.sh`, `dry_x4.sh`, `build_tar.sh`, `fetch_v5_shards.sh`, `watch_x4.sh`; `tests/`; `codex_read/`; `c_decision/`; `probe/` (make, go, watch, fetch, read-out, summary, finisher, recipe, PRESTATED); `trace/`.
- `logs/nav_x4/`: status, watch files, tests, probe job directories, `trace/`.
- `logs/nav_explore/`: `bA_v6comb/`, `bA_v6comb_k600/`, `bA_v6opdec/`.
- GCS, new prefixes only: `nav_e2e_vla/nav_x4/code/` (5 tars); `nav_e2e_vla/nav_x4/instrprobe/{s1250,t300}/` (on completion).
- Test data: `/scratch/jjyeung/nav_x4_tests_20261201/` on trinity-2-18 and trinity-2-28 (the v5 shard copy is 325 MB).
