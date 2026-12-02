# Navigation re-plan after six closed-loop arms: noise floor, full-split data, the full-split recipe, synthesis

Lane `spatial_v2_v11/nav_replan_after_six_arms`, trinity-2-18 (render on trinity-2-28), 2026-12-02 from 13:28 EST.
Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Events: `logs/nav_replan/status.txt`.
Every number comes from training files or the 84 held-out training-scene episodes (`train_cal_dev`). Unseen-environment
splits were read only by the disjointness check, as scene lists (the g4 split manifest's, and the R2RIE list file's scene
counts); no unseen trajectory, frame or label was used, measured or tuned on.

## Status
- **Noise floor:** X2b (X2 with seed 18) is built, dry-checked and held for submission (`X2B_READY`); its traces, probe and
  read-out are wired to start by themselves; the reading rule is fixed. Not submitted (the 4-GPU partition is committed
  until about 20:30 ET).
- **Full-split data:** done. 9,001 episodes (525,168 frames, 3,327 routes) of the 56 training scenes rendered on a Trinity
  CPU, verified, uploaded and checked object by object: `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_replan/fullsplit_rest56_v1/`
  (`FULLSPLIT_DONE` 14:40 EST; SHA256SUMS ccb2751e...). The first verify failed its own no-blank-frame bar; the dark frames
  are poses the GPU-rendered 10% data share, and the rule was amended after the failure (section 2).
- **Recipe FS1:** fixed, code tar built and tested, job script built and dry-checked (section 3); not submitted; its
  traces, probe and verdict are wired like X2b's.
- **Synthesis:** six arms done (section 4); X7's closed-loop read-out had not landed at hand-back (its last trace job was
  running), so its row and the final choice between the two next changes wait for a later lane.
- **Cross-check:** Astra 6.2 on the NV gateway (Codex was at its usage limit): FIX-FIRST; every finding answered, all but
  one fixed before any run (the waiters still follow the first job of their name; section 8). Main objection: one seed
  pair cannot calibrate a significance bar; MRD is now a descriptive seed gap, and near-boundary results trigger another
  seed.

## 1. The noise floor

### X2b: X2 again with seed 18
- **Submit (held):** `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_explore/bA_v6op_s18/submit.sh`,
  then `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release <jobid>'`. Re-check first with
  `bash stage/nav_replan/x2b/dry_x2b.sh` (PASS 13:48 EST; again 14:20 EST with the GCS tar's bytes and `.sha256` checked).
  Not submitted by this lane.
- **Identity with X2.** `stage/nav_replan/x2b/make_x2b_job.sh` builds `env.sh` from X2's (`logs/nav_explore/bA_v6op/env.sh`,
  job 178970) by four exact substitutions: `SEED=17 -> 18`; run id, output and live-log prefixes `..._s17_k300 -> ..._s18_k300`;
  job name `a15_navx_bA_v6op -> a15_navx_bA_v6op_s18`; `--time=05:00:00 -> 02:20:00` plus `--hold` (X2 ran 56:31). The dry
  check reverses the four and compares byte for byte with X2's `env.sh`, and compares the helper block after `env.sh` with
  X2's `submit.sh`: both identical. Same code tar (`nav_e2e_code_v6_histfix.tar.zst`, c29f33b9...), init bundle (step
  1250, 7bf83fe6...), v5 on-policy shards at 0.5, `KEYFRAME_WEIGHT=4`, `HISTORY_WINDOW_MAX=60`, `HISTORY_WINDOW_PROB=0.5`,
  300 steps, warmup 15, 4 GPUs on `advanced`.
- **What the seed controls** (X2's tree, `train_nav_vla.py` / `nav_dataset.py`):
  1. the demonstration draws: `BalancedQuotaStepSampler`, `default_rng(seed + 1009 rank + 100003 epoch)` (which
     demonstration and wall-recovery frames fill the 1:9:3:3 quota slots);
  2. the on-policy draws: `OnPolicyMixStepSampler`, `default_rng(seed + 7919 + 1009 rank + 100003 epoch)`;
  3. the history-window draws: the dataset's `_window_rng`, `default_rng(seed + 1009 RANK)` (window or not at p 0.5, length
     1-60), consumed in item order;
  4. the global python / numpy / torch generators (`seed_everything(seed)`, then `seed + rank` after sharding), which
     nothing in this recipe consumes: the strict init-bundle load copies all 803 tensors (missing or unexpected keys are
     refused), so **no weight is initialised from the seed**; the policy head has no dropout module (any backbone dropout
     would follow the seed too); the DataLoader generator is unused (a sampler is given); validation uses all 4,840 frames.
  The seed does not touch the on-policy collection (the same three shard sets, collected at temperature 0 by step 1250),
  the init weights or the evaluator. GPU nondeterminism in training adds to it; X2b measures both, which is what "run the
  recipe again" means.
- **Wired, detached, by job name** (the id is unknown until someone submits): death watch `stage/nav_replan/x2b/watch_x2b.sh`
  (pid 396452; `JOB_RUNNING` / `TRAIN_COMPLETE` / `TRAIN_FAILED` in `logs/nav_replan/x2b_events.txt`); trace submitter
  `submit_queue_x2b.sh` (396478; after the GCS completion marker, three 1-GPU `general` traces `nav_x2bt_p{0,1,2}_gen`,
  byte-equal to X2's trace jobs up to names; gated-demo dry run of p0 PASS 13:49 EST); probe queue `probe_queue_x2b.sh`
  (396539) and probe finisher `finish_probes_x2b.sh` (396782; the instruction probe, read against X2's probe: the probe's
  own noise floor); noise-floor finisher `finish_x2b_v2.sh` (437224; fetch, parity check, X2b's `run_summary.json` against
  X2's in every recipe field but the seed, `readout_x23.py` against X2 with its exit code checked, then `noise_floor_x2b.py`,
  then one `X2B_READOUT` line in `logs/nav_replan/status.txt`). All waits match event lines only
  (keyword right after the timestamp) and confirm the GCS marker themselves; none gives up while the job is pending or
  running; each gives up after 72 h with no job of that name.

### Reading rule (fixed before X2b exists; `stage/nav_replan/x2b/x2b_reading_rule.txt`, sha256 fa763a33..., amended after the cross-check by `x2b_reading_rule_v2.txt`, sha256 808668dc..., still before X2b exists)
- Per episode: own rule (first p_stop >= 0.5 within 3 m), walk rule (first step with >= 8.76 m walked, within 3 m), oracle
  (any traced step within 3 m). `D = X2b - X2`, discordant wins/losses `W/L`, paired 95% interval (10,000 resamples of the
  84 episodes, `default_rng(0)`, as `readout_x23.py`).
- **Smallest difference beyond the seed gap** per metric, for two one-seed arms on these 84 episodes:
  **MRD = ceil(1.96 x max(sqrt(W + L), |D|))**. `sqrt(W+L)` is the spread of a paired count difference when the
  discordant episodes flip independently (the bootstrap's own assumption); `|D|` is a one-pair estimate of the total
  run-to-run spread, which also holds a shared shift such as a STOP-calibration change. With one pair the `|D|` term is
  crude; a third seed would tighten it. It is a descriptive bar (one pair; 84 episodes in five scenes; X2 was chosen on this
  panel), not a calibrated 95% test.
- Then every earlier arm is re-read against X2: "beyond the seed gap" only if |difference| >= MRD and its own interval
  excludes 0, otherwise "within the seed gap". If X2b - X2's own interval excludes 0, the episode bootstrap under-states run
  noise for this recipe and every verdict inside MRD is withdrawn. If a pending decision (FS1 or X7 against X2) lands within
  2 episodes of the bar, a third X2 seed (19) runs first. Guards: X2b's run summary must match X2's recipe; X2's totals
  must read 30/33/53; empty traces and duplicate rows are refused. The script was dry-tested with X5 standing in for X2b (`logs/nav_replan/tests/noise_floor_dry_test_x5.txt`).

### What exists already
- **Evaluation alone was deterministic in the one direct test.** The step-1250 bundle traced twice, by two evaluator
  builds in separate jobs, gave
  byte-identical stop traces on all 56 shared episodes (largest p_stop difference 0, outcomes 56/56;
  `reports/receipt_nav_v5_trace_s1250_baseline.md`). Re-tracing a bundle measures nothing; all arm-to-arm noise is training
  noise. The parity checks measure something else, the policy's sensitivity to the renderer: on frames rendered in the
  evaluator against the stored training frames of the same poses (45 dB), the move argmax agrees on 96-100% of parity
  frames (X2, X3, X5, X6 traces) and the STOP logit moves by a median 0.016 (step 1250's parity).
- **No same-recipe pair exists.** The closest is X5 against X2: identical draws (same seed, same data, same sampler), only a
  move-loss weight of 8 on the 5% of demonstration frames at decision points. Their gap brackets the floor from above:

| X5 - X2 | D [95%] | W / L | MRD if all of it were noise | 1.96 sqrt(W+L) alone |
|---|---|---|---|---|
| own rule | -9 [-17, -1] | 4 / 13 | 18 | 9 |
| walk rule | -5 [-12, +2] | 4 / 9 | 10 | 8 |
| oracle | -8 [-16, 0] | 5 / 13 | 16 | 9 |

  Read now against the lower bound (9 own, 8 walk, 9 oracle; interval also excluding 0): beyond it are step 1250 on all
  three (-12, -15, -16), X3 on own (-15) and oracle (-9), and, exactly at the bar, X5 on own (-9; X5 is the pair that sets
  the bound) and v5 and X6 on the walk rule (-8); within it are v5's own (-5) and oracle (+4), X5's oracle (-8) and X6's own
  (-6) and oracle (-2). Against the upper bound (18, 10, 16) only step 1250's walk and oracle gaps stay beyond it. X2b
  decides where between the two the floor lies.

## 2. Full-split data

### The episode list and its checks
`stage/nav_replan/build_fullsplit_manifest.py` (run on trinity-2-28), output
`logs/nav_replan/fullsplit/manifest/r2rce_train_rest56_manifest.json` (sha256 fcec64b9...bfc76) and `audit.txt`. The list
is every R2R-CE **train** episode whose scene is one of the 56 training scenes (the 61 train scenes minus the five
`train_cal_dev` scenes) and that `train_10pct_s0` does not hold, in ascending id order: **9,001 episodes, 56 scenes,
525,168 ground-truth frames, 3,327 routes (2,418 not in the 10% subset)**. Nothing in it was chosen by a score.

| check (all pass) | result |
|---|---|
| source file is the pinned R2R-CE train split (sha256 f411066b..., also pinned by the `train_cal_dev` manifest) | yes; ids unique |
| scenes equal the 56 training scenes (= the 10% subset's scenes minus the five held-out ones) | yes |
| overlap with the five `train_cal_dev` scenes; with the 84 `train_cal_dev` ids | none; none |
| overlap with the 10% subset's ids (and the 150 v5 on-policy ids) | none; together with the 998 they are exactly the 9,999 train episodes of the 56 scenes |
| scene overlap with `val_unseen_full` (11 scenes), `val_unseen_600_s0` (11), `rand100` (10), `test` (18), R2RIE (11) | none for each; none of those scenes is a training scene |
| official GT for every episode, strict terminal STOP | 9,001 of 9,001 |

The unseen splits enter only as scene lists (the g4 split manifest's; the R2RIE list file's scene counts, whose 11 scenes
are exactly val_unseen's); no unseen trajectory, frame or label is used. Episode ids repeat across R2R-CE splits by design, so the disjointness that matters is by
scene, which is complete. The trainer still refuses those scenes by construction: the dataset raises on any episode in an
evaluation scene of the canonical manifest and drops the five `train_cal_dev` scenes (`--exclude-scenes`); the merge
(`nav_replan_merge_shards.py`, v6fs2) refuses a rest episode in either, an id shared with the 10% set, a file whose sha256
differs from `DONE.json`, and any record of either set whose scene, trajectory or instruction differs from a frozen map of
the 10,819 official train episodes shipped in the code tar; it requires the 10% index to hold exactly the canonical 1,082
ids and the episodes the trainer keeps to be exactly the 9,999 of the 56 scenes. The verify step requires every episode to
be a train-split episode of the manifest's 56 scenes with the official GT actions.

### Rendering
- **Renderer:** the training shards' own `nav_dataset.render_r2rce_shards` (unchanged; identical in the v6 and v7 trees):
  official GT actions replayed in habitat-sim 0.2.4, 512 px RGB, PIL bilinear to 256, JPEG q90, causal proprio, 1.5 m
  subgoal. The wrapper `stage/nav_replan/render_fullsplit_cpu.py` changes only how habitat reaches a GL device: the
  evaluator's own `_HabitatGpuProxy(hs, -1)` (Mesa llvmpipe), exactly as the evaluator's `mesa` mode and the DART CPU
  collector; `CUDA_VISIBLE_DEVICES` is empty (no GPU), no model is loaded.
- **Parity smoke before the run** (six stored 10%-subset episodes, 291 frames, 4 scenes; `check_parity_smoke.py`,
  `logs/nav_replan/fullsplit/smoke/parity_smoke.json`): actions, polar validity identical; positions, headings, proprio
  and subgoal targets identical (max difference 0.0); frames PSNR median 44.4 dB, minimum 42.4 dB (bar 40 / 35; the DART
  collector measured 43.7-44.9 dB); no blank frame among those six; the verify script on the same render: forward
  endpoints equal the official GT locations (error 0.0 m).
- **Run:** trinity-2-28, 6 CPU processes x 8 llvmpipe threads (nice 10, under the 60-thread lane cap; node load 12-25 of 96
  cores), driver `stage/nav_replan/fullsplit_driver.sh` (detached; status `trinity-2-28:/scratch/jjyeung/nav_replan_fullsplit_20261202/status.txt`),
  death watch `stage/nav_replan/watch_fullsplit.sh` on trinity-2-18 (one ssh per 3 min). Rendered 13:41:49-14:16:24 EST
  (35 min, about 250 frames per second over the six processes; all six exited 0).
- **Verify:** every episode file has the renderer's eight arrays with consistent lengths, actions equal the official GT
  stream, the first position equals the start pose and every forward endpoint the official GT location (errors 0.0 m),
  9,001 episodes and 525,168 frames as the manifest says, 8,035,348,339 bytes. The first verify (14:20 EST) **failed its own
  bar "no blank frame"**: 37 frames are all black and 60 have mean intensity under 2. They are the poses, not the renderer:
  the 60 sit in 26 episodes of 9 trajectories in 7 scenes, 57 of them at steps 0-5 (start poses facing an unmeshed region)
  and 3 at a final frame; every sibling episode of the trajectory holds the identical frame; and the original GPU-rendered
  10% training shards hold the same black frames at the same poses (episode 2234, sibling of 2235 and 2236: steps 0-1 all
  black, step 2 mean 1.855 against 1.853 here; `logs/nav_replan/dark_check/`). Scanned whole, the GPU-rendered 10% set
  holds 3 dark frames (2 all black), all in that episode; X2 trained on them. The rule was then
  amended, after the failure and recorded as such (`stage/nav_replan/verify_index_fullsplit_v2.py`): a dark frame passes
  only if every sibling episode reaching that step holds a byte-identical frame, at most 100 in the set, no single-episode
  trajectory; everything else unchanged. Verify v2 passed at 14:31 EST (60 dark frames, 0 without an identical sibling, 0
  singletons).
- **Size:** 8.04 GB of episode files (15.3 KB per frame; the smoke's estimate was 7.4 GB), far under the 30 GB bar.

### Where it is
- **GCS (new prefix):** `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_replan/fullsplit_rest56_v1/`: six part tars
  `train_rest56_s0.part{0..5}.tar.zst` (episode files only, 3,592,710,623 bytes; siblings of one route compress together),
  `index.json` (training-shard schema, 9,001 episodes, 525,168 frames; sha256 4c5b42cb...), `DONE.json` (index digest and
  the sha256 of every episode file; 7ef51eae...), the manifest and its digest, `verify_report.json`, `parity_smoke.json`,
  `SHA256SUMS` (sha256 **ccb2751eb109dc3d7d4575c57a217e1fff5bfc325ae3864be0033b1cec209e59**, the digest FS1's job pins),
  and `UPLOAD_COMPLETE` last (names the same digest). Uploads are create-only at 7 MiB/s; afterwards every object's size
  and crc32c/md5 are compared with the local file: 13 of 13 equal (`logs/nav_replan/fullsplit/pack_v2/upload_check.txt`);
  `UPLOAD_COMPLETE` written 14:40:17 EST. Verify v2, pack and upload ran 14:26:58-14:40:18 EST.
- **Local:** `trinity-2-28:/scratch/jjyeung/nav_replan_fullsplit_20261202/` (`workers/w0..w5` rendered shards, `pack_v2/`,
  `dark/` dark-frame lists, logs); records copied to `logs/nav_replan/fullsplit/` on trinity-2-18. The 7-day scratch cleaner
  may take the node copy; the data are on GCS.
- **Label mix of the rest set:** STOP 9,001, forward 336,419, left 92,909, right 86,839 (64% forward, as in the 10%
  subset's 64%).

## 3. Recipe for the full split (FS1)
Fixed 14:05 EST in `stage/nav_replan/fs/fs_recipe.txt` (sha256 434eb517...) and amended after the cross-check in
`fs_recipe_v2.txt` (sha256 68e8fc68..., 14:35 EST), both before FS1 or X2b exists and before X7's closed-loop read-out (X7
is not consulted here). It is the exploration plan's rank-7 pilot, "more routes against more draws at fixed updates", with
X2 as the "more draws" arm that already exists. Strictly it tests **a larger demonstration pool** at fixed updates: routes
x3.65, instructions x10, frames x10, all new to the step-1250 init, rendered by Mesa.

| | X2 (exists) | FS1 |
|---|---|---|
| init | step 1250 (7bf83fe6...) | the same |
| updates | 300 steps x 64 samples: 32 demonstration slots (quota 1:9:3:3, wall-recovery 0.18) + 32 on-policy | the same |
| demonstration pool | 998 episodes, 57,909 frames, 912 routes; same-edge decision points 13.7% of path nodes | 9,999 episodes, about 583k frames, 3,330 routes; 29.8% |
| what 300 steps draw (the trainer's samplers replayed, seed 17, 4 ranks) | 8,073 clean demonstration + 1,527 wall-recovery + 9,600 on-policy draws; 7,513 distinct frames from 996 episodes and 910 of the 912 routes | the same slot counts; 8,019 distinct frames from 5,392 episodes and 2,943 of the 3,330 routes (3.2x the routes, 5.4x the instructions); the on-policy draws are identical |
| on-policy states | v5 shards, 150 episodes, 22,387 states, at 0.5 | the same shards (not recollected) |
| knobs, seed | KEYFRAME_WEIGHT 4, window 60 / 0.5, seed 17 | the same |
| code | `nav_e2e_code_v6_histfix` | `nav_e2e_code_v6fs2` = X2's tar + the launcher's full-split block + `nav_replan_merge_shards.py` + a frozen train map |

- **Base: fine-tune step 1250, not a retrain from the navigation parent** (Qwen3.5-9B with fresh heads, the parent of step
  1250). A retrain changes init, step count and the on-policy half together: v4 took 2,500 steps in 7:13 on 4 GPUs (9.6 s per
  step, 29 GPU-h), which on the full split is 0.27 epochs, and matching v4's 2.7 epochs would take about 24,600 steps (about
  66 h, 260 GPU-h). No on-policy data exists for a retrained policy until it is collected with that policy. A retrain is
  worth its cost only after FS1 shows the data lever moves closed loop.
- **On-policy data is not recollected for FS1**, so the on-policy half equals X2's and FS1 against X2 isolates the
  demonstrations. On-policy states on the new episodes need the policy (Orchard GPUs; the v5 collector took 3 x 1 GPU x
  about 55 min per 150 episodes). They come after FS1 passes: 450 episodes of the rest set chosen by a sha256 rule,
  collected with FS1's final bundle, then FS2 = FS1 + both on-policy sets (a new on-policy manifest and the two-set
  trainer path of v6comb2).
- **Cost:** 300 steps at X2's 8.77 s = 44 min, plus about 25 min for staging (3.6 GB of parts, 8 GB extracted and hashed,
  the merge), dataset start,
  validation and export: about 70 min on 4 H100 = 4.7 GPU-h; traces 3 x 1 GPU x about 27 min = 1.4 GPU-h; probe 0.5 GPU-h;
  total about 6.6 GPU-h. Limit 02:40:00.
- **Criteria v2** (paired against X2 on the same 84 episodes; MRD = the seed gap from X2b - X2, section 1; checked in
  this order, so they cannot overlap; the own rule is primary and oracle the reach diagnostic):

| verdict | condition | what follows |
|---|---|---|
| KILL | own-rule drop >= MRD_own or oracle drop >= MRD_oracle, with that interval below 0 | more pool hurts at fixed updates; the next arm stays on the 10% pool |
| PASS | own-rule gain >= MRD_own with its interval above 0, oracle not down by MRD (with MRD 8: own >= 38) | the full split becomes the base pool after the Mesa-rendered 10% control; collect on-policy states on new episodes (FS2) |
| REACH | oracle gain >= MRD_oracle with its interval above 0, own not down by MRD | more routes help reaching; the STOP head still binds; the next stop-label change is stacked on FS1 |
| NULL | both changes inside MRD | no effect at 300 updates; next the 1,200-step 2x2 (full and 10% pools) before any retrain |
| INCONCLUSIVE | anything else | another FS1 seed (18) before reading it |

  Secondary: the instruction probe's paired change against X2 on the same frames and partners (X2's branch gap 0.13);
  failures that never come within 3 m (X2: 31). Without X2b's read-out FS1 is reported with its paired intervals and judged when X2b lands. Prediction,
  written before the run: oracle up, own-rule success up by less (X2 converts 30 of 53 reached goals), closed-loop STOP
  AUROC unchanged, because the head's goal-recognition failure does not depend on how many routes it saw.
- **More data is not confounded with more steps:** the same 300 updates of the same batch composition from the same init
  on the same on-policy states; only the pool behind the 32 demonstration slots differs. Two things ride with the pool:
  novelty (step 1250 already fit the 10% routes for 1.35 epochs, so FS1's demonstration loss starts higher) and the
  renderer (the new frames come from Mesa llvmpipe on a CPU at 44.4 dB PSNR to the GPU-rendered 10% frames, labels
  identical; the closed-loop evaluator also renders with Mesa, at 45 dB to the training frames).
- **What would make the result uninterpretable:** no seed gap yet (FS1 - X2 inside about +-9 cannot be read until X2b
  lands); a staging fault (guarded: SHA256SUMS pinned in the job, per-file sha256, the frozen train map, ids disjoint, scene
  checks, the real-data staging test below); the two pool variables lost on the way to the job (the finisher refuses a
  read-out unless the run summary shows 584,279 demonstration samples and X2's on-policy part); a code path other than the
  pool changing (the launcher with the variables unset is X2's, tested); held-out leakage (guarded at five places,
  section 2).
- **Code and tests.** Diff `stage/nav_replan/fs/nav_e2e_code_v6fs2_vs_v6_histfix.diff` (3 files: the launcher block, the
  merge script, the frozen map `manifests/r2rce_train_map_v1.json`, sha256 3c86a89e...). Tar
  `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_replan/code/nav_e2e_code_v6fs2.tar.zst`, sha256
  `b54a831f92a982ee65c009906d645c1e88008c91f116307ac3019adbd28554e4` (create-only upload, GCS copy hashed back identical; the
  first build `nav_e2e_code_v6fs.tar.zst` pinned only the index and is superseded). The launcher block run verbatim with a
  fake gcloud on mini data (`stage/nav_replan/fs/test_fs_launcher_block_v2.sh`, log
  `logs/nav_replan/tests/fs_block_v2_run1.log`): 15 of 15 cases pass. The configuration merges both sets in order with hard
  links byte-equal to the sources and switches `SHARD_DIR`; with the feature off `SHARD_DIR` stays put. Refused: prefix
  without pin, pin without prefix, wrong pin, prefix outside `nav_replan/`, a tampered part, `UPLOAD_COMPLETE` naming
  another digest, `SHA256SUMS` without `DONE.json`, an id in both sets, a `train_cal_dev` scene, an evaluation scene, a file
  whose sha256 differs, an altered instruction, an altered trajectory id. **On the real data** (trinity-2-28,
  `stage/nav_replan/fs/realdata_test_228_v3.sh`, records in `logs/nav_replan/fullsplit/realtest_v3/`, PASS 14:43 EST): the
  launcher block run verbatim against the uploaded objects (served from the verified local pack) and the 10% tar staged the
  10,083 episodes, verified all 9,001 rest files and every record against the train map, and kept exactly 9,999 episodes;
  the unchanged trainer dataset with X2's settings, the wall-recovery and the v5 on-policy shards then holds **81,498
  samples on X2's pool, exactly X2's own train-start record**, and **606,666 on FS1's** (583,077 clean demonstration + 1,202
  recovery + 22,387 on-policy; 56 scenes; no held-out or evaluation scene); 300 sampled items per pool decode to (8, 3,
  256, 256) with the file's action and the dataset's STOP flag; the samplers' draws are in the table above.
- **Job** (not submitted): `logs/nav_explore/bA_v6opfs/{env.sh,dry.sh,submit.sh}` from `stage/nav_replan/fs/make_fs1_job.sh`
  (env = X2's with four substitutions: code tar, run id `nav_e2e_N0_v6opfs_kf4_win60_s17_k300`, job name
  `a15_navx_bA_v6opfs`, `--time=02:40:00 --hold`; plus one line exporting `SHARDS_REST_GCS_PREFIX` and
  `SHARDS_REST_SUMS_SHA256=ccb2751e...`). Self-checking dry run `stage/nav_replan/fs/dry_fs1.sh`: reverses the
  substitutions and compares with X2's `env.sh` byte for byte, compares the helper block, hashes the code tar on GCS,
  checks the output prefix is empty and that the rest prefix's `SHA256SUMS` and `UPLOAD_COMPLETE` match the pin.
  Dry check PASS 14:41 EST (after the upload; the check before it failed only on `REST_NOT_UPLOADED`). Submit: `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_explore/bA_v6opfs/submit.sh`,
  then `scontrol release <jobid>`. Wired like X2b (`stage/nav_replan/fs1/`): death watch, three 1-GPU traces
  `nav_fs1t_p{0,1,2}_gen` (byte-equal to X2's trace jobs up to names; gated-demo dry run PASS 14:11 EST), the probe, and
  `finish_fs1_v2.sh` (run-summary check, read-out, `fs1_verdict.py`, one `FS1_READOUT` line).

## 4. Synthesis of the arms
**X7's closed-loop read-out had not landed when this lane handed back** (its third trace job, `nav_x7t_p2_gen`, was
running at 14:42 EST; traces p0 and p1 had finished). The table holds the six read-out arms and X7's probe; a later lane
adds X7's closed-loop row and applies the order below. The recipe in section 3 did not consult X7.

All arms: 300 steps from step 1250 except the base; 84 `train_cal_dev` episodes, STOP-suppressed 200-step traces; "walk" =
the no-model rule (stop at 8.76 m walked) on the arm's own trajectories; "never" = failures that never come within 3 m;
"branch gap" = P(own branch | own instruction) - P(own branch | another scene's instruction) at the 46 decision-point
instances of the instruction probe; differences against X2 are paired, 95% intervals.

| arm | adds | own / walk / oracle | never | stop AUROC | branch gap | own and oracle vs X2 | what it showed | combined recipe |
|---|---|---|---|---|---|---|---|---|
| step 1250 | base (10% demonstrations, 1.35 epochs) | 18 / 18 / 37 | 47 | 0.697 | 0.11 | -12 [-22, -2]; -16 [-26, -6] | the STOP head ties an odometer; 53% of forwards blocked | - |
| v5 | on-policy states (150 episodes) | 25 / 25 / 57 | 27 | 0.749 | 0.15 | -5 [-15, +5]; +4 [-5, +13] | on-policy states fix being stuck (blocked 53% -> 25%); stopping still equals the walk rule | keep |
| X2 | v5 + history window + keyframe weight | 30 / 33 / 53 | 31 | 0.735 | 0.13 | - | the window and keyframe weight loosen the distance-walked tie (0.52 -> 0.43) and halve early stops (17 -> 8); the STOP rule still trails the walk rule | keep (base of every later arm) |
| X3 | X2's changes on DART recovery data, no on-policy | 15 / 27 / 44 | 40 | 0.678 | 0.13 | -15 [-24, -6]; -9 [-17, -1] | STOP-rich policy-free data whose STOP labels sit late teaches "late means stop"; reaching falls back | drop DART as STOP supervision |
| X5 | X2 + move weight 8 on decision frames | 21 / 28 / 45 | 39 | 0.732 | 0.17 | -9 [-17, -1]; -8 [-16, 0] | weighting does not make the move head read the instruction (turn-start change share unchanged); killed by its own rule | drop |
| X6 | X2 + counterfactual-instruction move labels | 24 / 25 / 51 | 33 | 0.687 | 0.04 | -6 [-16, +4]; -2 [-12, +8] | 1,592 of 1,668 swapped labels are turns, so it learned "mismatch means turn", not the route | drop as built |
| X7 | X2 + instruction-conditional STOP pairs | pending | pending | pending | 0.13 | pending | probe: near-goal AUROC with another scene's instruction 0.707 (X2 0.790), so STOP leans more on the instruction | decided by its read-out (design section 5 and the threshold-free addendum) |

What the table supports, before any noise floor: on-policy states are the one lever that moved reaching (v5 and X2 against
step 1250; X3 against X2 is the same contrast run backwards). Every label or weight change on the same small data after
X2 left the STOP rule at or below the walk rule and none raised oracle success above 53; failures that never come within
3 m (27-47) outnumber stop-timing failures in every arm but v5 (27 against 32). That is the case for more routes (FS1)
and for a noise floor before ranking X5, X6 and X7 against X2 (their gaps lie inside or at the edge of the floor's bounds
in section 1).

**The two cheapest remaining single changes** (both on existing data, a flag-sized code change and about 6.6 GPU-h with
traces and probe; criteria as X7's: model beats walk by >= 5 on its own trajectories and the paired gains exceed MRD):
1. **A wider STOP label radius on the policy's own states** (on-policy states within 2 m geodesic of the goal labelled STOP;
   demonstrations stay at 1 m of remaining path). Evidence: 10 of X2's 15 late or never stops pass the goal at 1-3 m,
   inside the benchmark's 3 m success radius and outside the 1 m label, and 6 of those goals are ones X2 recognises on
   ground truth (`reports/receipt_nav_x7_closed_loop_stop.md`, rank 3). The v5 shards store `geodesic_m` per state, so it is
   a relabel; counted on the shards: within 1 m 452 states (2.0%, 45 of 150 episodes), 1.5 m 1,157 (5.2%, 53), 2 m 2,001
   (8.9%, 56), 3 m 3,211 (14.3%, 69). Risk (X3's lesson): more positives fire the head more. At 2 m the STOP-positive share
   of a batch rises from X2's about 4.1% to about 7.6% (X7: 6.2%; X3: about 18%); 1.5 m (about 5.7%) is the
   frequency-matched variant if 2 m over-fires. Kill bar: too-early stops >= 16.
2. **Other-scene-instruction items labelled with the episode's own move**, mixed with X6's counterfactual items, so that a
   mismatch alone no longer predicts a turn and only the instruction's content separates the labels. Evidence: X6's branch
   gap fell to 0.04 and its matched partner moved the policy no more than an unrelated instruction did (0.674 against 0.652
   turn-taking). Reuses X6's pair machinery (v6cf); the decisive read-out is the probe: the matched partner must move the
   policy more than an unrelated instruction (difference >= 0.10) and the branch gap must reach 0.20.
Order: change 1 first if X7 does not fix stopping (it targets the failure that binds among reached goals); change 2 waits
for FS1, since more routes double the decision points it would train on.

## 5. Rejected options
- **Retrain from the navigation parent on the full split now**: 29 GPU-h for 2,500 steps (0.27 epochs of the full data),
  about 260 GPU-h to match v4's epochs; changes init, steps and the on-policy half at once; no on-policy data for the new
  policy. Kept as the step after FS1 passes.
- **A longer full-split fine-tune now (1,200 steps)**: confounds data with updates unless a 10% arm at 1,200 steps runs too;
  it is the NULL branch's 2x2.
- **Rendering demonstrations with the on-policy/DART collector** (the CPU collector the brief names): its labels come from
  the geodesic follower to the goal, not the official GT actions along the instruction's route; it writes the on-policy
  schema, and its manifest guard admits only the 150 v5 episodes. The CPU path is kept; the renderer is the training
  shards' own (`render_r2rce_shards`).
- **One merged 10% + rest tar on GCS**: duplicates about 4.5 GB of objects; the launcher merges at staging instead, with
  pins.
- **Re-rendering the 10% subset on the CPU before FS1** for one renderer: labels are identical and frames differ at JPEG
  level (44.4 dB), the evaluator's own level. It is kept as FS1's renderer control if FS1 passes or reaches.
- **Re-tracing a bundle to estimate noise**: evaluation was deterministic in the one direct test (section 1).
- **A second seed of every arm**: one X2b pair sets the floor; a third X2 seed only if X2b lands near an MRD boundary.

## 6. Risks
- One seed pair makes the `|D|` term of MRD crude; MRD can be over- or under-stated by a few episodes.
- FS1 draws only 1.6% of its pool in 300 steps; a NULL may mean too little exposure, not no effect (hence the 2x2).
- The new frames come from another renderer (Mesa llvmpipe, 44.4 dB to the GPU-rendered 10% frames). A model that keyed on
  texture (as F5 feared for the native-256 recovery shards) could treat the two pools differently; the closed-loop
  evaluator renders with Mesa, so the new frames sit closer to closed loop, not farther.
- The 10% tar itself is not sha-pinned by the launcher (as in X2); the merge checks its 1,082 ids and every record against
  the frozen train map and pins its index sha256 in the merged `DONE.json`.
- 60 dark frames (37 all black) stay in the rest set, as faithful renders of 9 routes' start or end poses; the 10% data X2
  trained on hold the same kind (verified on the one shared route).
- The detached waiters poll Orchard (about 0.7 ssh per minute together) and give up after 72 h without a job of their name;
  the death watches give up after 48 h.
- X2b and FS1 both need the 4-GPU partition (about 1.2 h each) after it frees (about 20:30 ET).

## 7. Decisive next test
Submit X2b, then FS1, when the 4-GPU partition frees: X2b first, because it decides how every comparison is read; FS1
second. Both submit held and need `scontrol release`; their traces and probes start by themselves, and the read-outs arrive
as `X2B_READOUT` and `FS1_READOUT` lines in `logs/nav_replan/status.txt` (FS1's verdict waits for X2b's MRD if it lands
first). FS1 PASS or REACH, after the Mesa-rendered 10% control, makes the full split the pool for every later arm and
starts the on-policy collection on new episodes (FS2); NULL starts the 1,200-step 2x2; KILL returns the next arm to the 10%
pool with the STOP radius change; INCONCLUSIVE runs FS1 with seed 18.

## 8. Cross-check
The Codex CLI hit its usage limit at once (until 16:31 ET), so the same prompt ran once on the NV gateway: Astra 6.2, high
effort, read-only, served model attested `openai/openai/gpt-6.2-astra` (`stage/nav_replan/codex_read/run_replan_codex.sh`,
prompt `prompt_replan_v1.md`, answer `final_replan_astra_v1.md`, 14:10-14:13 EST, read while FS1's job directory did not
yet exist). **Verdict: FIX-FIRST.** Findings and answers:

| # | finding (severity) | answer |
|---|---|---|
| 1 | NOTE: the additions are train-only and disjoint as recorded; but the builder did read the R2RIE list (for its scene counts), so "no unseen file opened" is wrong | accepted; reworded: unseen splits were read only by the disjointness check (scene lists of the g4 manifest, the R2RIE list's scene counts). R2RIE's 11 scenes are exactly val_unseen's 11, so the trainer's blocklist covers them |
| 2 | MAJOR: "refused by construction" holds only for correctly labelled records; nothing checks (id, scene, trajectory, instruction) against the official train file at merge time | fixed: the code tar now ships a frozen map of all 10,819 train episodes (scene, trajectory, instruction digest; sha256-pinned in the merge); every record of both sets must match it, the 10% index must hold exactly the canonical 1,082 ids, and the episodes the trainer keeps must be exactly the 9,999 of the 56 scenes (v6fs2, 15 launcher-block cases pass, `logs/nav_replan/tests/fs_block_v2_run1.log`) |
| 3 | NOTE: X2b's dry check verified the tar URI, not its bytes; compare the resolved settings with X2's before calling it a replicate | fixed: the dry check hashes the GCS tar and its `.sha256` (both c29f33b9...; PASS 14:20 EST); the finisher compares X2b's `run_summary.json` with X2's in every recipe field and accepts only the seed as different |
| 4 | NOTE: dropout not proven absent in the backbone; 56/56 identical re-traces are evidence, not proof | accepted as wording: the head has no dropout module and the backbone's would follow the seed too; "evaluation was deterministic in the one direct test" |
| 5 | MAJOR: FS1 not shown launchable at review; tests used 9 episodes; losing the two variables would silently train on 10% | done after the review: FS1's job built and dry-checked (section 3); the staging path ran on the real 10,083 episodes (section 3); the finisher refuses a read-out unless the run summary shows 584,279 demonstration samples and X2's on-policy part |
| 6 | MAJOR: FS1 tests a larger pool, not route count alone (routes x3.65, instructions x10; about 7,980 clean draws, not 9,600) | accepted: FS1 is stated as "a larger demonstration pool"; the realized draws are counted by replaying the trainer's samplers (section 3); a Mesa-rendered 10% control runs before any gain is credited to routes |
| 7 | MAJOR: one seed pair cannot calibrate a 95% bar; "REAL" overstates | accepted: MRD is now a descriptive "seed gap" (`x2b_reading_rule_v2.txt`, sha256 808668dc...); labels read "beyond / within the seed gap"; a third X2 seed or FS1 seed 18 runs when a decision lands within 2 episodes of the bar |
| 8 | MAJOR: FS1's verdicts overlapped (oracle +8 / own -8 was both REACH and KILL) and left holes | fixed before any run: ordered, exclusive categories with the own rule primary (KILL, PASS, REACH, NULL, INCONCLUSIVE; `fs_recipe_v2.txt`, sha256 68e8fc68...; `fs1_verdict.py`); the probe is read as a paired change against X2 |
| 9 | MAJOR: the waiters key on job name and event syntax, not on the producing attempt | partly fixed: the finishers bind the read-out to the run's own `run_summary.json` (recipe, seed, steps, bundle digest), the trace jobs carry the run's `final_bundle` URI and gate on its marker, and the prefixes are new (checked empty). Not fixed: two jobs with the same name would be followed by the first found; resubmissions are by hand and recorded |
| 10 | MAJOR: the finisher could publish after a failed read-out; empty traces score as failures | fixed: the read-out's exit code is checked; X2's totals must be 30/33/53; empty stop traces and duplicate rows are refused |
| 11 | MAJOR: upload not create-only; staging pinned the index, not the file inventory; smoke record only checked as non-empty | fixed: uploads use `--if-generation-match=0` (tested: a second write is refused with 412); the job pins SHA256SUMS (index, DONE and the six parts), `UPLOAD_COMPLETE` must name that digest; the resume driver requires the smoke record's `pass: true`, 6 episodes, 291 frames |

Main objection and answer, in one line: *one seed pair cannot calibrate a significance bar* - agreed; MRD is kept as a
pre-stated, descriptive seed gap, nothing is called real on it alone, and a near-boundary result triggers another seed
before the comparison is read.

## 9. Files, detached processes, remaining steps
**Files (all new):** `stage/nav_replan/` (manifest builder, render wrapper, parity smoke, verify/index, driver, uploader,
watch), `stage/nav_replan/x2b/` (X2b job builder, dry check, reading rule + sha256, noise-floor script, watch, trace and
probe tooling, finishers), `stage/nav_replan/fs/` (recipe + sha256, code tree `code_v6fs/`, base tree `v6_base/`, tar + sha256
+ diff, FS1 job builder and dry check, launcher-block test, dataset test, real-data test), `stage/nav_replan/fs1/` (FS1
waiters, verdict script), `stage/nav_replan/codex_read/`; `logs/nav_replan/` (status, events, watch files, manifest and
smoke records, tests, trace job directories `x2b_trace/`, `fs1_trace/`); `logs/nav_explore/bA_v6op_s18/` (X2b),
`logs/nav_explore/bA_v6opfs/` (FS1). On trinity-2-28: `/scratch/jjyeung/nav_replan_fullsplit_20261202/` (workers, pack,
real-data test; about 25 GB; the 7-day scratch cleaner may take it, the data are on GCS). GCS (new prefixes):
`nav_e2e_vla/nav_replan/code/`, `nav_e2e_vla/nav_replan/fullsplit_rest56_v1/`.

**Detached processes** (setsid nohup; none submits a training job, cancels, holds or deletes anything; the v1 finishers
396885 and 413752 were stopped at 14:28 EST and replaced by their v2 copies before any job existed):

| pid (host) | script | waits for | writes |
|---|---|---|---|
| ended | `fullsplit_driver.sh` (2-28 pid 3158711) | render, verify, pack, upload | rendered all 9,001 episodes, then FAIL at verify v1 (14:20 EST) |
| ended | `watch_fullsplit.sh` (2-18 pid 385495) | the driver | wrote `BLOCKED` at 14:21 EST, then exited |
| ended | `fullsplit_resume.sh` (2-28 pid 3239989) + `watch_fullsplit_resume.sh` (2-18 pid 435608) | verify v2, pack, upload | `DONE` 14:40, `FULLSPLIT_DONE` here 14:42 EST |
| ended | `realdata_test_228_v3.sh` (2-28 pid 3240126; v1 was stopped before it ran, v2 exited on the driver's FAIL) | the resume driver's DONE | `REALTEST_PASS` 14:43 EST |
| 396452, 396478, 396539, 396782, 437224 (2-18) | X2b watch, trace submitter, probe queue, probe finisher, noise-floor finisher | a job named `a15_navx_bA_v6op_s18`, then its marker | `logs/nav_replan/x2b_events.txt`, `X2B_READOUT` here |
| 413599, 413638, 413712, 413738, 437226 (2-18) | the same five for FS1 | a job named `a15_navx_bA_v6opfs` | `logs/nav_replan/fs1_events.txt`, `FS1_READOUT` here |

**Remaining steps for whoever follows:**
1. When the 4-GPU `advanced` partition frees (about 20:30 ET): re-run `bash stage/nav_replan/x2b/dry_x2b.sh`, then submit
   X2b with `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_explore/bA_v6op_s18/submit.sh`
   and release it (`scontrol release <jobid>`); then FS1 the same way after `bash stage/nav_replan/fs/dry_fs1.sh`, with
   `logs/nav_explore/bA_v6opfs/submit.sh`. Both submit held.
2. Nothing else is manual: traces, probes and read-outs start by themselves and end as `X2B_READOUT` and `FS1_READOUT`
   lines in `logs/nav_replan/status.txt` (events in `x2b_events.txt`, `fs1_events.txt`). If FS1 reads out before X2b, its
   verdict says `MRD_PENDING`: re-run `/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -I -B stage/nav_replan/fs1/fs1_verdict.py logs/nav_replan/fs1_trace/results/nav_fs1t_p{0,1,2}_gen`
   after `X2B_READOUT`. On a trace infrastructure failure, resubmit that position once with
   `bash stage/nav_replan/<x2b|fs1>/go_<x2b|fs1>.sh nav_<x2b|fs1>t_p<k>_gen submit` and restart the trace watch and finisher.
3. A later lane adds X7's row to section 4 from X7's read-out and picks the next single change by the order stated there.
4. If a seed gap lands within 2 episodes of a deciding bar: X2 seed 19, or FS1 seed 18 (copy `make_x2b_job.sh`). If FS1
   passes or reaches: the Mesa-rendered 10% control (re-render the 998 episodes on trinity-2-28, about 4 minutes) before
   crediting routes.
