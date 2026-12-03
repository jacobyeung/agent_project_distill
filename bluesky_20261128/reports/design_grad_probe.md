# Gradient-path probe: which part of Stage 2 moves the language model away from direction questions (lane `spatial_v2_v11/diag_direction_grad_probe`)

Lane on trinity-2-18, 2026-12-03 from 02:37 EST. Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Status file `logs/grad_probe/status.txt`.
- **Data.** Training artifacts only: the replayed Stage-2 schedule (B1′ proof 178588), the 7,289-row training file (`42678fed…`), the Stage-2 and B1′ training logs, bundle metadata. No R0-dev or R1-dev file, no benchmark data. No number in the decision rules comes from development or holdout scores.
- **Constraints kept.**
  - This lane submitted, held, released and cancelled nothing.
  - No Git, no deletions, no edits to existing files.
  - New files are under `stage/grad_probe/`, `logs/grad_probe/` and `reports/`.
  - Nothing was written to GCS. The submit wrapper stages the probe code tar to `gs://cmu-gpucloud-jjyeung/spatial_v2/grad_probe_20261203/code/` at submission.

## Question
Stage 2's shared objective has four parts the matched control lacks: 25% visual-prefix masking, geometry-loss gradients into the LM, one joint gradient clip, and the vision LoRA. Which of them moves the LM's lower layers away from relative-direction questions? What instrument can bear on the next 43 GPU-h run, which is chosen at about 17:00 EST?

## Answer
1. **The instrument is a screening probe.** It is built, tested and dry-run checked, and not submitted.
   - It runs on one H100 80GB on `general`: about 2.7 h (limit 4 h), with an optional 35-minute smoke first. It uses no 4-GPU block time and no development data.
   - It measures the present first-order effect of each part of the objective on held-out direction questions, at the Stage-2 start and end.
   - It cannot establish which change would have prevented the deficit, because that accumulated over steps 100–400, which no saved state covers. Its outcome therefore orders the candidate fixes. The causal test is a matched training pair (§6) or the 43 GPU-h run itself.
2. **It measures the trainer itself, not a copy.**
   - It replays the trainer's own Stage-2 batches through the production forward and loss assembly, with the trainer's CUDA random draws. It reads the masks the trainer's own masking block applies.
   - It splits the gradient by loss term without touching the loss code.
   - S step 1 is an exact replay: the trainer computed it at the probe's weights.
3. **Checkpoints.** S = the Stage-2 start (`lb_shell_b0_s2step0`, 75a3ed66). E = the Stage-2 end (`s2_v12_lm`, 4311adb4). No intermediate state exists (§2).
4. **Decision rules** (§4) were fixed before any result: the table at 03:07 EST, addendum 1 at 03:42, addendum 2 at 04:08 after the hostile read, and addenda 3 and 4 at 04:35 and 04:55 (how the DECOMP gate measures the residual, from the tests). The outcomes:
   - MASK → the built mask-off chain;
   - GEO(term) → build that route's fix first;
   - CLIP → build the LM-only clip first;
   - MIXED → the largest share, or test first;
   - CANNOT_TELL → the probe does not order the fixes.
   - The vision LoRA cannot be selected by a snapshot and is reported only.
5. **Already measured, from training logs only.** The joint clip did not down-weight direction-carrying steps more than the control's own clip did: C_log = 1.15 [1.06, 1.26]. This is descriptive, since the control's clip pattern is not Spatial-V2's counterfactual.
6. **Tests:**
   - unit tests 50/50 against `train_stage2.main` itself;
   - decision-rule and gate cases 27/27;
   - an end-to-end CPU run of run → statistics → decision on tiny exported bundles (13/13);
   - a self-checking dry run;
   - a Codex hostile read: 11 findings, answered in §11.

## 1. What the specification asked, and what changed
The specification (diagnosis §8, rank 1) takes a fixed batch of Stage-2 samples at the end of Stage 2. It computes per-loss gradients on the LM by band, and reports norms, cosines with the direction-QA gradient, the joint clip factor and the LoRA's share. What this lane changed:

| change | why |
|---|---|
| **Two checkpoints, start and end** | The training-CE gap on direction rows formed between steps 100 and 400 (`logs/diag_direction/train_ce_by_family.md`). The end alone describes the state after the loss formed. |
| **The trainer's own batches and draws** | Natural steps are S 1–3 and E 998–1000, 16 micro-batches each. Data comes from the trainer's loader replay (unit U9). Draws come from CUDA seed 17 + rank at the replayed Philox offset: 0 at S, as after `seed_everything(17 + rank)`; at E, measured per-type increments summed over 3,988 earlier forwards, then each rank's observed stream. Masks are read from the zeroed rows of the LM input. S step 1 is an exact replay. The other five steps are fixed-weight evaluations of historical batches (gate REPLAY, §4). |
| **The production objective, untouched** | Each loss weight (a Python float) is replaced by a float subclass that records what it multiplies. `compute_joint_loss` runs unchanged, and the loss and its gradient stay bit-identical (U4). Per-term gradients sum to the total-loss gradient: relative 6e-7 in fp32 (U3, U4). In bf16 the gate DECOMP holds the typical slot's residual to 3% of the summed term norms (addenda 3–4). |
| **A held-out answer-content reference** | 64 direction rows of the training pool that Stage 2 never sampled (486 exist), stratified to Stage 2's direction mix and split into halves by room (22 and 21 rooms, no room in both). The loss is the CE on the answer-content tokens only: format tokens are excluded, using tokenizer offsets on the production target string, checked against the labels. The job verifies on the first row that this changes no non-LM term. |
| **Masking measured on every natural slot** | Each natural slot, the geometry-only ones included, runs masked and unmasked under identical draws. The 16 extra QA pairs per checkpoint (12 direction rows) are descriptive. |
| **LOW aggregates, 97.5% intervals** | One decision statistic per mechanism and endpoint, summed over the embeddings and layers 0–23 where the deficit sits. Per-band values are descriptive. |
| **AdamW quantities demoted** | No optimizer state exists. The AdamW-weighted twins only veto a sign; the drowning statistic and the LoRA share are descriptive. |
| **The clip, measured within the run** | C_sim simulates 16-slot steps in Stage 2's stream and family mix from the probed slots. It compares the LM's AdamW-effective step weight per direction sample with that per other QA sample; an LM-only clip gives 1. C_log and the eps-dominated share are also reported. |

`l_aux_slot` belongs to Stage 3 only. Stage 2's objective is `l_lm + l_geo + l_sf2 + 0.5 l_qmg + 0.3 l_zhi`. The recorder captures any weighted term the model adds.

## 2. Checkpoints
- **S**: `gs://…/lb_shell_b0_s2step0/consolidated_bundle` (75a3ed66), 0 optimizer steps. Job 178871 built it with the code tar s2_v12_lm used (f22c174e), seed 17, the same rows and the same preset. Its identity with s2_v12_lm's step-0 state is what the exact replay of step 1 tests.
- **E**: `gs://…/s2_v12_lm/consolidated_bundle` (4311adb4).
- **No intermediate state.** s2_v12_lm's SAVE_EVERY=250 checkpoints stayed on its job's node-local `/tmp` (no `--gcs-sync-uri`).
- **N2 cannot give a time course.** Tonight's N2 (179485, running since about 03:42 EST) saves the same way, to its job-private `/tmp`. Its final bundle and train_log can be probed afterwards on the native layout (`make_plan.py --end-uri …`, then a new tar).
- **Code.** The probe runs the f5native_v4qnr tar (98315bb2). Compared with f22c174e, stage2_data, the losses and the model modules are byte-identical. The stage2_model and train_stage2 changes are gated on the native layout.

## 3. What a gradient snapshot can and cannot tell
- **It can** give each term's present first-order effect on the held-out answer-content loss at S and at E.
- **It cannot** tell what happened between them:
  - A term can conflict mid-run and not at the ends.
  - A term can conflict at both ends with little cumulative effect.
  - A trajectory or co-adaptation effect does not show, such as the LM adjusting to a drifting LoRA.
- **So it screens, and does not prove.** IMPLICATED means a present conflict, and EXCLUDED means none at either end.

## 4. Decision rules (`DECISION_TABLE.md` + `DECISION_TABLE_ADDENDUM.md` + `_ADDENDUM_2.md` + `_ADDENDUM_3.md` + `_ADDENDUM_4.md`; `probe/gp_decide.py`)
**Gates.**
- **REPLAY** per checkpoint:
  - S step 1 is exact: logged losses within 1% + 2e-4, grad norm within 2%.
  - The other natural steps are near: l_lm, l_sf2, l_qmg, l_zhi and the SF2 and tap components within 3%, grad norm within 5%. loss and l_geo are not compared, because their components cancel. A wrong draw flips at least one of 16 masks with probability > 0.999, which moves l_lm or the SF2 losses by several percent.
  - Every natural slot's Philox consumption must equal its type's increment.
  - A failed REPLAY drops that checkpoint from the verdict.
- **DECOMP** (addenda 3–4).
  - Each slot's residual is its largest band value of ||Σ per-term gradients − total-loss gradient|| / Σ per-term norms. Rounding in a sum scales with its terms; the table's measure, relative to the total's norm, stays recorded and descriptive.
  - The gate passes when the 95th percentile over a checkpoint's slots is ≤ 0.03, no slot exceeds 0.10, and the recorded terms sum to the total loss within 1e-5. A missing or detached term is systematic across a slot type; bf16 rounding gives single-slot outliers.
  - Unit U3 removes each term in turn: the residual exceeds 0.03 for every term carrying more than 5% of a band's term norms.
- **REF**: split-half cosine ≥ 0.2 in 3 of the 4 LOW bands.
- Failures give PROBE_INVALID.

**Rules.** All shares are fractions of the QA term's own direction help, used only where that help's interval is above 0.
1. **MASK.** M_LOW ≤ −0.25 (upper bound < 0, AdamW twin agrees): masking at 25% removes ≥ 25% of the QA term's direction help → the built mask-off chain, or its matched pair first.
2. **GEO(term).** κ_LOW ≥ 0.25 (lower bound > 0, AdamW twin agrees): the geometry terms cancel ≥ 25% of it.
   - Action: do not spend the 43 GPU-h on mask-off on the probe's evidence. Build the fix on the term carrying ≥ 2/3 of κ (the tap reads at layers 16/24 for l_geo and l_sf2; the QMG query embedding and L8 tokens for l_qmg), or scale every geometry→LM gradient.
   - A conflict present only on masked slots reads as MASK.
3. **CLIP.** C_sim ≤ 0.90 (upper bound < 1), or eps dominates ≥ 25% of r's LOW energy → build the LM-only clip.
4. **MIXED.** Two or more are implicated → the largest share (−M, κ, 1 − C_sim). With no common share, test first.
5. **CANNOT_TELL.** None is implicated → do not choose by the probe.

**Combination and provenance.**
- EXCLUDED needs EXCLUDED at both valid endpoints.
- The thresholds 0.25, 0.10, 0.90/1.10, 0.2 and 3%/5%, and DECOMP's 0.03, 0.10 and 95th percentile, are a priori round values.
- 1e-7 is 10 × AdamW's eps.
- 0.25 in M is the production mask probability.
- The 97.5% intervals cover two endpoints.

## 5. Statistics (`probe/gp_reduce.py`)
- **Point estimates** use exact GPU dot products of each term's gradient with r.
- **Intervals** come from 2,000 bootstrap draws resampling slots within type, reference rooms within halves, and pairs. Reference resampling uses unbiased random-sign sketches (K = 65,537), centred on the exact values.
- **κ_LOW** = −⟨mean g_GEO, r⟩ / ⟨mean g_QA, r⟩, also on unmasked slots and per route.
- **M_LOW** = 0.25 × mean(⟨g_tot|masked, r⟩ − ⟨g_tot|unmasked, r⟩) / mean⟨g_QA|unmasked, r⟩ over the natural slots.
- **AdamW twins** are point estimates on 65,536 coordinates per band, with d = c·sqrt(μ² + σ²/16) + eps from the natural slots.
- **C_sim** comes from 2,000 simulated steps; its interval from 200 resampled pools × 500 steps.
- **Also reported:** per band the projections on r̂, cosines with r and update shares; each natural step's grad norm, clip factor and LM share ψ; C_log; C_psi; the LoRA graft and removal losses.

## 6. The direct experiment: rejected as the first instrument, specified as the causal step
**The brief's version** has four one-factor Stage-2 arms plus production, read on R0-dev.
- **Cost.** About 41 GPU-h of the 4-GPU block (five 250-step arms at 20.7 s per step, 1.9 block-hours each, plus readings). That is about the run it would choose.
- **Time.** The block is booked by N2 and N3 today.
- **Power.** R0-dev's 578 direction items give a paired SE of about 2 points.
- **Horizon.** At 250 steps the gap has barely formed.
- **Conclusion.** It cannot inform 17:00 and is underpowered.

**The better form**, which the hostile read argued for and this lane accepts as the causal test, is a matched pair:
- production masking against mask-off (`1e-9`), on the native layout;
- identical weights and a fresh identical AdamW, the same seed, four-rank schedule, frames and draws;
- 400 updates of the 1,000-step learning-rate schedule (`--steps 400` would change the cosine);
- states saved at 100, 250 and 400;
- primary endpoint: paired answer-content margin on never-sampled training-pool direction rows.

Its cost is about 20 GPU-h (about 5 block-hours). It is not built, because it needs either a stop-after flag in a new trainer tar or a time-limited 1,000-step run with GCS-synced periodic saves, plus a margin reader. It tests one factor, and a null result leaves the others open.

**Order.** Run the probe first. It is on a different queue, about 10× cheaper, can return before 17:00, and says which factor the pair should test. If neither returns by 17:00, the reviewer's advice stands: defer the 43 GPU-h choice, or run the mask-off chain only under its existing ruling.

**Also rejected:**
- the end checkpoint alone;
- comparing different masked and unmasked samples;
- re-implemented losses, masking or clip;
- storing every per-sample gradient (17 GB each);
- N2's periodic saves;
- raw cosines as the decision statistic;
- inferring masks from losses.

## 7. Risks
- **Screening, not causation** (§3). A CANNOT_TELL is a likely outcome.
- **REPLAY could fail.**
  - At S, if the shell's random heads differ from s2_v12_lm's step 0.
  - At E, if an RNG draw outside the model forward shifted every later draw; E's draws are reconstructed.
  - A failure drops that endpoint.
- **DECOMP could still fail from bf16 alone at 9B.** On the tiny bf16 32-layer models, the slot residuals at E had median 0.0073, 95th percentile 0.013 and maximum 0.024 (18 slots); the gate needs ≤ 0.03 and ≤ 0.10. The smoke shows the 9B values first.
- **The reference is small.** 64 rows in 43 rooms of the training pool, all represented in Stage 2's training rooms; REF needs split-half cosine ≥ 0.2.
- **The direction endpoint was chosen after development results.** The probe is exploratory about that choice.
- **Layout.** The probe reads s2_v12_lm's bundle layout; the next run trains the native layout.
- **Memory and time are estimates, not measurements.**
  - GPU peak about 68 of 80 GB (weights 20.3, r 17.3, one gradient set 17.3, activations about 8, teacher about 2.5). Non-reentrant checkpointing frees its recomputation each pass.
  - Host about 90 of 256 GB.
  - The smoke records `cuda_max_allocated_gib` and per-step seconds.
  - Each checkpoint's statistics are written and uploaded as soon as it finishes, so a time-out after E keeps E.
- **Queue.** `general` allows 1 running and 5 submitted jobs per user. At 04:40 EST it held 4: 179918 running (58-min limit), and 179935, 179890 and 179889 pending, with 5 h of time limits between them. A probe job submitted now takes the fifth slot and runs after those unless the orchestrator reorders; a smoke first adds one more turn of the queue. `QUEUE=advanced1` is the held 1-GPU alternative; it waits behind N2 (179485) on the advanced partition's per-user node limit.

## 8. Run (not submitted)
- **Hardware.** One H100 80GB, bf16, the trainer's 1-GPU path. Its per-sample forward matches the 4-GPU run's:
  - FSDP2 casts its fp32 masters to bf16, the values the bf16 load stores.
  - Autocast casts FSDP2's fp32-held `conv1d` and geometry-head weights to bf16 at each matmul or convolution, as here.
  - `A_log`, `dt_bias` and the DeltaNet norm stay fp32 in both.
  - The step gradient sums the same per-sample bf16 gradients in fp32, in a different order.
- **Smoke** (S only: step 1 with its 16 twins, 8 reference rows, 2 extra pairs; about 35 min, limit 1 h):
  `GP_OK_TO_SUBMIT=1 PROBE_MODE=smoke QUEUE=general bash /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/grad_probe/job/submit_from_trinity.sh`
  - The wrapper checks the local probe tar against its pinned sha256, stages the tar and its sidecar to the code prefix (`--no-clobber`), reads the sidecar back, and submits one job through `submit_grad_probe.sh` over `ssh orchard`. Without `GP_OK_TO_SUBMIT=1` it only prints the two commands.
  - The smoke passes if `S/steps.json` shows step 1 `replay_ok: true` (exact) and `stats_S.json` shows `decomp_max_resid ≤ 0.03` and `offset_ok_all: true`. It also measures `cuda_max_allocated_gib` and the seconds per step.
  - Its decision line means nothing.
- **Full** (E then S; about 2.7 h, limit 4 h): the same command with `PROBE_MODE=full`. `QUEUE=advanced1` gives the held 1-GPU alternative.
- **Read-out.**
  - The job prints `GRAD_PROBE_DECISION <outcome> | statuses | valid | action [| route]`. It uploads `decision.md` (LOW table, per-band table, steps), `decision.json`, `stats.json` and `stats_<tag>.json` to `gs://cmu-gpucloud-jjyeung/spatial_v2/grad_probe_20261203/gp_s2v12lm_<mode>_v1/`.
  - Each `stats_<tag>.json` reaches `partial/` there within a minute of its checkpoint, so a time-out after E keeps E's statistics.
  - To recompute anywhere: `python -B stage/grad_probe/probe/gp_decide.py --stats stats.json --out-dir DIR`. It reads a single `stats_<tag>.json` as it is.

## 9. Decisive test
The smoke's exact replay of S step 1 is the decisive test. If the probe reproduces s2_v12_lm's logged values, it runs the trainer's objective on the trainer's data and draws. The values: loss 9.73839, l_lm 1.93459, l_geo 4.11145, l_sf2 0.54947, l_qmg 6.18936, l_zhi 0.16064 (1% + 2e-4) and grad norm 64.6644 (2%).

## 10. Status and files
See `logs/grad_probe/status.txt`.
- **Code:** `stage/grad_probe/probe/`.
- **Plan:** `plan/plan_s2_v12_lm_v4.json` (sha256 `86a851ea705662fd…`; pins the table and all four addenda).
- **Job:** `job/`:
  - `submit_from_trinity.sh` stages the probe tar and submits;
  - `submit_grad_probe.sh` runs on the Orchard login node;
  - `selfcheck_dry_grad_probe.sh` is the dry run, logged in `logs/grad_probe/dry/selfcheck_v4_*.log` (PASS for full and smoke on `general`, and full on `advanced1`);
  - `out/grad_probe_code_v4.tar.zst` is the probe tar (sha256 `3e33d9230e4ee64b5b5e69ece4276c5c83f0b732b2eac76020b7744883996610`), next to the v4 training tar (`98315bb2…`).
- **Tests:**
  - `tests/unit_gp.py` → `logs/grad_probe/unit/run4.log` (50/50);
  - `tests/decide_cases.py` → `logs/grad_probe/unit/decide_cases_v4.log` (27/27);
  - `tests/e2e_tiny.py` → `logs/grad_probe/unit/e2e10.log` (13/13).
- **Offline clip:** `logs/grad_probe/offline/clip_logs.json`.
- **Cross-check:** `stage/grad_probe/codex_read/final_v1.md`.

## 11. Cross-check (Codex `gpt-6.2-astra`, high, read-only; lane `spatial_v2_v11/grad_probe_codex`)
**Verdict:** ISSUES (11), 3 blocking.

**Main objection:** even perfect endpoint gradients cannot establish which change would have prevented the deficit; base the 43 GPU-h choice on a matched production-against-mask-off training trajectory.

**Answer:** accepted as stated about causation. The probe is a screen, and the matched pair is the causal test (§6). Rejected only as a reason not to run the probe: the pair needs the booked block and about 5 block-hours, so it cannot inform 17:00. The probe runs on another queue and tells the pair which factor to test.

| # | finding | answer |
|---|---|---|
| 1 | endpoints cannot identify the preventing intervention | accepted: outcomes screen; IMPLICATED = present conflict; matched pair specified (addendum 2 §1) |
| 2 | five of six replays use drifted weights | accepted: exact replay only at S step 1; the other steps are near replays of historical batches with stated tolerances and their power; the end-to-end test checks plumbing, not fidelity (that is unit U3) |
| 3 | AdamW quantities can select without an AdamW update | accepted: the twins only veto a sign; shrink and the LoRA share are descriptive |
| 4 | no row uniquely identifies its fix | accepted in part: masking now pairs every natural slot, the geometry-only ones included; routes are named at the loss-term level, with edge-level confirmation part of the build; clip decided by the within-run C_sim, with C_log descriptive; LoRA removed as an outcome. Kept: M uses the total gradient on purpose, because mask-off removes every mask-dependent change |
| 5 | distributed computation reconstructed; conv1d fp32 | answered: under autocast FSDP2's fp32 conv1d and head weights are cast to bf16 at each matmul or convolution, as in the probe; the same per-sample bf16 gradients are summed in fp32 in another order; the exact replay checks the norm against the 4-rank run. Wording changed to "matches up to summation order", not "parity" |
| 6 | RNG and data verification uneven | accepted: `offset_ok_all` is now in the REPLAY gate; E's draws are labelled reconstructed, with the near replay as their only evidence; non-QA inputs are verified only through the shared index mechanism (stated) |
| 7 | decision-code combination and ranking | accepted and fixed: EXCLUDED needs both endpoints; MIXED ranks only comparable LOW shares, with no winner otherwise |
| 8 | reference rewards formatting; room overlap; weights; multiplicity | accepted and fixed: answer-content CE; halves and bootstrap by room; row-weighted mean; LOW aggregate with 97.5% intervals |
| 9 | the matched pair is the better instrument | accepted as the causal step and specified; not built (block booked, about 20 GPU-h, needs a stop-after flag) |
| 10 | memory and time unverified; partial upload loses E | accepted: the smoke measures both; statistics are written and uploaded after each checkpoint; limits 4 h and 1 h |
| 11 | archive differs from the reviewed code | accepted: rebuilt as tar v4 (`3e33d923…`); the dry run checks that its members are byte-identical to the sources |
