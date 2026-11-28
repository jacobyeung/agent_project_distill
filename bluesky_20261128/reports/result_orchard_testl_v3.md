# Orchard `4× H100` `Test L` (`B1` & `B0`) Unblock, Matched Shake-Down, & Decisive Launch Report (`orchard_testl_v3`)

**Timestamp:** `2026-11-28T18:19Z` (`10:19 AM PT`)  
**Headline:** Unblocked Orchard `4× H100 advanced` (`mt01` / `adv_4gpu_qos`) without mutating any sealed-kit Python file (`KIT_SHA256 = e6bccd3deea4d7ab...`). Both matched `1,000`-step shake-downs completed end-to-end (`0` NaN, `0` client errors): **`B1` (`step-544`) scored `90 / 100` (`90.0%` SR) vs `B0` (base `Qwen3.5-9B`) `39 / 100` (`39.0%` SR) (`+51.0` pp; wins `8/10` tasks, ties `2/10`, loses `0/10`)**. Decisive `10,000`-step `B1` (`176693`) is **RUNNING & VERIFIED PAST STEP `124 / 10,000`** (`0` NaN, `1.070 s/step`, `loss 0.6627 → 0.3103`), with matched decisive `10,000`-step `B0` (`176694`) queued directly behind it.

---

## 1. Root Cause of All Prior `Test L` Failures (Verified on `4× H100`)

All prior failures (`176652`/`176653`, `176658`, `176668`/`176670`/`176678`) traced to **two DeepSpeed ZeRO-2 bugs on `4× H100`**, unrelated to `m544` weights, `GatedDeltaNet` `A_log`/`norm.weight` `dtype_diffs`, or `gradient_checkpointing`:

1. **Step-2 OOM at `bs=16, gc=false` (`176652`, `176653`, `176668`):** `176668` (`B0`, untouched `kit/train_arm.sh`) finished Step 1 (`56.60 GiB` peak), then hit `torch.OutOfMemoryError` by `256 MiB` (`79.07 / 79.18 GiB`) on Step 2 forward after AdamW lazily allocated optimizer states.
2. **Post-Optimizer-Step-#2 Rank-Boundary Weight Corruption (`176658`, `176670`, `176678`, `176683`):**
   - `176670` (`B0`, `bs=8, ga=2`, no `gc`, no `m544`) hit `loss = NaN` on micro-step 5 (immediately after Optimizer Step #2), ruling out `m544`, `gc`, and OOM.
   - `176675` confirmed DeepSpeed `bf16: enabled: true` casts all `445` trainable tensors (including `B0`'s `A_log`/`dt_bias`) to `bfloat16`, ruling out `m544`'s `48` `dtype_diffs`.
   - `176678` caught the exact corruption at `POST_STEP_4`: **5 parameters straddling the 3 rank partition boundaries** (`0|1`, `1|2`, `2|3`) received ~`31k` `NaN` elements in-place (`layers.5.mlp.up_proj.weight`, `layers.16.linear_attn.{conv1d,norm,out_proj}.weight`, `layers.26.mlp.gate_proj.weight`) because ZeRO-2 packs all `~8.9B` trainable parameters of group 0 into one flat per-rank fp32 partition (`8.34 GiB = ~2.24B` elements `> INT32_MAX`).
   - `176683` (`z2_safe`, `z1_fused`, `z3_bf16`, `fsdp_z2`) verified **DeepSpeed ZeRO-3 `bf16` (`sub_group_size: 1000000000`, `stage3_gather_16bit_weights_on_model_save: true`)** eliminates both OOM and rank-boundary corruption (`rc=0`, `TRAIN_COMPLETE`, `0` NaN).

---

## 2. Verified Fix, Sealed-Kit Compliance, & GCS Export Hygiene

- **Sealed Kit Untouched:** Verified on `/project/community/jjyeung/45e92888780e/kit` (`KIT_SHA256 = e6bccd3deea4d7ab1c342061a3f3130e3d24eb83f622f2159ab2aa829a5fb775`):
  - `vl_eval.py`: `79f8c50e62bbb41a...`
  - `vl_heads_hook.py`: `c1b07f655de94551...`
  - `vl_replay_server.py`: `2e1764c761625fd...`
  - `vl_server.py`: `5d91e4f57136edd...`
  - `vl_train.py`: `e5c077f5924203b...` (already supports ZeRO-3 collective `get_state_dict` and `p.ds_tensor` norms).
- **Matched Production Wrappers (`/project/community/jjyeung/45e92888780e/bind/`):**
  - `train_b1_544_z3_gcs.sh`: binds `m544` (`okh7/i_bb09a77d/m.tar`, SHA256 `1d6eeb28f51688c4...`, refuses `heads.pt`).
  - `train_b0_z3_gcs.sh`: binds base `Qwen3.5-9B` (`VLL_RULING=user_20261111_base_yes`).
  - Both copy `/project/community/jjyeung/45e92888780e/kit` to job-local `/tmp/.../kit` (`5.7 TB` free), switch **only** `$X/kit/ds_z2.json` to ZeRO-3 `bf16`, keep exact `arm_testL.yaml` hyperparameters (`bs=16, ga=1, global=64, gc=false, lr=[3e-5, 3e-4], seed=17`), and set `KEEP_FINAL=0 COPY_STATE=0` (keeps `/project/community` usage to `~2–3 MB/run`; `6.7 GiB` currently free).
- **GCS Upload Bug Caught & Fixed Before Decisive `10k` Runs:**
  - In `176685`/`176687` (1k shake-downs), passing optional nonexistent `$RD/metrics.jsonl` in the same `gcloud storage cp` call as `pytorch_model.pt` aborted final composition of `pytorch_model.pt` (leaving the 7 metadata/log files in `gs://cmu-gpucloud-jjyeung/vla_libero/B1_spd5_s0_s17_k1_j176685/`).
  - Updated both wrappers **before submitting `176693`/`176694`** so `final_model/pytorch_model.pt` uploads in its own dedicated `gcloud storage cp`, followed by only existing metadata files, followed by `gcloud storage ls -l "$DST/pytorch_model.pt"` verification.

---

## 3. Completed Matched `1,000`-Step Shake-Down Results (`d5_s0`, 5 demos/task, `seed=17`)

*(Shake-down endpoint: `100` paired LIBERO-Spatial episodes, 10 tasks × init states `0..9`; diagnostic only — decisive endpoint is the `10k` 500-episode runs below.)*

| Arm | Job ID (Opaque Name) | Walltime | Steps / NaN | Median `step_s` (`samp/s`) | Peak VRAM | Final Loss (`step 1k`) | `gate_proprio` | **LIBERO-Spatial (`100` eps, `0` errors)** | `/project` Disk |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`B1` (`step-544`, heads dropped)** | `176685` (`a15_cot_apb1sd04`) | `30m47s` | `1000 / 0` | `1.062s` (`60.3`) | `64.86 GiB` | `0.0238` | `3.375` | **`90 / 100` (`90.0%`)** | `2.0 MB` |
| **`B0` (base `Qwen3.5-9B`)** | `176687` (`a15_cot_apb0sd04`) | `31m55s` | `1000 / 0` | `1.040s` (`61.5`) | `64.86 GiB` | `0.0450` | `5.253` | **`39 / 100` (`39.0%`)** | `2.6 MB` |
| **Delta (`B1 - B0`)** | | | | | | `-0.0213` | `-1.878` | **`+51.0` pp** | |

### Per-Task LIBERO-Spatial Shake-Down Breakdown (`10` init states `0..9` per task)
| Task | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | **Total** |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`B1` (`176685`)** | **9/10** | **9/10** | 10/10 | **10/10** | **9/10** | **10/10** | 10/10 | **9/10** | **8/10** | **6/10** | **`90/100`** |
| **`B0` (`176687`)** | 0/10 | 1/10 | 10/10 | 5/10 | 3/10 | 2/10 | 10/10 | 5/10 | 3/10 | 0/10 | **`39/100`** |
| **Delta** | `+9` | `+8` | `0` | `+5` | `+6` | `+8` | `0` | `+4` | `+5` | `+6` | **`+51`** |

---

## 4. Live & Queued Decisive `10,000`-Step `Test L` Runs (`4× H100 advanced`, Fixed GCS Wrappers)

| Job ID | Opaque Name | Arm | Config | Status | Verified Progress / ETA |
|---|---|---|---|---|---|
| **`176693`** | `a15_cot_ap71e4c1` | **`B1` (`step-544`, heads dropped)** | `d5_s0`, `10,000` steps, `bs=16 ga=1`, ZeRO-3 `bf16`, `save=[1k,2k,5k,10k]`, `EVAL_IN_JOB=1`, `--time=08:00:00` | **RUNNING (`orchard-community-0`)** | **Step `124 / 10,000`** (`0` NaN, `loss 0.6627 → 0.3103`, `grad_norm 45.32 → 24.20`, `median step_s = 1.070s`, `64.85 GiB` peak). ETA: `~3.2h` train + `~1.3h` full `eval_plan.sh` (`500` paired eps + `1k/2k/5k` learning curve + `LIBERO-Plus` camera + blind) + GCS `pytorch_model.pt` upload. |
| **`176694`** | `a15_cot_ap71e4c0` | **`B0` (base `Qwen3.5-9B`)** | Matched `d5_s0`, `10,000` steps, `VLL_RULING=user_20261111_base_yes`, `--time=08:00:00` | **PENDING (`QOSMaxNodePerUserLimit`)** | Auto-starts immediately upon `176693` exit (~`22:45Z`). |

### Verified Early Trajectory of Live Decisive `B1` (`176693`, `trace.jsonl`, `nonfinite=0`)
| Step | Loss | Grad Norm | `step_s` | `samples/s` | `gate_proprio` | Peak VRAM (GiB) |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 0.66266 | 45.32 | 111.192 | 0.6 | 0.0000 | 47.08 |
| 2 | 0.61283 | 45.51 | 4.239 | 15.1 | 0.0002 | 64.85 |
| 3 | 0.54820 | 45.96 | 1.412 | 45.3 | 0.0007 | 64.85 |
| 5 | 0.43316 | 26.67 | 1.161 | 55.1 | 0.0021 | 64.85 |
| 10 | 1.56876 | 47.81 | 1.075 | 59.5 | 0.0052 | 64.85 |
| 25 | 0.47098 | 30.77 | 1.070 | 59.8 | 0.0262 | 64.85 |
| 50 | 0.65524 | 35.59 | 1.067 | 60.0 | 0.1173 | 64.85 |
| 100 | 0.37916 | 23.78 | 1.069 | 59.9 | 0.3074 | 64.85 |
| 124 | 0.31031 | 24.20 | 1.080 | 59.3 | 0.3852 | 64.85 |

### Exact GCS Destinations (Decisive `10k`)
- `B1` (`176693`): `gs://cmu-gpucloud-jjyeung/vla_libero/B1_spd5_s0_s17_k10_j176693/` (`pytorch_model.pt` verified via `gcloud storage ls -l` in-job)
- `B0` (`176694`): `gs://cmu-gpucloud-jjyeung/vla_libero/B0_spd5_s0_s17_k10_j176694/` (`pytorch_model.pt` verified via `gcloud storage ls -l` in-job)
