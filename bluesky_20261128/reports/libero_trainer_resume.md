# LIBERO trainer: checkpoints and resume (code v2), 2026-12-04

Lane spatial_v2_v11/libero_trainer_resume, trinity-2-18. Status: code built and proven on tiny models; real-model smoke submitted HELD (180275, 180276, 180277), not run.

## Question
Each 8,000-step LIBERO fine-tune takes 19-22 h on the only 4-GPU block under a 24 h limit. Code v1 (`vla_libero_s2_code_v1`, a89f2e0f) writes no checkpoint, so a kill at the limit (B0m 180024 slowed 35-40 % by a neighbour on 12-03) loses the whole run. Can a new code version survive a kill without changing anything that the matched comparison depends on? B1 and B0m ran under v1.

## Answer
Yes, on the tiny-model evidence. Code v2 (`gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v2.tar.zst`, sha256 64aaab9c…09bb) is v1 plus periodic atomic checkpoints and an explicit resume. The trainer (`train_spatial_v2_libero.py`), the in-job launcher and a new `ckpt_upload.sh` changed. The other five files are byte-identical to v1. With `CKPT_EVERY=0 RESUME=0`, v2 runs v1's path.
- Run without a resume flag, v2 equals v1 bitwise (CPU), with checkpointing on and off.
- A run killed and resumed equals the uninterrupted run bitwise (CPU), including a kill during a checkpoint write.
- Checkpoints of another configuration are refused by name, and corrupt ones are skipped for the previous one.

## What a checkpoint holds
Each checkpoint is a directory `step_KKKKKK/`. It is written under `.tmp_step_KKKKKK/` and renamed into place only after `manifest.json` (written last) records the sha256 and byte count of every file.
- `rank<RR>.pt`, one per rank, holding that rank's FSDP2 local shards:
  - all parameters and buffers (FP32 master);
  - the AdamW state (exp_avg, exp_avg_sq as DTensor local shards, plus step);
  - the param-group hyper-parameters;
  - every RNG stream: Python, NumPy, torch CPU, torch CUDA on the rank device, and the DataLoader generator (current state and its state at the start of the epoch);
  - the data position (epoch, batches consumed, sampler and dataset epoch);
  - `optimizer_steps` and `trained_subsystems`.
- `meta.json` holds the run fingerprint, which a resume must match exactly:
  - code version, plus sha256 of the trainer and of the imported Python tree;
  - torch version, run id, start-bundle weights sha256, sha256 of the bundle config and aligner files, tokenizer sha256;
  - seed, total steps, schedule, optimizer, batch, accumulation, world size, sharding and recipe flags;
  - the data manifest: subset JSON sha256, episode-id list sha256, data root, and sha256 of the action and proprio normalisation statistics, which change if any action or proprio row changes.
- `train_log.jsonl` up to step K.

What is not saved, because nothing carries over between steps: the LR multiplier (recomputed from the step); the GradScaler (there is none; bf16 autocast); the per-step metric sums; `last_align_diag` (rewritten every forward); `history` (only its last record feeds the export).

Resume, `RESUME=1` (the trainer's `--resume`):
1. The in-job launcher downloads the newest `CKPT_KEEP` GCS checkpoints that have a manifest.
2. Every rank checks sha256 against the manifest. The newest checkpoint that verifies on all ranks wins; a corrupt one is skipped for the previous one.
3. A fingerprint mismatch refuses the resume and names the field.
4. The weights, optimizer state and counters are restored.
5. The data iterator is rebuilt from the epoch-start generator state. Consumed batches are skipped through the index sampler without loading them, and the generator state must then equal the saved one.
6. The RNG streams are restored last, and the run logs `RESUMED from step K`.

Other rules:
- A fresh run into a non-empty checkpoint directory is refused. So is checkpointing with `--num-workers > 0`.
- The data loader stays in the main process. Worker processes would take video decode off the CPU-bound rank threads, saving perhaps 10-20 % per step (not measured). They are a recipe risk because v1's arms ran with `num_workers=0`: prefetch, per-worker seeding and the skip-on-resume logic would all change, out of scope.
- Rank 0 uploads each checkpoint in the background to `<GCS_OUT_PREFIX>/ckpt/step_K/` with the same `gcloud storage cp` the export uses, data files first and the manifest last. It checks object sizes, then keeps the newest `CKPT_KEEP` (2) on GCS and locally.
- Size: 9.7 B FP32 parameters plus two AdamW moments is about 12 B/param, so about 116 GB per checkpoint (29 GB per rank). The tiny model gives 0.10 GB. `torch.save` streams one storage at a time from the GPU, so host memory never holds a second copy.
- Interval: `CKPT_EVERY=1000` (7 checkpoints). The blocking write budget is 180 s per checkpoint, which is 2.1 % of a 1,000-step block at 8.5 s/step. The real write and upload times are measured by the smoke; set N ≥ cost / (0.02 × step time).

## The proofs (CPU torch 2.10 and transformers 5.3.0, tiny Spatial-V2 model, synthetic data; all PASS)
The scripts are in `stage/libero_resume/proofs/` and the outputs in `logs/libero_resume/proof*_run3.out` and `proof4_run5.out`. "Bitwise" means equal bytes for:
- every `train_log` field except the step time;
- the sample-id order per rank;
- all final exported tensors;
- every later checkpoint file: parameters, AdamW state, RNG and data position.

1. **v2 uninterrupted = v1.** One process ran 20 steps (2.5 epochs) with checkpoints off and every 3 steps; four FSDP2 ranks over gloo ran 8 steps with checkpoints every 3. All bitwise.
2. **Interrupted and resumed = uninterrupted.**
   - One process: a SIGKILL after step 10 resumed from 9. A kill during the checkpoint-9 write left a partial `.tmp_step_000009` with no manifest; the run fell back to 6 and rewrote 9.
   - Four FSDP2 ranks: a kill after 7 resumed from 6, and a kill during the checkpoint-6 write fell back to 3.
   - Every case wrote at least one checkpoint after the resume, and all comparisons were bitwise.
3. **Refusals.**
   - Refused, each naming its field: seed, steps, warmup, run id, code version (a real other build), bundle sha and data manifest (valid forged copies), and world size.
   - Skipped for the previous checkpoint: a flipped byte, a truncated rank file, and a newest checkpoint with no manifest. Each fallback run then equalled the uninterrupted run bitwise.
   - Refused outright: a resume with no checkpoint, a resume into an out-dir that is not fresh, a fresh run into a used checkpoint directory, and `num_workers=1`.
4. **CUDA, one RTX 3080 Ti (GPU 0 of trinity-2-18), tolerance.** Two uninterrupted control runs already differ (loss up to 6 %, weights up to 3.4e-3; tiny bf16 model). The resumed run differs from a control by no more than the controls differ from each other: at most 1.5× on two metrics and at most 1× on the rest and the weights. The sample order is exact and the CUDA RNG is saved and restored.

## Not proven until the smoke runs (180275 → 180276, and 180277)
- The real 9.7 B model and torch 2.6 on Orchard: the CPU proofs used torch 2.10.
- The size, write, upload and download-plus-verify times, the effect of uploads on step time, the size of `/tmp` under the 3.4 TB node disk, and NCCL barriers around 29 GB per-rank writes (default timeout 10 min).
- Bitwise equality on GPU is not expected. Smoke A versus C at steps 1-20 gives the noise, and B versus C at step 30 is judged against it (`stage/libero_resume/smoke_compare.sh`).
- GCS pruning (job A keeps one checkpoint).
- A kill during an upload: by design the manifest is uploaded last, so the previous checkpoint is used.

Expected block time is about 55 min in all (A ≈ 20, B ≈ 22, C ≈ 13), above the 30 min target. Each job cold-starts (about 6 min), job B downloads 116 GB, and every job exports the 43 GB bundle.

## Rejected options
- **`torch.distributed.checkpoint`.** It can reshard, but resharding is not needed (the world size is fixed and refused otherwise). Per-rank local shards are simpler to prove bitwise.
- **Rank-0 full-state gather.** About 116 GB on one rank, an OOM risk and 10-20 min per save.
- **Checkpoint on SIGTERM at the limit.** Slurm's KillWait (about 30 s) is shorter than a save.
- **Weights-only snapshot.** It is not a resume.
- **Speeding up the data loader.** Recipe risk; see above.
- **Single-GPU smoke on `general`.** For world size 1 the trainer switches the 9.7 B model to `StatelessLowMemAdamW`, and FP32 master weights plus AdamW do not fit one GPU, so it would prove neither the recipe's state nor the four-rank path.

## Risks
- Disk and time per checkpoint at full scale are unmeasured.
- An upload failure is logged and training continues. If a kill comes before the next successful upload, the resume falls back to the older checkpoint.
- `run_summary.json` gains three keys (`code_version`, `resumed_from_step`, `ckpt_every`). No training output changes.
- A B0m rerun under v2 differs from B1 (v1) only in the code tar: proof 1 shows the training math is equal. On GPU, any rerun already differs by run-to-run noise.

## Cross-check
The cross-check was meant to be Gemini 4 Neon, which ended twice on API 503 ("high demand"). It was replaced by one NV `astra-6.2` high read-only run (`/scratch/jjyeung/nv_agent/runs/libero_resume_astra_*`).

Its three BLOCKER objections and the response to each:
- **The fingerprint missed data content and the tokenizer.** Fixed: the fingerprint now includes the normalisation statistics digest, the tokenizer sha and the data root.
- **It missed bundle config, imported code and runtime.** Fixed: the bundle config and aligner sha, the code-tree sha and the torch version were added.
- **The CPU proofs cannot show CUDA parity.** Partly answered: proof 4 covers CUDA on one GPU by tolerance, and the four-GPU smoke remains the test.

Its SHOULD-FIX findings, all applied: refuse `num_workers > 0` up front; fsync the copied log; refuse a fresh run into a used checkpoint directory; write a checkpoint after the resume in every proof and require it in the comparison; clone the RNG tensors and release the memory-mapped rank file.

Its note that a forged fingerprint tests refusal, not detection, stands. A real same-ID data change was not tested, because synthetic data has no IDs to keep.
