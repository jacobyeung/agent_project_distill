# Receipt: B1′ matched control, built and proven on CPU (lane `spatial_v2_v11/b1prime_matched_control_build`, trinity-2-18)

Written 2026-12-01 13:40 ET. B1′ is Qwen3.5-9B (`c2022362`) fine-tuned naively, without geometry modules, on exactly the QA samples the Spatial-V2 language model sees in the redone Stage-2 (`s2_v12_lm` settings) and Stage-3 (`s3_v12b_cov` settings): the same rows, steps, frames, prompt text, answer tokens and LM optimiser settings. The trainer exists, both CPU proofs passed, the 4-GPU run and the 1-GPU smoke are prepared with passing self-checked dry runs, and neither is submitted. No evaluation, R0-dev or `v12`-named file was opened by any job or script of this lane. The lane did read `reports/receipt_s2_v12_prep.md` (the brief names it) and once tailed `logs/s2_v12_lm_watch_status.txt` (training progress only; it gave the Hab/Dyn4D stream lengths, which `logs/s2_v11_full1000/config_summary.json` also gives and which the code uses).

## 1. What is matched and what is not
Full table: `stage/b1prime/MATCHING_TABLE.md`.

| Quantity | Status | Evidence |
|---|---|---|
| Rows | matched: `e05_v3n_r2_s2_nodt.jsonl`, 7,289 rows, sha256 `42678fed…4792`, checked at job start; Stage-3's own loader on `e05_v3n_r2_all_verified.jsonl` gives the same 7,289 rows in the same order | `B1PRIME_S3_ORDER same_order=true records_equal=true` |
| QA samples per step | matched exactly by replaying the Spatial-V2 loaders: phase 1 (Stage-2) 8,973 samples over 1,000 steps (3–14 per step, mean 8.97; 4,557 distinct rows, up to 23 repeats); phase 2 (Stage-3) 12,000 samples (5–16 per step, mean 12; all 7,289 rows, at most 2 repeats) | schedule sha256 phase 1 `10927ee7…a9d4a9`, phase 2 `edaab34a…3e3f56`, reproduced in both proof jobs |
| Frames, resolution, visual tokens | matched: the same 16 anchor frames per sample, 320×320 bilinear, 100 merged tokens per view (1,600 per sample) | real `__getitem__` 24/24 identical; every example checked |
| Prompt and answer | matched: `Frame indices (1-indexed): […]` + row prompt, rendered by the evaluator's own `render_chat` (strip, no format instruction, no prefill); target `<answer>…</answer><|im_end|>\n`, loss on it only | target ids equal Spatial-V2's for all 7,289 rows |
| Loss normalisation, steps, LR schedule, optimiser settings, FP32 masters/BF16 compute (Spatial-V2's own FSDP2 helper), DeltaNet solver, trainable LM scope (8,953,803,264), start weights | matched | `B1PRIME_B0TRAINABLE lm_trainable=8953803264` |
| Geometry modules and streams, geometry gradients into the LM | absent by construction | favours Spatial-V2 (the measured quantity) |
| Vision LoRA (857,088 params on vision tail and merger) | Spatial-V2 only | favours Spatial-V2 |
| 25% whole-image masking | Spatial-V2 only | favours B1′ (sees images on every sample) |
| Joint vs LM-only gradient clipping | settings equal, updates cannot be | not signed; B1′ logs its clip factor |
| Visual layout | raw prefix + frame-index M-RoPE vs B0's native HF layout | by construction; B1′ trains and is evaluated in B0's layout |

## 2. Choices the design left open (none depends on evaluation data or scores)
1. **Exact replay instead of "12 QA rows per step in both phases".** The brief requires the QA samples seen to match. The design's 12 for Stage-2 was a rounded-up estimate of an unmeasured rate; the replay gives the true 8,973 Stage-2 samples (design: 12,000). Phase 2 is exactly 12 per step. This is the matched choice; it gives B1′ 25% fewer phase-1 samples than the design's conservative figure.
2. **Both phases on the one rows file** (brief override); Stage-3's 7,289 rows are the same rows in the same order.
3. **Loss weight Σ CE / 16 per step**, as Spatial-V2's LM term; the step's samples are spread round-robin over the 4 ranks with zero-weight padding passes so collectives stay symmetric.
4. **Processor `image_only`** for training, reload and evaluation, because B0 and B1 were evaluated with it (cross-check finding; `auto` gives identical ids and pixels within 6e-8).
5. **GatedDeltaNet `solve_triangular`** in training, as Stage-2 forces and Stage-3 inherits; the HF evaluator keeps transformers' reference rule, as for B0.
6. **Export:** B0's tensor names and per-tensor dtypes (712 BF16, 48 FP32); B0's 15 `mtp.*` tensors are not part of the model and are not written. Format `model-*.safetensors` + index in `b1prime_hf.tar`, the HF-tar mode the evaluator used for B1.
7. **Phase-1 FP32 checkpoint** with a manifest (sha256, LR, steps, base, rows and schedule hashes), uploaded weights-first; a resubmission resumes only if every field matches.
8. **Slot:** `advanced`, 4 GPUs, `--time=10:00:00 --no-requeue` (the campaign's 4-GPU slot); `PARTITION=preempt QOS=preempt_qos` overrides it.
9. **Logits only on the target positions** (`logits_to_keep`): the same loss, less memory.

## 3. Code
- `stage/b1prime/b1prime/`: `schedule.py` (replay + all-row data path), `data.py` (example builder on the evaluator's code), `train_b1prime.py` (trainer, export, reload; modes `full`, `smoke`, `timing`), `cpu_proof.py`, `job_body.sh`.
- Code tar `gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/code/b1prime_code_v2.tar.zst`, **sha256 `aacd3089fc1e2769f702eb30dc22ea314ddd36b1696c9ff3987cf1bdffe51532`** (+ `.sha256`; local copy `stage/b1prime/b1prime_code_v2.tar.zst`). Imported Spatial-V2 code: `spatial_v2_code_s3_v11.tar.zst` `159e269e…ef0b`, both verified against sidecar and pin at job start. v1 (`c2eed121…`) ran proof 1 only.
- Submit helper `stage/b1prime/submit_b1prime.sh` (pattern of `orchard_submit_gcs.sh`); self-check `stage/b1prime/selfcheck_dry.sh`; watchdog `stage/b1prime/watch_b1prime.sh`.
- Start-up line of every job: `B1PRIME_ROWS_FILE rows=7289 sha256=42678fed…`, then `B1PRIME_SCHEDULE_PIN ok=True` (training refuses to start otherwise).

## 4. Proofs (Orchard `preempt`, CPU only, 16 CPUs)
**Job 178588** (code v1, COMPLETED 0:0, 7 min 14 s) and **job 178594** (code v2, COMPLETED 0:0, 7 min 04 s). Decisive lines (178594):
- `B1PRIME_ALLROWS … joined 7289, rejected 0, guard_hits 0 (a86f177c…), rows_on_dev_twins 0 (30 scenes + 1 sibling), contact_select_fail 0, encode_fail 0, max_text_tokens 166, stage3_qa_rows 7289`
- `B1PRIME_SPOTCHECK {"checked": 24, "ok": 24}`; `B1PRIME_S3_ORDER same_order=true`; `B1PRIME_SCHEDULE_PIN ok=True`
- **`B1PRIME_DATA_OK rows=7289`**
- `B1PRIME_EXAMPLES distinct_rows=7289 phase1_sample=200 built=7489 bad=0 max_seq=1798` → `B1PRIME_EXAMPLES_OK rows=7289`
- `B1PRIME_PROCESSOR_PARITY same_input_ids 24/24, same_grid 24/24, max_abs_pixel_diff 5.9e-08`
- `B1PRIME_VALIDVIEWS` 0 of 8,973 and 0 of 12,000 samples show an invalid view
- `B1PRIME_B0KEYS_OK` (760 model tensors all in B0's checkpoint; trainable 8,953,803,264; decay/no-decay 7,342,915,584 / 1,610,887,680)
- Tiny Qwen3.5 (B0 tokenizer, processor, chat template; random 2-layer weights) on real rows and frames: smoke 25 steps, loss 12.34 → 10.38; full-mode replay of 3+3 steps with the phase transition, phase-1 save with manifest, export, and cold reload through `load_hf_baseline` + `HFBaselineAdapter.generate` on K1 media: `B1PRIME_RELOAD tensors_checked=49 maxdiff=0.0`, `B1PRIME_DONE ok=True`.
- FSDP2 over gloo on CPU fails in torch 2.6 (`'Stream' object has no attribute 'record_event'`): FSDP2 has no CPU path here, so this informational test proves nothing either way.
- Logs: `gs://cmu-gpucloud-jjyeung/orchard_live_logs/b1prime_v1/proof/job_{178588,178594}.log`; outputs `gs://…/spatial_v2/b1prime_v1/proof/job_*/`; schedules copied to `logs/b1prime/proof_178588/`; watchdog logs `logs/b1prime/watch_{178588,178594}.txt`.

## 5. Smoke (1 GPU): prepared, not submitted
`ssh orchard 'B1P_JOB=smoke MODE=submit bash -s' < stage/b1prime/submit_b1prime.sh` (`general`/`general_qos`, 1 GPU, 16 CPUs, 192G, 2 h; add `PARTITION=preempt QOS=preempt_qos` for preempt). It measures full-scope forward+backward time per pass (12 passes, BF16, no optimizer), then runs FSDP2 at world 1 with the last 4 decoder layers trainable (full AdamW state does not fit one GPU) for 40 steps on 8 rows, exports the full model, reloads it through the evaluator path, verifies every tensor and answers 8 training rows. Self-checked dry run: `SELFCHECK_PASS job=smoke` (`stage/b1prime/dryruns/dry_smoke.out`). About 45 min.

## 6. The full run: prepared, not submitted
- **Command:** `ssh orchard 'B1P_JOB=full MODE=submit bash -s' < stage/b1prime/submit_b1prime.sh`; B1′-hi: `LM_LR=1e-5 B1P_JOB=full MODE=submit …` (separate output prefix `full_lr1e-5`).
- **sbatch:** `sbatch --parsable --job-name=a15_b1p_full --partition=advanced --qos=adv_4gpu_qos --nodes=1 --ntasks=1 --gpus-per-node=4 --cpus-per-task=32 --mem=512G --time=10:00:00 --no-requeue --output=/tmp/a15_b1p_full_%j.out --error=/tmp/a15_b1p_full_%j.err --export=ALL --wrap <1328-byte bootstrap>`.
- **Outputs (new, empty prefixes):** `gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/full_lr2e-6/` (`b1prime_hf.tar` + `.sha256`, `run_summary.json`, `train_log.jsonl`, `phase1/`), live log `gs://…/orchard_live_logs/b1prime_v1/full_lr2e-6/job_<id>.log`.
- **Dry runs:** `SELFCHECK_PASS job=full` and `SELFCHECK_PASS job=full LM_LR=1e-5` (first line `DRY RUN (not submitted):`, no new job in `squeue -u jjyeung`; `sbatch --test-only` accepted the request).
- **Duration (arithmetic, not measured):** each rank runs 6,006 forward+backward passes (phase 1 2,628, phase 2 3,378; ceil(samples/4) per step) of about 1,770 tokens. At 0.4–1.5 s per pass (FLOP count at 35–45% H100 utilisation; the upper value assumes half of Spatial-V2's measured 3.4 s micro-batch is its LM) plus about 0.5 s per optimiser step and 30 min of load, phase-1 save and export: **about 1.5–3 h wall, 6–12 GPU-h**. Upper bound with Spatial-V2's full 3.4 s per pass: 6 h, 24 GPU-h. `--time` is 10 h. The smoke's `B1PRIME_TIMING` line replaces this estimate with a measurement. B1′-hi costs the same again; evaluation about 3 GPU-h per arm (design).
- **Watchdog:** `setsid nohup stage/b1prime/watch_b1prime.sh <jobid> gs://cmu-gpucloud-jjyeung/orchard_live_logs/b1prime_v1/full_lr2e-6 logs/b1prime/watch_<jobid>.txt &` (1-min checks for the first 30 min of RUNNING, then 2/5/10 min; state + live step line; alarms on no step for 15 min, error signatures, two ssh failures; never acts on the job). Tested on both proof jobs.

## 7. Comparison rule
`stage/b1prime/COMPARISON_RULE.md`, written **2026-12-01 13:09:44 ET**, amended 13:25:39 ET after the cross-check, both before any B1′ step or reading existed. Same evaluator, items, 16 views, parser and scorer; R0-dev first, read once per arm and protocol; the (arm, protocol) with the highest R0-dev micro becomes the B1′ reading (favours the control); then vsi5130, revsi999, vsti450, dsi, egoexo4d_2ab once. Per-category macro; paired bootstrap 10,000 draws, seed 0; WIN if diff > +1.0 and the 95% interval excludes 0, LOSS symmetric, else TIE. Combined copy with the matching table: `/data2/jjyeung/agent_project_data/distill_design/B1PRIME_MATCHED_CONTROL_20261201.md`.

## 8. Cross-check (GPT-6.2 Astra, high effort, read-only)
Codex `gpt-6.2-astra` refused with a usage limit until 15:07 (`stage/b1prime/codex_read/transcript_attempt1_usage_limit.log`), so the same model ran through the NV gateway (`nv_agent.sh --read-only --model astra-6.2 --effort high`, attested `openai/openai/gpt-6.2-astra`, wrapped as lane `spatial_v2_v11/b1prime_codex_read`). Output `stage/b1prime/codex_read/nv_final.md`, `VERDICT: ISSUES`. It found the schedule, text, image and target matching sound and no path for evaluation data into training.
| Finding | Action |
|---|---|
| 1 schedule pins unfilled | fixed (pins from proof 1, reproduced by proof 2) |
| 2 vision LoRA, geometry gradients, masking make it a recipe comparison, not architecture alone | accepted as scope: rule and table say "geometry modules and their training recipe"; rejected adding a LoRA-matched arm now (design §6 says no LoRA; another arm is the orchestrator's call) |
| 3 joint vs LM-only clipping: settings match, updates do not | accepted: stated in the table, clip factor logged, non-finite grad norm now fails as in Spatial-V2; the joint norm cannot be reproduced without geometry |
| 4 B0/B1 evaluated with `image_only`, rule said `auto` | fixed everywhere; parity measured |
| 5 DeltaNet solver differed | fixed (`solve_triangular`) |
| 6 invalid views might be masked in Spatial-V2 | checked: 0 occurrences |
| 7 resume could load a foreign checkpoint | fixed (manifest with digest, LR, steps, base, rows and schedule hashes; weights uploaded first) |
| 8 export could pass on a sample of tensors; upload failure not fatal | fixed: every tensor compared after reload, upload or reload failure exits non-zero on all ranks, the rule requires the tar sha256 at evaluation; training-row answers are not a criterion |
| 9 no multi-rank acceptance test | partly: full mode now refuses anything but 4 CUDA ranks under FSDP2; a multi-GPU test cannot run today (see §9) |

## 9. What stays unproven
Everything that needs a GPU: model load at 9B on 4 ranks, FSDP2 sharding of this wrapper (Spatial-V2 uses the same helper on the same HF class), memory, step time, NCCL with zero-weight padding passes, gradient checkpointing under FSDP2 on the HF model, the 36 GB phase-1 save and upload, the 9B export, the bf16 cold reload on GPU, and the GPU timing. The smoke covers load, FSDP2 at world 1, `logits_to_keep` on the real model, export, reload and timing; it does not cover 4-rank collectives or full-scope AdamW memory, which only the full run's first steps show. The evaluation of B1′ needs a submit wrapper that stages `b1prime_hf.tar` from GCS into the eval launcher's HF-tar mode (as the m544 helper did for B1); it is not built.

## 10. For the orchestrator to decide
1. Whether the 1-GPU smoke may run (on `general` or `preempt`) before the full run, or the full run goes first on the 4-GPU slot.
2. When the 4-GPU slot runs B1′ (2e-6) and B1′-hi (1e-5), and on which partition.
3. Whether a vision-LoRA-matched arm is wanted for an architecture-only claim.
