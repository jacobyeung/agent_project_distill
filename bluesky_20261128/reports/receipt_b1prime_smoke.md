# Receipt: B1′ 1-GPU smoke and evaluation wrapper (lane `spatial_v2_v11/b1prime_smoke`, trinity-2-18)

Written 2026-12-01 14:15 ET. The smoke **passed**. The evaluation wrapper is built, all eight evaluation submissions pass their self-checking dry runs, and a CPU load test on the smoke's export passed through the wrapper's exact staging path. No R0-dev or benchmark file was opened, and no evaluation ran. Nothing named `v12` was opened. No Git, no deletions. Nothing was written on Orchard `/project` or `/home`.

## 1. Smoke job 178599
- **Submission:** the queue check showed 4 jobs on `general` (limit 5). The self-checked dry run printed `SELFCHECK_PASS job=smoke` (`stage/b1prime/dryruns/dry_smoke_B1P_SELFCHECK_RUN=2.out`, a new file; the extra variable only changes the output name). One submission: `ssh orchard 'B1P_JOB=smoke MODE=submit bash -s' < stage/b1prime/submit_b1prime.sh`, at 13:38:02 ET.
- **Run:** `general`, 1 GPU, 16 CPUs, 192G, on orchard-community-0. It started at 13:45:57 ET and ended COMPLETED 0:0 after 16 min 07 s. It was pending for 8 min, not until 14:40.
- **Logs:** live log `gs://cmu-gpucloud-jjyeung/orchard_live_logs/b1prime_v1/smoke/job_178599.log` (copy at `logs/b1prime/live_178599.log`). Watchdog status in `logs/b1prime/smoke_watch_status.txt`, written by `stage/b1prime/smoke_watch.sh`; its last line is `WATCH_EXIT state=COMPLETED`.
- **Outputs** (`gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/smoke/`): `b1prime_hf.tar` (18,819,809,280 B) + `.sha256`, `run_summary.json`, `train_log.jsonl`, `schedule_report.json`, `run_small/`.

**The smoke uses one rank** (`--nproc_per_node 1`, FSDP2 at world 1). It cannot exercise the 4-rank path, and it was not changed to ask for more GPUs.

### Read-out
| Item | Result |
|---|---|
| Rows and hash at start-up | `B1PRIME_ROWS_FILE rows=7289 sha256=42678fed…4792` = expected; K1 `069d04a0…` = pinned; `B1PRIME_DATA_OK rows=7289` |
| Schedule pins | `B1PRIME_SCHEDULE_PIN ok=True` (phase 1 `10927ee7…`, phase 2 `edaab34a…`) |
| Example self-check | `B1PRIME_EXAMPLE_CHECK ok=True`: 16 images, 20×20 grid, 1,600 image tokens, no think markup, no format instruction |
| Model load | Qwen3.5-9B FP32, `Qwen3_5ForConditionalGeneration`; `B1PRIME_DELTANET backend=solve_triangular layers_patched=24`; `B1PRIME_FSDP2 {"bf16_groups":180,"fp32_groups":48}`; init 21.8 s |
| Trainable parameters | **Smoke scope `last4`: 864,949,312** (decay 663,584,768 / no-decay 201,364,544), vision 0. The full-scope count of 8,953,803,264 is not exercised by the smoke, which never loads full scope with `--expect-lm-trainable`. It stands on the CPU proof (`B1PRIME_B0KEYS_OK`) and is checked at the full run's start (the run raises on a mismatch). |
| Forward check | `B1PRIME_FWD_CHECK seq=1743 logits_kept=10 A=9`: `logits_to_keep` works on the real model |
| Loss | finite on all 40 steps; 3.762 → 3.672 → 3.376 → 2.563 → 1.108 (step 5) → 0.093 (step 10) → 1.5e-5 (step 40); it falls on 36 of 39 steps (8 rows memorised); the grad norm falls from 51.0 to 0.002 |
| Time per forward+backward pass | **timing mode** (full LM scope, BF16 weights, no FSDP, no optimizer): `s_per_pass_mean=1.282` (passes 3–12, sequences of 1,731–1,785 tokens; the first pass took 4.46 s). **FSDP2 smoke** (FP32 masters, BF16 compute; backward only through the last 4 layers; includes AdamW and data loading): 14.44 s per 8-pass step = **1.805 s per pass** (range 14.14–15.45 s per step) |
| Peak VRAM | timing 34.3 GiB (BF16 full-scope gradients); FSDP2 smoke **52.78 GiB** (world 1: unsharded FP32 masters + last-4 AdamW) |
| Process memory | sacct `178599.batch` MaxRSS **126,929,332 K (121 GiB)** of 192G, one training process plus 6 loader workers (the peak includes export and reload) |
| Phase-1 state save | **Not exercised.** The smoke runs as phase 0, and `finish_phase` saves only phase 1, so the 36 GB FP32 save, its manifest and its upload are untested. |
| Export | `B1PRIME_EXPORT n_tensors=760 n_shards=4 total_bytes=18,819,635,168`, dtypes BF16/F32; the 15 B0 `mtp.*` tensors are not written (by design) |
| Export tar | `B1PRIME_EXPORT_TAR sha256=66570306744e989c643a9b8f448546b5acf28eac56cba10d11e9de318db7e82c`; uploaded with its sidecar (`upload_ok=True`) |
| Reload difference | `B1PRIME_RELOAD tensors_checked=760 maxdiff=0.0`; identity `2ecaebaba084aadf6e3cb18f2a4c8db66629a2128d450462e99639de91e8d95b` |
| Training rows through the evaluator's loader | 8 of 8 exact (the 8 memorised rows; answers are not a pass criterion); `B1PRIME_DONE ok=True reload_ok=True upload_ok=True` |

**One finding for the evaluation (it does not change the rule).** The B0 snapshot `c2022362` has no `generation_config.json`. Generation therefore stops only on `<|endoftext|>` (248044), not on the trained `<|im_end|>`. Under the primary protocol (strip, no prefill, no stop strings), every B1′ answer runs to the 32-token cap, for example `<answer>2</answer>\n<answer>2</answer>…`. The parser scores the first `<answer>` segment, which was correct in 8 of 8 cases. The receipt's `truncated` flag will therefore mark nearly every primary B1′ row, and each item costs 32 decode tokens. The secondary protocol stops at `</answer>` (4–8 tokens).

## 2. Full run: recomputed duration
The receipt's pass counts are 6,006 forward+backward passes per rank (phase 1: 2,628; phase 2: 3,378) over 2,000 optimizer steps. Each estimate below adds about 0.1 s per optimizer step and 15 min for load, phase-1 save, export and reload.

| Per-pass basis | s/pass | Wall | GPU-h (4 GPUs) |
|---|---:|---:|---:|
| Floor: timing mode (full backward, no FSDP numerics, no comms) | 1.28 | 2.4 h | 9.8 |
| Measured FSDP2 smoke (partial backward) | 1.81 | 3.3 h | 13.2 |
| **Central:** smoke + the other 28 layers' recompute and backward (0.75 × 1.28 × 28/32 = 0.84 s) | 2.63 | **4.7 h** | **18.8** |
| High: central + 0.4 s of 4-rank collectives per pass (unmeasured) | 3.03 | 5.4 h | 21.5 |

- **`--time`:** keep the prepared `--time=10:00:00`. It is about twice the central estimate and 1.9 times the high one. B1′-hi costs the same.
- **What the estimate rests on.** The full-scope FSDP2 pass is not measured. The central figure scales the measured FSDP2 pass by the measured cost of a full-scope backward. In the smoke, FSDP2 numerics cost about 0.5 s per pass more than plain BF16.

## 3. What is still unproven after the smoke
- **The 4-rank path:** NCCL collectives, FSDP2 sharding at world 4, zero-weight padding passes, gradient sync across ranks, the rank-sequential cold load of four FP32 copies, and the `dist.broadcast_object_list` exit.
- **Full-scope training:** AdamW memory for 8.95 B trainable parameters per rank, the full-scope backward time, and the 8,953,803,264 count at load.
- **The phase-1 FP32 save** (36 GB) with its manifest, upload and resume check. The phase transition with fresh AdamW state is proven on CPU only.
- **Host RAM with 4 ranks.** One rank peaked at 121 GiB; the full run asks for 512G.

The first 10–20 minutes of the full run show all of these except the phase-1 save, which comes at about the run's midpoint.

## 4. Evaluation wrapper (`stage/b1prime/eval_b1p/`)
- **What it does.** It loads a B1′ export exactly as B1 was loaded: the unchanged launcher `orchard_eval_qa_launch.sh` runs in HF-tar mode and the evaluator's Python is unchanged. The one new piece is a staging function, `b1p_stage_block.sh`. The generator inserts it into the campaign's submit helper `orchard_submit_gcs.sh` (`fd431f55…`) just before the launcher exec, as the m544 variant did for B1. The result is `helper_b1p_eval.sh` (sha256 `a2c7a99c…`); the whole difference is in `helper_b1p_eval.diff`.
- **What the staging step checks.** It copies `b1prime_hf.tar` and its `.sha256` to `/tmp/b1p_eval/`, then requires:
  - tar = sidecar = per-arm pin `B1P_EXPORT_SHA256`;
  - code tar = `B1P_EXPECT_CODE_SHA256`;
  - members are exactly `export/`, the index and `model-NNNNN-of-NNNNN.safetensors`.

  Any mismatch exits with code 5 before the launcher starts.
- **Generator:** `gen_b1p_eval.py`. It writes `<set>_<arm>_<protocol>_{dry,submit}.sh` for:
  - sets: `r0dev` (BENCHMARKS=r0_dev, code tar `b78cf62f…`, 3 h) and `bench` (vsi5130, revsi999, vsti450, dsi, egoexo4d_2ab; code tar `159e269e…`; 8 h);
  - arms: lr2e-6 and lr1e-5;
  - protocols: primary and secondary.
- **Protocols** (as fixed by `COMPARISON_RULE.md` §2):
  - **primary:** strip / no format instruction / no prefill / 32 tokens;
  - **secondary:** nothink / format instruction / prefill / 32 tokens.
- **Settings every script shares:** `HF_BASELINE_CONFIG_DIR` = B0 `c2022362`, `image_only`, 320 px, 16 views, greedy decoding, bf16, guard on, 1 GPU on `general`, 128G. The tar subdirectory is `export` and the model id is `B1prime/b1prime_v1_<arm>`.
- **Expected identity:** `EXPECTED_HF_BASELINE_ID=2ecaebab…`, from the smoke. The identity hashes file names and sizes only, and the full export has the same layout.
- **Outputs:** new prefixes `gs://…/spatial_v2/b1prime_v1/eval/<set>_<arm>_<protocol>`.
- **Placeholders.** Unfilled pins are written as `__UNFILLED_…__`, and every submit script refuses while one remains.
- **Brief vs rule.** The brief says "standard short prefilled format". The scripts follow the rule instead: primary is the trained, unprefilled protocol, and B0's prefilled protocol is secondary on R0-dev.
- **Benchmark code tar.** `bench` uses the sealed `159e269e` tar that evaluated the new checkpoint's six benchmarks. Confirm it equals the tar used for the new checkpoint's benchmark evaluation; I did not open that lane's files.
- **Dry runs:** `scripts_v1/dry_all.out`. All 8 print `DRYRUN_CHECK PASS`: first line `DRY RUN (not submitted):`, no new job, one staging call in the payload, and `sbatch --test-only` accepted. Each lists its unfilled pins.
- **Mock test** (local, fake tar): staging, the launcher's HF-tar lines and MODEL_ARGS work. A wrong pin and a reused path each exit with code 5.
- **Load test:** job **178632** (`preempt`, CPU only, 16 CPUs, 128G, 30 min). It ran COMPLETED 0:0 in 5 min 09 s, 14:03–14:08 ET. Script `scripts_v2/loadtest_submit.sh`; log `gs://…/orchard_live_logs/b1prime_v1/eval_loadtest/job_178632.log` (copy `logs/b1prime/loadtest_live_178632.log`). It ran the wrapper's exact steps:
  - `B1P_STAGE_OK … sha256=66570306… shards=4` (tar = sidecar = pin; code tar `b78cf62f` = pin);
  - the fetched launcher (sha `63816f0f…`, pinned): its own HF-tar lines 349–374 gave "Staged HF tar weights: 4 shards", and its MODEL_ARGS lines 397–408 were used for both protocols;
  - `describe_hf_baseline` and `_check_expected_hf_id`: identity `2ecaebab…` = expected;
  - `load_hf_baseline_adapter` (fp32 on CPU, load in 29.4 s), then 3 phase-2 training rows under primary and 2 under secondary.
- **Load-test results.** Generation settings matched the rule: primary `think_mode=strip, format=false, prefill=false, stop_strings=[]`; secondary `nothink, format=true, prefill=true, stop=["</answer>"]`. Rendered prompts end as trained (`…<|im_end|>\n<|im_start|>assistant\n`) for primary, and with `<think>\n\n</think>\n\n<answer>` for secondary. Answers were non-empty: primary 32/32/32 tokens, secondary 8 and 4 tokens. They were not exact, as expected for rows the smoke did not train on. `LOADTEST_DONE ok=True`.

## 5. Commands
**Full run** (not mine to submit; 4-GPU slot):
```
cd /scratch/jjyeung/orch_home_distill/bluesky_20261128
bash stage/b1prime/selfcheck_dry.sh full                      # expect SELFCHECK_PASS job=full
timeout 120 ssh orchard 'B1P_JOB=full MODE=submit bash -s' < stage/b1prime/submit_b1prime.sh
# B1'-hi:  bash stage/b1prime/selfcheck_dry.sh full LM_LR=1e-5;  timeout 120 ssh orchard 'LM_LR=1e-5 B1P_JOB=full MODE=submit bash -s' < stage/b1prime/submit_b1prime.sh
setsid nohup stage/b1prime/watch_b1prime.sh <jobid> gs://cmu-gpucloud-jjyeung/orchard_live_logs/b1prime_v1/full_lr2e-6 logs/b1prime/watch_<jobid>.txt > logs/b1prime/watch_<jobid>.nohup 2>&1 < /dev/null &
```
Read in the first 20 minutes:
- `B1PRIME_MODEL trainable=8953803264`;
- `B1PRIME_FSDP2`, then the first `[B1P] phase=1 step=` lines, for step time and peak VRAM;
- at the end, `B1PRIME_RELOAD … identity=2ecaebab…`. A different identity means the generator must be re-run with that `--hf-identity`.

**Evaluation, after each arm finishes** (the comparison rule's order):
```
cd /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/b1prime/eval_b1p
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
S2=$($G storage cat gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/full_lr2e-6/b1prime_hf.tar.sha256 | awk '{print $1}')
S5=$($G storage cat gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/full_lr1e-5/b1prime_hf.tar.sha256 | awk '{print $1}')   # once B1'-hi exists
/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -B -I gen_b1p_eval.py --out-dir scripts_v3 \
  --hf-identity 2ecaebaba084aadf6e3cb18f2a4c8db66629a2128d450462e99639de91e8d95b \
  --smoke-export-sha 66570306744e989c643a9b8f448546b5acf28eac56cba10d11e9de318db7e82c --export-sha lr2e-6=$S2 [--export-sha lr1e-5=$S5]
timeout 120 ssh orchard 'bash -s' < scripts_v3/r0dev_lr2e-6_primary_dry.sh     # expect DRYRUN_CHECK PASS and "unfilled pins: [none]"
timeout 120 ssh orchard 'bash -s' < scripts_v3/r0dev_lr2e-6_primary_submit.sh
# then r0dev_lr2e-6_secondary, r0dev_lr1e-5_primary, r0dev_lr1e-5_secondary (R0-dev, each read once);
# then ONLY the chosen (arm, protocol) on the benchmarks: scripts_v3/bench_<arm>_<protocol>_{dry,submit}.sh
```
Each evaluation job takes one of this user's five `general` slots. Expected wall time:
- R0-dev: about 1–1.5 h (2,169 items at about 2 s each);
- benchmarks: about 4–5 h for 7,784 items.

For a watchdog, copy `stage/b1prime/smoke_watch.sh` and point it at the job's live-log URI.

## 6. Housekeeping
- **Mistaken queue row:** my first `rg` pattern contained `rm `, so `rm_guard` queued a read-only `rg` command as the last row of `/home/jjyeung/agent_project/agent/PENDING_USER_COMMANDS.md`. It is not a deletion, and the user can tick it off.
- **Files written:**
  - `stage/b1prime/{smoke_watch.sh, loadtest_watch.sh, eval_b1p/}`;
  - `stage/b1prime/dryruns/dry_smoke_B1P_SELFCHECK_RUN=2.out{,.err}`;
  - `logs/b1prime/{smoke_submit.txt, smoke_watch_status.txt, smoke_watch.nohup, live_178599.log, loadtest_submit_1.txt, loadtest_watch_status.txt, loadtest_watch.nohup, loadtest_live_178632.log}`;
  - this receipt.
- **Watchdogs:** both stop by themselves at `WATCH_EXIT`.
