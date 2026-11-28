# Orchard `4× H100` `Test L` (`B1` & `B0`) Unblock & Launch Report (`orchard_testl_v3`)

**Timestamp:** `2026-11-28T17:18Z` (`09:18 AM PT`) | **Status:** `B1` (`176685`) **RUNNING & VERIFIED HEALTHY PAST STEP 127/1,000** (`0` NaN, `1.02 s/step`); matched `B0` (`176687`) **QUEUED** immediately behind `B1`.

---

## 1. Root Cause of All Prior `Test L` Failures (Verified Empirically on `4× H100`)

Three distinct failure signatures (`176652`/`176653`, `176658`, `176668`/`176670`/`176678`) reduced to **two DeepSpeed ZeRO-2 issues on `4× H100`**, completely unrelated to `m544` weights, `GatedDeltaNet` `A_log`/`norm.weight` `dtype_diffs`, or `gradient_checkpointing`:

1. **Step-2 OOM at `bs=16, gc=false` (`176652`, `176653`, `176668`):**
   - `176668` (`B0`, untouched `kit/train_arm.sh`, `bs=16, ga=1, gc=false`) completed Step 1 (`loss=0.6983`, `gpu_peak_gib=56.60`, `gpu_after_prepare_gib=26.35`), then hit `torch.OutOfMemoryError` by `256 MiB` (`79.07 / 79.18 GiB`) on Step 2 forward after AdamW lazily allocated optimizer states during Step 1.
2. **Post-Optimizer-Step-#2 Rank-Boundary Weight Corruption (`176658` `B1`, `176670` `B0`, `176678` `B0`, `176683` `z2_safe`):**
   - `176670` (`B0` base `Qwen3.5-9B`, `bs=8, ga=2`, no `gc`, no `model.train()` patch) ruled out `m544` (`dtype_diffs`), `gc`, and OOM: loss fell smoothly through Optimizer Step #1 (`0.699 → 0.671 → 0.604 → 0.580`) and hit `loss = NaN` on micro-step 5 — immediately after Optimizer Step #2.
   - `176675` confirmed DeepSpeed `bf16: enabled: true` casts all `445` trainable parameters (including `B0`'s `linear_attn.A_log` and `dt_bias`) to `torch.bfloat16`, eliminating `m544`'s 48 `dtype_diffs` as a cause.
   - `176678` (per-step parameter + forward hook diagnostic) caught the exact corruption at `POST_STEP_4` (immediately after Optimizer Step #2): **exactly 5 tensors located at the 3 rank partition boundaries** (`0|1`, `1|2`, `2|3`) were corrupted in-place with ~`31k` `NaN` elements each, while all other ~`8.4B` parameters stayed finite:
     - `layers.5.mlp.up_proj.weight`: `31,185 / 50,331,648` NaN (rank `0|1` boundary)
     - `layers.16.linear_attn.{conv1d, norm, out_proj}.weight`: `15,242 + 56 + 15,689 = 30,987` NaN (rank `1|2` boundary)
     - `layers.26.mlp.gate_proj.weight`: `31,214 / 50,331,648` NaN (rank `2|3` boundary)
   - `176678` Case 2 (`AdamW(fused=False)`) OOMed trying to allocate `8.34 GiB` (`~2.24B` fp32 elements > `INT32_MAX = 2.147B`) for DeepSpeed ZeRO-2's single flat per-rank fp32 partition tensor.
   - `176683` (`z2_safe`, `z1_fused`, `z3_bf16`, `fsdp_z2` sweep on `B0`) proved **DeepSpeed ZeRO-3 `bf16` (`sub_group_size: 1e9`, `stage3_gather_16bit_weights_on_model_save: true`)** completely eliminates both the OOM and the rank-boundary NaN (`rc=0`, `TRAIN_COMPLETE`, `0` NaN across all 12 steps, `gpu_after_prepare_gib=18.13`, `gpu_peak_gib=53.09` at `bs=8`).

---

## 2. Verified Fix & Sealed-Kit Compliance

- **Sealed Kit Untouched:** All 5 sealed Python files (`vl_eval.py`, `vl_heads_hook.py`, `vl_replay_server.py`, `vl_server.py`, `vl_train.py`) and `/project/community/jjyeung/45e92888780e/kit` (`KIT_SHA256 = e6bccd3deea4d7ab...`) remain **100% unmodified** (`vl_train.py` already includes ZeRO-3 collective `get_state_dict` and `p.ds_tensor` norm handling).
- **Matched `B1` & `B0` Wrappers (job-local `/tmp` kit snapshot only):**
  - `/project/community/jjyeung/45e92888780e/bind/train_b1_544_z3_gcs.sh` (binds `m544` artifact `1d6eeb28f51688c4...`, heads dropped)
  - `/project/community/jjyeung/45e92888780e/bind/train_b0_z3_gcs.sh` (`VLL_RULING=user_20261111_base_yes`)
  - Exact `arm_testL.yaml` hyperparameters (`per_device_batch_size=16`, `gradient_accumulation_steps=1`, global batch `64`, `gradient_checkpointing=false`, `lr=[3e-5, 3e-4]`, `seed=17`).
  - Only `$X/kit/ds_z2.json` in the job-local `/tmp` copy is switched to DeepSpeed ZeRO-3 `bf16` (`sub_group_size: 1e9`, `reduce_bucket_size: 2e8`, `stage3_prefetch_bucket_size: 2e8`, `stage3_gather_16bit_weights_on_model_save: true`).
  - Disk hygiene: `KEEP_FINAL=0`, `COPY_STATE=0` (`<50 MB` on `/project/community`, which has `7.4 GiB` free); full `final_model/pytorch_model.pt` + norm/trace/config files upload directly from `/tmp` to `gs://cmu-gpucloud-jjyeung/vla_libero/<id>_j<JOBID>/` before `/tmp` teardown.

---

## 3. Live `4× H100 advanced` Runs (In Progress — Will Update on Completion)

| Job ID | Opaque Name | Arm | Config | Status | Verified Progress |
|---|---|---|---|---|---|
| `176685` | `a15_cot_apb1sd04` | **`B1` (`step-544`, heads dropped)** | `d5_s0`, `1,000` steps, `bs=16 ga=1`, ZeRO-3 `bf16`, `EVAL_IN_JOB=1` | **RUNNING** (`orchard-community-0`) | Step `127/1000`, `0` NaN, `loss 0.6627 → 0.3561`, `1.02 s/step` (`62.7 samp/s`), `64.86 GiB` peak (`17.58 GiB` base) |
| `176687` | `a15_cot_apb0sd04` | **`B0` (base `Qwen3.5-9B`)** | Matched `d5_s0`, `1,000` steps, `bs=16 ga=1`, ZeRO-3 `bf16`, `EVAL_IN_JOB=1` | **PENDING (`QOSMaxNodePerUserLimit`)** | Auto-starts immediately when `176685` finishes |

### `176685` (`B1`) Verified Early Trajectory (`trace.jsonl`, `nonfinite=0`)
| Step | Loss | Rank-Mean Loss | Grad Norm | `step_s` | Samples/s | `gate_proprio` | Peak VRAM (GiB) |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 0.6627 | 0.6463 | 45.32 | 110.751 | 0.6 | 0.0000 | 47.08 |
| 2 | 0.6128 | 0.5993 | 45.51 | 4.020 | 15.9 | 0.0023 | 64.85 |
| 3 | 0.6452 | 0.6531 | 48.39 | 1.348 | 47.5 | 0.0050 | 64.85 |
| 5 | 2.3998 | 2.4093 | 57.58 | 1.060 | 60.4 | 0.0107 | 64.85 |
| 10 | 2.0188 | 2.0234 | 76.64 | 1.037 | 61.7 | 0.0372 | 64.85 |
| 25 | 1.1395 | 1.1679 | 35.03 | 1.057 | 60.6 | 0.2194 | 64.85 |
| 50 | 0.4195 | 0.4406 | 23.14 | 1.112 | 57.6 | 0.7610 | 64.85 |
| 100 | 0.3811 | 0.3811 | 20.54 | 1.052 | 60.8 | 1.5406 | 64.85 |
| 127 | 0.3561 | 0.3561 | 21.09 | 1.021 | 62.7 | 1.7917 | 64.86 |
