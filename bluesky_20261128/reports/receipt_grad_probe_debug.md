# Receipt: lane `spatial_v2_v11/grad_probe_debug` (trinity-2-18, 2026-12-03 from 06:12 EST)

Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Events: `logs/grad_probe_v5/status.txt`. Per-check watch lines: `logs/grad_probe_v5/watch.log`.

## 1. Root cause of the replay failure
The probe compared two different quantities: the trainer logged the gradient norm over rank 0's FSDP2 shards only, while the probe computed the norm of the whole step gradient.

- **What the trainer logs at step 1.**
  - **The losses.** Each rank averages the `loss_dict` values of its 4 micro-batches. The ranks then all-reduce with AVG in float64 before rank 0 writes `train_log.jsonl` (`train_stage2.py` 1770–1792). Each logged loss is therefore the mean over all 16 samples.
  - **The norm.** The trainer logs `grad_norm = float(torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0).item())` (`train_stage2.py` 1774). Every parameter is FSDP2-sharded on dim 0 (`apply_fsdp2_mixed_precision`). With reduce dtype float32, the 4 ranks' gradients are averaged (ReduceOp.AVG), so the step gradient is the mean of the 16 per-sample gradients. The norm is taken before the clip.
  - **Why the logged norm is rank 0's.** The production run (job 178405, `s2_v12_lm`) ran torch 2.6.0+cu124 with `world_size 4, sharding fsdp2`, per its own preflight and startup lines (`stage/grad_probe_v5/evidence/s2_v12_lm_log/job_178405.out`). In torch 2.6.0 the total norm stays a DTensor whose norm reduction has not yet run (`_NormPartial`):
    - DTensor gradients take the per-tensor `vector_norm` path;
    - `stack` and `vector_norm` keep the pending reduction, because 2.6.0's `common_reduction_strategy` has no reduce-op mismatch check;
    - `.item()` reaches `aten._local_scalar_dense`, which the sharding propagator special-cases (`_sharding_prop.py` 216): it returns the local value and runs no collective.
  - **The logged value.** 64.6644 is therefore the norm of the averaged step gradient over rank 0's shards, the first ceil(d0/4) rows of every parameter.
  - **The clip itself used the full norm.** `max_norm / (total_norm + 1e-6)` calls `reciprocal`, a non-linear op that forces the reduction.
  - **Source.** The torch 2.6.0 excerpts are in `stage/grad_probe_v5/evidence/torch_source_excerpts.txt`. They come from the official wheel (sha256 59e78aa0…, checked against the PyTorch index) and were read as text, not run. torch 2.10 adds the mismatch check, so there the logged value is the full norm.
- **What the probe replayed.** It ran all 16 slots (4 ranks × 4 micro-batches; loader replay U9; draws by seed and Philox offset; `offset_ok_all` true). It formed G = sum / 16 in fp32 and compared G's full norm, 132.58, with the logged value.
  - The ratio is 2.05 = 1/√0.238: rank 0's quarter of the rows holds 23.8% of the squared norm, against 25% if spread evenly.
  - "One rank's gradient against four" does not apply. The probe averaged all 16 samples, which is why the logged losses match.
- **Why three losses agree to five decimals and l_lm and l_geo do not.** The probe loads the same values in the same compute dtypes as FSDP2:
  - bf16 rounding of the same fp32 masters;
  - FP32 for DeltaNet `A_log`, `dt_bias` and `norm`, the rotary buffers and the frontend geometry heads in both;
  - the only storage difference is DeltaNet `conv1d`, which is FP32 under FSDP2. It runs under bf16 autocast in both, so the operands are equal.

  The remaining differences are bf16 execution order or kernel choice in the 32-layer LM forward. Against the log (relative):
  - **Terms computed before the LM agree to the log's precision:** `l_qmg` (micro-grounder on frozen-vision features) 1.6e-7; `l_zhi` (frontend z_hi) 5.7e-6.
  - **Terms read from the LM's hidden states differ at 1e-4 to 8e-4:**
    - `l_lm`: −7.7e-4 (CE on a few answer tokens);
    - `geo_16_depth`: +3.2e-4;
    - `geo_24_pose`: −5.5e-4. These two are tap-16/24 geometry heads, which `l_geo` averages with the frontend tap.
  - **The SF2 alignment terms differ by only 0.6–2.5e-5.** They also read the taps, but they are cosine and Gram losses near 1.0, averaged over many tokens, so they round to the same 5 decimals.

  This is the bf16 difference the replay tolerance (1% + 2e-4) was set for. `l_lm` uses 8% of its tolerance. The kernel-level source in the LM forward is not isolated. Doing so would need the 4-GPU path.

## 2. The fix (probe tar v5) and what it leaves untouched
- **Tar.** `stage/grad_probe_v5/job/out/grad_probe_code_v5.tar.zst`, sha256 `9ba6217e3867d99e6596351cc5f41c064fbccaaebb6a78788aa78857dc322875`. The diff against v4 is `stage/grad_probe_v5/diff_v4_v5.diff`.
- **The REPLAY comparison.** The grad_norm comparison now uses the replayed step gradient's norm over rank 0's FSDP2 shards (`gp_core.fsdp2_shard_norms`, entry 0) at the unchanged `gtol`: 2% exact, 5% near.
  - The full norm stays recorded as `grad_norm`. It is still the norm behind the probe's clip factor, which scales the AdamW twins and enters C_eps through the clipped step gradient.
  - All four ranks' shard norms are recorded.
- **Cost-only changes.**
  - The coordinate subsample is chosen once per job and reused at the second checkpoint. The signature (tensor names and shapes, seed, token rows) is identical, so the coordinates are identical.
  - New timing lines separate fixed costs from per-row costs.
  - U10 runs inside the job as evidence. It is not a gate.
- **Unchanged, byte for byte against v4:** `gp_decide.py`, `gp_reduce.py`, `gp_data.py`, `gp_clip_logs.py`, plan v4, `DECISION_TABLE.md` and addenda 1–4 (unit U12; dry-run member check). Every tolerance, threshold, gate and outcome rule is untouched.
- **Side finding (descriptive only; C_log selects nothing, addendum 2).**
  - `gp_clip_logs.py` (line 36) infers s2_v12_lm's clip factors as min(1, 1/logged grad_norm). Those logged norms are rank-0 norms, about half the full norm.
  - The B1′ trainer logs the full norm: it calls `gn.full_tensor()`, `stage/b1prime/b1prime/train_b1prime.py` 547–548.
  - So the design's "mean clip factor 0.124 (s2_v12_lm) vs 0.246 (B1′)" overstates s2_v12_lm's factor by about 2×; the true value is about 0.06.
  - C_log compares the two only through within-run ratios. Those cancel the scale only if rank 0's share of the norm is stable across steps.

## 3. Run time
- **Measured parts of smoke 179939 (s).**
  - staging 103; second bundle +41; dataset build and verification 73; load 149; Philox deltas 23;
  - reference 542 for 8 rows, of which about 357 is one-time setup (mostly the coordinate subsample, a randperm over about 1.7e9 coordinates per band) and about 23 per row after the first;
  - step 636 (16 natural plus 16 opposite-mask slots, each with all-term backward passes);
  - extras 21.5 per pair; LoRA 1.06 per row per pass; statistics 23; tail 38.
- **Why v4 projected 4.00 h.** It multiplied 542/8 = 67.75 s by 64 rows.
- **The v5 projection.** Setup is counted once per checkpoint and the subsample once per job; rows are costed per row. That gave about 2.5 h for E then S in one 1-GPU job on `general`.
- **From the v5 smoke's own timing lines.** The subsample took 327 s, a row 18.5 s and a step 645 s. `gp_v5_eval.py` projects **2.32 h, 58% of the 4 h limit.**
- **No 4-GPU job is needed** (no `advanced` submission).

## 4. Re-proof
- **Unit tests: 106/106** (`logs/grad_probe_v5/unit/*_r1.log`):
  - unit_v5 8/8;
  - U10 7/7: `train_stage2.main` itself under `--sharding fsdp2` on 4 gloo ranks with the tiny model; the v5 shard norms equal every rank's local norm; local torch 2.10 logs the full norm;
  - decide_cases 27/27;
  - unit_gp 50/50;
  - e2e_tiny 14/14: the gate compares the rank-0 shard norm, and the full norm would fail it on every step.
- **Dry run:** `DRYRUN_CHECK PASS` for smoke and full on `general` (`logs/grad_probe_v5/selfcheck_*_general.log`).
- **The factor, reproduced under the production torch (U10b).**
  - **Run.** `stage/grad_probe_v5/tests/u10b_dtensor_clip_item.py` ran from stdin on the Orchard login node with the e_sv python, torch 2.6.0+cu124: 4 gloo ranks on CPU, no job, no file written on Orchard. Output: `logs/grad_probe_v5/u10b_orchard_torch260.log`.
  - **Result.** On FSDP2-layout Shard(0) gradients, the trainer's expression returned each rank's local shard norm (placement `_NormPartial`):
    - rank 0 logged 117.9207, equal to the rank-0 shard norm rebuilt from the full gradient (117.9207);
    - the full norm is 237.2810, a factor of 2.012;
    - the clip applied max_norm / full norm.

    The same script under torch 2.10 returns the full norm.
  - **Why U10b and not U10.** U10, the whole FSDP2 trainer path, cannot run under 2.6.0 on CPU. 2.6.0's FSDP2 all-gather calls `record_event()` on `torch.cpu.Stream`, which has none: the cross-check found this, and the 2.6.0 source confirms it (`_fsdp_collectives.py` 171; `torch/cpu/__init__.py` 92–100). Its in-job run is evidence only and is expected to fail; this is not a confirmation.
- **New smoke `gp_s2v12lm_smoke_v5`, job 179952: SMOKE PASS at 07:50 EST.** It ran 07:20–07:47 EST, 1,612 s. Outputs: `stage/grad_probe_v5/fetch/gp_s2v12lm_smoke_v5/`, judged in `smoke_eval.json`. Under the frozen gates:
  - **REPLAY exact at S step 1: True.**
    - grad_norm over rank 0's FSDP2 shards 65.6261 against the logged 64.6644: +1.49%, tolerance 2%.
    - All four shard norms: 65.626, 64.810, 69.194, 66.402. Their root-sum-square is 133.057; the band sums give 133.056.
    - The losses are as in v4, all within 1% + 2e-4.
  - **DECOMP: True** (p95 0.0236 ≤ 0.03, max 0.0396 ≤ 0.10, 36 slots).
  - **offset_ok_all: True. REF on 8 rows (descriptive): True.**
  - **Resources.** Peak GPU 63.9 GiB allocated; host MaxRSS 180.5 GiB.
  - **Measured parts (s).** Coordinate subsample 327 (one-time); reference 18.5 per row; step 645 (slots 571, host 74). **Projected full run 2.32 h of 4 h.**
  - **U10 failed under 2.6.0, as the cross-check predicted** (`U10_DONE rc=1`). U10b stands in for it.
  - **Margin.** The pass margin is 0.5% of the value. The probe's own run-to-run spread is 0.04% (full norm 132.583 in v4, 132.638 in v5), so the pass does not hinge on run-to-run noise. The +1.5% gap to the trainer is larger than that spread. It is consistent with the bf16 backward differences that DECOMP measures (two backward paths differ by 2–4% of term norms). It lies inside the frozen 2%.
  - **Observation, not changed.** The host-side "full" grad_norm, 132.638, comes from `clip_grad_norm_` on CPU fp32 tensors. It is 0.31% below the accurate value: chunked fp32 dot products give 133.057. A local test shows CPU fp32 `vector_norm` over a 1e9-element tensor reads 2% low; 16M-element chunked dots err by 3e-5.
    - It enters only the descriptive grad_norm and, through the clip factor (0.3% high), the AdamW twins' scale and C_eps. These are sign vetoes or thresholds at 1e-7; the effect is negligible.
    - It predates v5 and was left as is, so that nothing measured changes. The REPLAY quantity uses the accurate chunked computation.

## 5. Cross-check (astra-6.2 at high effort through `nv_agent.sh --read-only`; the Codex CLI was at its usage limit until 08:44)
- **Answers** (`stage/grad_probe_v5/codex_read/nv_astra_v5/result.md`):
  - gate changed in effect: NO;
  - the layout change alters what is measured: NO;
  - replay is the trainer's step: UNSURE.
  - v5 reconstructs the right logged scalar; no shard-layout or wrapper mismatch was found.
- **Main objection (1 BLOCKING).** The 9B replay is unverified until the v5 smoke shows grad_norm_shards[0] in [63.371112, 65.957688] with the other checks passing.
  - **Answer.** That is the smoke's pass condition, so the full probe is submitted only on SMOKE PASS (`stage/grad_probe_v5/codex_read/lane_answer.txt`).
  - **Accepted limit.** An error confined to shards 1–3 would escape this scalar. No other gradient norm was logged, so this is the strongest check the log permits. The tolerance is unchanged.
- **Other findings, accepted.**
  - U10 is not independent evidence; U10b under 2.6.0 stands in for it.
  - C_log is biased (§2).
  - A partial read-out after an incomplete full job is now a `PROBE_FAILED` line, never a decision. This required a pipeline restart (pid 1538493, `smoke_watch` 179952).

## 6. Jobs and the detached pipeline
- **Ours on `general`.**
  - Smoke 179952: COMPLETED, SMOKE PASS.
  - **Full probe 179959** (`gp_s2v12lm_full_v5`, 1 GPU, limit 4:00, E then S): FULL_SUBMITTED 07:50 EST, PENDING. Our per-user limit is 1 running job. 179951 (another lane, 2 h limit) has been RUNNING since 07:47. 179954 (another lane, PENDING) has a lower priority than ours.
  - Nothing was submitted on `advanced`. Jobs 174491 and 174492 and every other job were not touched.
- **Pipeline:** `stage/grad_probe_v5/job/gp_pipeline_v5.sh`, pid 1538493 (`logs/grad_probe_v5/pipeline.pid`). Watch lines go to `logs/grad_probe_v5/watch.log`; ALARM lines to `logs/grad_probe_v5/ALARM`. It does every remaining step:
  1. **Watch.** squeue every 60 s and the live log while the job runs; 300 s after 3 advancing checks; back to 60 s on a stall; two empty 60 s checks give an ALARM line.
  2. **Death watch.** A job that leaves the queue without `GRAD_PROBE_UPLOADED` and `decision.json` gives `PROBE_FAILED`. One unchanged re-run (`…_v5b`) is allowed after an infrastructure failure.
  3. **Smoke judgment.** `stage/grad_probe_v5/job/gp_v5_eval.py smoke-eval` writes `SMOKE PASS|FAIL` with the gates, the rank shard norms, U10 and the projection. Fit requires ≤ 90% of 4 h, GPU allocated ≤ 74 GiB and host ≤ 218 GiB.
  4. **Full submission, on PASS and fit.** The cross-check answer is in place. The pipeline waits for fewer than 5 of our jobs on `general` (3-minute polls), then submits `gp_s2v12lm_full_v5` (general, 1 GPU, limit 4:00, E then S). Status: `FULL_SUBMITTED`.
  5. **Read-out.** `stage/grad_probe/probe/gp_decide.py` (byte-identical in v5) recomputes the decision from the fetched `stats.json`. The pipeline checks it against the job's own `GRAD_PROBE_DECISION` line and writes `GRAD_PROBE_DECISION … | recomputed line equals job line: True|False`.
  6. **Time box.** No SMOKE PASS by 13:15 EST gives `PROBE_ABANDONED`, and the pipeline cancels its own smoke.
- **Anchored waits.** `^[0-9-]+ [0-9:]+ E[SD]?T (GRAD_PROBE_DECISION|PROBE_FAILED|BLOCKED|DONE full)` in `logs/grad_probe_v5/status.txt`, together with job id 179959.
- **What the pipeline still does** (pid 1538493): watch 179959 (60 s while pending and after start; 300 s once stable), death watch, then the read-out with the recomputed-equals-job-line check.
- **Expected decision.** At 07:52 EST the full job's priority, 7352, was above 179954's (7304), so it should start when 179951 ends, by 09:47 EST. It runs about 2.3 h, so the decision comes by about 12:10 EST at the latest. If 179954 goes first, it comes about 2 h later, still before 16:00.

## 7. Files
- Code: `stage/grad_probe_v5/{probe,job,tests}/`; tar `stage/grad_probe_v5/job/out/grad_probe_code_v5.tar.zst` (+ `.sha256`, `.members.json`); diff `stage/grad_probe_v5/diff_v4_v5.diff`.
- Evidence: `stage/grad_probe_v5/evidence/` (torch source excerpts; production and shell job logs `job_178405.out`, `job_178871.out`); `logs/grad_probe_v5/u10b_orchard_torch260.log`.
- Logs: `logs/grad_probe_v5/{status.txt,watch.log,unit/,selfcheck_*_general.log}`; smoke outputs fetched to `stage/grad_probe_v5/fetch/gp_s2v12lm_smoke_v5/`.
- Design record: this receipt. The global rule asks for an index entry in `/data2/jjyeung/agent_project_data/distill_design/INDEX.md`. The brief limited this lane's writes to the workspace, so that entry is left to the orchestrator.
