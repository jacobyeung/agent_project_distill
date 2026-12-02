# Protocol: three-pass LIBERO comparison of the new checkpoint against B0 and B1

Version 2, 2026-12-01 19:06 EST, amended 19:36 EST (version 1 written 18:45 EST), lane `spatial_v2_v11/libero_three_pass_protocol` (trinity-2-18). No pass under this protocol has started; every rule below is fixed before any result exists. Section 8 lists each change after version 1 with its reason.
Workspace `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`; lane files `stage/libero_3pass/`, `logs/libero_3pass/`. [V] = shown by a file, command or job; [I] = inference.

## 1. Arms

| arm | scored policy | where | training |
|---|---|---|---|
| B0 | starVLA QwenOFT export, step 10000, CRC32C `+m7Ocg==` | `gs://cmu-gpucloud-jjyeung/vla_libero/B0_spd5_s0_s17_k10_j176727/` | kit `train_arm.sh` + `vl_train.py` (job 176727), backbone plain Qwen3.5-9B |
| B1 | same format, CRC32C `x/8aeA==` | `gs://cmu-gpucloud-jjyeung/vla_libero/B1_spd5_s0_s17_k10_j176717/` | same kit recipe and code (job 176717), backbone the spatial-QA fine-tune m544 |
| N | Spatial-V2 VLA bundle exported at step 10000 | `gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_lb_s3_v12b_cov_<sha8>_d5_s0_s17_k10/vla_consolidated_bundle/` | `train_spatial_v2_libero.py` (code a89f2e0f… + 159e269e…) from `gs://…/spatial_v2/s3_v12b_cov/consolidated_bundle`, via `stage/libero_3pass/submit_ft_newckpt.sh` |

**B0 and B1 share one recipe, data set and code base and differ only in the backbone. N shares neither the recipe nor the code.** [V: `kit/arm_libero_spatial.yaml`, `kit/train_arm.sh`, `orchard_vla_libero_s2_launch.sh:59-71`, `train_spatial_v2_libero.py:864-898`, run summary of smoke 177320]
- Same for all three: LIBERO-Spatial demonstrations, subset `d5_s0`, 10,000 optimizer steps, 300 warmup steps, global batch 64, training seed 17.
- Different in N: trainer and head (QwenOFTHead, 16-step chunk, plus a canonical-contact head; B0/B1 an MLP OFT head, 8-step chunk); extra losses (contact λ 0.50, paired-view consistency λ 0.35); **camera-augmented paired views in training**; 320² images plus a 280² DA3 branch (B0/B1 224²); learning rates 1e-5 / 2e-5 / 2e-4 with weight decay 0.01 (B0/B1 3e-5 / 3e-4, cosine to 1e-6, decay ~0); trainable vision tower (B0/B1 frozen ViT and merger); FSDP2 FP32 master weights (B0/B1 ZeRO-2); an EEF-velocity input.
- Consequence: the comparison measures *checkpoint plus its recipe* against *backbone plus the kit recipe*. The paired-view augmentation targets camera shift, so a +Cam gain cannot be credited to the checkpoint alone. No recipe-matched control exists (it needs one more 4-GPU turn; not scheduled). Every LIBERO claim names the recipe difference.
- N is the step-10000 export. If the fine-tune is submitted with fewer steps (time risk, section 5), this section is amended before any N result exists.

## 2. Evaluation paths

B0 and B1 run through the kit path **K**: `kit/vl_eval.py` clients and the starVLA policy server, code `libero_parity_code_3pass_v2.tar.zst` (sha256 `7c040904…`) = the confirmation job's code plus two guarded changes: the client seed is passed to every worker, and `vl_eval_3p.py` calls `env.seed(seed·1000003 + task_id·1000 + trial)` immediately before every `env.reset()` (diff `stage/libero_3pass/code_3p_v2_vs_dbg1.diff`). With that line each episode's fixture placement depends only on (seed, task, init state), not on the worker split or the episode order. N runs through the same K clients via an adapter (2.4), or else through the Spatial-V2 path **S** (`eval_spatial_v2_libero.py`) with the same added line.

**2.1 The same in both paths** [V, both codes read; Codex finding 1]: the 500 Spatial episodes (tasks 0-9 × init states 0-49); the 376 +Cam episodes (ids 608-983 of `plus_camera_ids.json`, sha256 `9be97c3a…`, init state 0; K checks this sha on the kit copy and on the `/project` copy that S reads); 10 no-op wait steps; 220 policy steps; success = `done`; environment rebuilt on task change, `reset()` then `set_init_state()` per episode; 7-D delta actions; the same gripper rule (close at g ≥ 0); one frame per query. Re-query every 8 steps: K takes 8 from the server handshake; S executes 8 of its 16-step chunk. An adapter for N must advertise 8.

**2.2 Set by configuration, checked before submission and again by the analysis**: the client seed of the pass; K `PARITY_OSMESA_SPEC=rebuilt` and S `MUJOCO_GL=osmesa` (the same rebuilt OSMesa); the rebuilt LIBERO trees under `/project/community/jjyeung/45e92888780e`; N's bundle holds a non-empty `action_norm.json` (the S launcher requires it); S with the per-episode seed line, its recorded seed and ID-file sha equal to the pass's values.

**2.3 Differences that remain**
| difference | handling |
|---|---|
| K clips the normalized action to [-1, 1] before un-normalizing; S does not | part of each policy's post-processing; stated with any N result |
| model-side input contracts (camera order and flips, image size and resize kernel, prompt, proprio normalization, N's velocity input, dtype and kernels) | each arm's own training contract; not equalized |
| non-finite actions: K's clip and both gripper conversions can hide NaN or Inf; S raises on them | K cannot report them; S's count must be 0 |
| S can abort a worker on a 900 s policy-call timeout | an aborted pass is incomplete (section 4) |
| throughput: S serves one client per GPU (about 4 GPU-hours per 876-episode pass [I]); K serves 15 clients from one server (about 1.8) | schedule (section 6) |

**2.4 One environment-side path for N (preferred).** A K-compatible policy server for N (the starVLA websocket/msgpack protocol around S's own policy class) lets the same `vl_eval_3p.py` clients drive N, so all three arms share every environment-side line. It needs `vl_eval_3p.py` to send the previous step's EEF position under a new flag (off for B0/B1). Acceptance uses no success rates: (a) environment side: none needed (same client code); (b) policy side: for the first policy query of 40 fixed episodes (+Cam ids 608-627 and Spatial tasks 0-1 × init states 0-9, seed 7), the recorded observations go to the adapter and to S's policy worker on the same GPU, and the action chunks must agree within 1e-3 in normalized units (or bit for bit). One retry after a fix; otherwise S is used. If N runs through S instead, it carries the same per-episode seed line, and a CPU-only probe must show identical fixture `body_pos`/`body_quat` for those 40 episodes in K and in S before any N pass is submitted. The route is chosen before any N pass runs.

## 3. Where run-to-run variation comes from
- **Policy numerics on the GPU** (main source): with bit-identical first frames, 173 of 195 episodes that succeeded in two runs differ in length; two identical B0 +Cam passes changed 62 of 376 outcomes [V]. It acts as a draw per server start: pass 2 of job 178331 reproduced smoke job 178271 step for step on all 286 shared episodes. The draw can shift a whole pass: the three distinct B0 +Cam runs scored 83.2, 81.6 and 77.9%; without a pass-level effect their spread would have SD 1.5 points (χ²(2) = 6.8, p ≈ 0.03; pass 1 vs pass 2 alone χ²(1) = 3.2, p ≈ 0.08), which puts σ_pass ≈ 2.2 points [`logs/libero_3pass/mdd_pass_effects.out`; the banked run used another software stack]. Server seed 0 (Python, NumPy, torch, deterministic cuDNN) was the same in every run; no seed controls this source.
- **Simulator**: deterministic given the scene (bit-identical renders across renderer builds; 10/10 physics replays identical).
- **Scene**: robot and movable objects come from fixed init states; fixture placements are drawn by NumPy's global RNG at `env.reset()` [V, fix1 finding 5]. Under `vl_eval_3p.py` the client seed and (task, init state) fix them.
- **Action sampling**: none (deterministic regression heads). **Client timing**: K has no timeout or fallback action and answers at batch size 1; S has the 900 s call timeout above.
- So a seed pins the scene, not the pass. Passes are replicates with their own numerics draw; arms are paired by (episode, seed), which is the same scene; distinct seeds also stop two passes of one arm from being exact copies.

## 4. Design, statistic and decision rule (fixed before any result)
- **Suites and episodes**: Spatial 500 and +Cam 376 (2.1). Scored checkpoints: B0/B1 step 10000; N its step-10000 export.
- **Passes**: client seeds **7, 8, 9** for every arm (more seeds only by the pilot rule below); one job, one fresh server per (arm, seed, suite). The banked passes, smoke 178271 and confirmation 178331 are not part of the comparison; they only set the design.
- **Completeness and re-runs**: a pass counts only when `analyze_3pass.py` validates its uploaded rows: exactly the expected keys, no duplicates, boolean success, task names identical across passes, the recorded seed equal to the pass's seed; for S also its strict merge and 0 non-finite chunks. A pass that fails, is preempted or is incomplete is run again with the same seed and a fresh server into a new attempt prefix; partial attempts are never merged; a failure with the same cause twice stops the lane for diagnosis. No pass is dropped, added or replaced after any result is seen. One complete attempt per (arm, seed, suite).
- **Analysis script**: `stage/libero_3pass/analyze_3pass.py`, sha256 `019c9bcd5332afc504f9ca22a9a069895ae597aa48318333eb56a04437a0583e`, tested on synthetic passes (null, effects, a dropped row, a duplicate, a wrong seed). It runs once when all passes are complete.
- **Statistic**: pass mean P(a, u, s) for arm a, suite u, seed s. Per suite, an additive arm + seed model on the 3 × k pass means; its residual mean square MS_u (2(k−1) df) carries both the episode-level noise and the pass-level shift. Contrast D_u(B) = mean over seeds of P(N,u,s) − P(B,u,s), Var = 2 MS_u / k. **Primary endpoint**: pooled D(B) = (376 D_plus + 500 D_spatial) / 876, df by Welch-Satterthwaite. Pairing by seed (same scenes) removes scene variance; pass means average the 376 or 500 episodes of a pass, so no test treats episodes within one server as independent.
- **Decision rule**:
  - *N beats B on LIBERO* when the one-sided t-test of pooled D(B) gives p < 0.05 **and** no suite has D_u(B) < 0 with two-sided p < 0.05.
  - *N beats both baselines on LIBERO* when N beats B0 and N beats B1 (intersection-union rule; each at 0.05).
  - If the conjunction fails, a claim against one baseline needs Holm over the 2 baselines; a per-suite claim needs Holm over the 4 one-sided suite × baseline tests.
  - Estimates come with 95% t intervals. A non-significant result reads "not resolved at this design's detectable difference", never "equal". Episode-level paired differences and discordance are reported as description only.
- **Pilot rule (variance only)**: when all B0 and B1 passes are complete and before any N pass is scored, `analyze_3pass.py --mode pilot` sets k = the smallest of 3-6 passes per arm whose pooled one-sided MDD is ≤ 3.0 points, from the B0/B1 residual mean squares (2 df per suite, so the estimate is noisy in both directions; the cap is 6). It reads no N pass and not the B0-B1 difference. Extra seeds are 10, 11, 12 for every arm.
- **Smallest detectable difference** (one-sided α 0.05, power 0.8, pass-mean analysis; `stage/libero_3pass/mdd_pass_effects.py` → `logs/libero_3pass/mdd_pass_effects.out`; per-episode variance v̄ = 0.0824 from the 62/376 B0 discordance):
  | σ_pass | k = 3: +Cam / Spatial / pooled | pooled MDD ≤ 3 points needs | +Cam MDD ≤ 3 points needs |
  |---|---|---|---|
  | 0 | 3.7 / 3.2 / 2.2 | 3 passes | 4 passes |
  | 1.0 | 4.5 / 4.1 / 2.7 | 3 passes | 6 passes |
  | 2.2 (B0 estimate) | 6.7 / 6.4 / 4.2 | 6 passes (3.1 at 5, 2.8 at 6) | more than 10 (3.1 at 10) |
  With three passes the pooled endpoint resolves about 2-4 points depending on σ_pass, and +Cam alone about 4-7. Power for the conjunctive claim is lower than for each test (the two tests share N's passes); 0.8 for the conjunction needs each test near 0.9, about 0.4 SE more. The episode-level figures of version 1 (pooled 1.8-2.0) assumed no pass-level effect and independent episodes within a server, and are withdrawn. v̄ for B1 and N is unknown; Spatial has no replicate yet; the pilot rule uses the protocol's own baseline passes.

## 5. Cost (measured where stated)
- K, +Cam: 36.0-36.5 min per pass on 1 H100 with 15 clients plus about 2 min of setup [V, job 178331]; job limit 01:30:00.
- K, Spatial: about 67 min per pass [I: the banked slowest worker summed 57.5 episode-minutes, and the rebuilt +Cam passes ran 1.16 times the banked per-worker time (32.6 vs 28.0)]; plus about 3 min of setup and server load; job limit 02:30:00. The launcher stops a cell 15 min before the job end and uploads what exists.
- Per arm at k = 3: 3 × (40 + 70) min ≈ 5.5 GPU-hours; B0 + B1 ≈ 11 GPU-hours in 12 jobs (k = 5: about 18 GPU-hours).
- N fine-tune: 10,000 × 8.01-8.56 s + 6.4 min = 22.4-23.9 h on 4 H100 [V, smoke 177320, steps 10 and 20 only]; `advanced` allows 24 h, the trainer has no checkpoint or resume, so the margin is 7-98 min (419 s at 8.56 s/step). The submit script refuses without `ACK_TIME_RISK=1`.
- N passes: via the adapter as for K (about 5.5 GPU-hours at k = 3); via S about 4 GPU-hours per pass [I].

## 6. Schedule
- Nothing from this lane on `general` or `advanced` tonight.
- `preempt`, at most 2 of this lane's jobs queued or running, order: (B0, 7, +Cam), (B1, 7, +Cam), (B0, 7, Spatial), (B1, 7, Spatial), then seeds 8 and 9 in the same order. Submitted 2026-12-01: 178833 (B0, 7, +Cam) and 178835 (B1, 7, +Cam), both PENDING (Priority). Slurm's start estimate for a new 1-GPU `preempt` job is 2026-12-06 to 2026-12-19 (squeue and `sbatch --test-only`, 18:48-19:14 EST), so the baseline passes are blocked on `preempt` for days unless the queue clears; on `general` Slurm estimates a start at 2026-12-02 03:18 EST for the same job (`PASS_PARTITION=general` switches `submit_pass.sh`; the orchestrator decides).
- N fine-tune: next free turn of the 4-GPU slot after the gate passes (about 06:00 ET Dec 2); export about 05:00-06:00 ET Dec 3; then N's passes by the route of 2.4.

## 7. Files
- This protocol; copy `/data2/jjyeung/agent_project_data/distill_design/LIBERO_THREE_PASS_PROTOCOL_20261201.md`.
- Baseline-pass code `stage/libero_3pass/code_3p/`, tar `gs://cmu-gpucloud-jjyeung/vla_libero/libero_3pass_20261201/code/libero_parity_code_3pass_v2.tar.zst` (sha256 `7c040904c4ffa7d0fc3c4c8f327232a8d19768e92ef54a27ef65f3e3a74e848f`); submit `stage/libero_3pass/submit_pass.sh`; watchdog `stage/libero_3pass/watch_pass_v2.sh`; feeder `stage/libero_3pass/feeder.sh`; collector `stage/libero_3pass/collect_3pass.sh`.
- N: fine-tune `stage/libero_3pass/submit_ft_newckpt.sh` (+ helper `orchard_submit_gcs_ft.sh`, watchdog `watch_ft.sh`); passes via S `stage/libero_3pass/submit_npass_s.sh` (code `gs://…/libero_3pass_20261201/code/vla_libero_s2_eval_3pass_v1.tar.zst`, sha256 `55b1bed0…`); adapter brief `briefs/brief_libero_n_adapter.md`.
- Outputs `gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/libero_3pass_20261201/<arm>_s<seed>_<suite>_a<attempt>/`; live logs `gs://…/vla_libero/libero_3pass_20261201/live/<tag>/`.
- Reviews: `reports/review_libero_three_pass_codex.md` (Codex `gpt-6.2-astra`, high effort, read-only); `stage/libero_3pass/neon_read/result_{ft,v2}.md` (Gemini `gemini-4-neon`, read-only).

## 8. Changes after version 1 (all before any pass started)
- 18:50-19:06 EST, from the Codex review (findings 2, 5, 6, 8, 11, 13, 16, 18):
  - Per-episode scene seed in K (`vl_eval_3p.py`); the version-1 job 178822 (v1 code, never started) was cancelled and replaced by 178833. Reason: under per-process seeding the same (task, init state, seed) had a different fixture draw in K and S on 460 of 500 Spatial episodes, a fixed scene difference tied to the arm.
  - Statistic: pass means with an arm + seed model replace the episode-level sign-flip test and bootstrap. Reason: episodes within one pass share one server's numerics draw, and the B0 runs show a pass-level shift (σ_pass ≈ 2.2 points).
  - Detectable differences recomputed with pass effects and t degrees of freedom; the variance-only pilot rule added.
  - Decision rule completed: Holm families, sidedness, the re-run policy, the analysis script written and hashed now.
  - Adapter acceptance uses action agreement on fixed inputs, not success rates.
  - Fine-tune script: the job downloads the bundle once, requires the downloaded `dtype_manifest.json` to record the given sha, and hands that copy to the launcher, whose trainer hashes the same weight bytes against it and fails closed; the dry-run self-check verifies the realized environment values, the ssh exit status, the queue snapshots, a `--test-only` with the helper's full flag sequence, and treats only "matched no objects" as an empty output prefix. The pass script got the same checks.
- Codex findings kept as stated risks: 4 (clipping), 9 (seeds do not control numerics), 14 (Spatial has no replicate), 17 (fine-tune time margin).
- 19:24-19:36 EST, from two Gemini `gemini-4-neon` reads (fine-tune scripts; version-2 code). Fixed: the fine-tune payload runs `python3 -I`, a failed bundle listing stops the pre-submit check, and the helper's own weight hash is dropped because the trainer hashes the same bytes against the verified manifest (keeps the measured overhead); the feeder resubmits a preempted pass up to attempt 4 (B0 seed 7 +Cam is already attempt 2) and counts a pass done only with a full final count; watchdogs end a watch only on a terminal sacct state (the two pass watchdogs were replaced at 19:34); the collector refuses a non-empty output directory and two complete attempts for one cell; the pilot mode prints no pass means; separate Holm claims carry the suite veto; every manifest entry needs a seed record, and an S entry a strict merge and zero non-finite chunks; seeds 10-12 are accepted by the pass script. Kept as risks: launcher upload failures only warn (the analysis's key-set check rejects a pass with missing rows), the pooled residual variance assumes equal pass-level variance across arms, the t approximation in the MDD is about 3% optimistic, and the fine-tune code pair a89f2e0f + 159e269e has not trained on Orchard before.
