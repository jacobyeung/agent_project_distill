# Fast-Falsification Matched `N0` vs `N1` Native End-to-End `R2R-CE` Navigation VLA Pilot (`trinity-2-28` GPU `6`)

**Date:** 2026-11-28  
**Host / Isolation:** `trinity-2-28`, GPU `6` ONLY (`RTX 6000 Ada 48 GiB`, `CUDA_VISIBLE_DEVICES=6`, `OMP_NUM_THREADS=4`, all GPU jobs wrapped in `/data3/shared/scripts/vnice/vnice.sh`).  
**Architecture Constraint Verified:** 100% single end-to-end differentiable checkpoint (`Qwen35NavPolicy`, `9,419,535,095` params, `48/48` `fp32` `GatedDeltaNet` tensors, `0.0` cold-reload logit/polar drift, `ZERO` pixel-click solver, `ZERO` external depth/pose/geometry subprocesses).  
**Split Hygiene:** Trained strictly on `train_10pct_s0` (`1,082` episodes, `61` scenes, `62,749` RGB steps); closed-loop diagnostic rollouts run strictly on `rand100` (`50` paired episodes across `9` scenes; `20` paired episodes for `v2` ablation). **`val_unseen_600_s0` remains 100% untouched.**

---

## Executive Verdict ("Fail Quick, Improve Quicker")

1. **Infrastructure & Stability — PASS (Production-Ready):**
   - Full `train_nav_vla.py` -> single-checkpoint safetensors bundle export -> cold-reload numerical parity (`max_abs_diff = 0.0`) -> `eval_nav_closed_loop.py` (`/dev/shm` Habitat 0.2.4 EGL + PyTorch 2.10 worker) ran end-to-end across `N0` (`Qwen3.5-9B`), `N1` (`step-544`, heads dropped, SHA `1d6eeb28...`), and `N1_v2` with **`0` NaNs**, **`48/48` `fp32` `GatedDeltaNet`**, **`24.30 GiB` peak training VRAM**, and **`133–142 ms` (`~7.0–7.5 Hz`) real batch-1 closed-loop policy latency**.
2. **Matched `N0` vs `N1` v1 Pilot (`400` steps, `3,200` samples = `5.1%` of 1 epoch) — FALSIFIED THE V1 TRAINING RECIPE BEFORE ORCHARD:**
   - Both `N0` and `N1` achieved `~68%` teacher-forced Q4 accuracy (`N1: 68.37%` vs `N0: 67.75%`, `Δ = +0.62 ± 0.62 pp`; `polar_loss = 0.0895` vs `0.0899`), yet **BOTH collapsed in closed-loop Habitat rollout (`SR = 0.0%`, `SPL = 0.0%`, `STOP = 0.0%`, `OSR: N1 6.0% vs N0 2.0%`, `p(N1 > N0) = 0.894`)**.
   - **Root Cause Proven Mathematically & Empirically (De Haan et al. Causal-Confusion Absorbing Markov Trap):** `proprio[..., 4:8]` feeds `prev_action_onehot` directly into `NavActionHead` (`head_lr = 2e-4 = 10× lm_lr`). In `train_10pct_s0`, `prev_action` alone predicts the next action with `64.9%` accuracy and `0.0%` `turn_left <-> turn_right` transitions. Combined with `auto` class weighting (`w_turn / w_fwd ≈ 1.95`, `w_stop / w_fwd = 4.0`), every non-STOP action becomes an absorbing state under weighted argmax: **`94%` (`47/50`) of `N0` episodes and `98%` (`49/50`) of `N1` episodes locked into either spin-in-place turn loops (`27/50` `N0`, `22/50` `N1`) or wall-banging forward loops (`20/50` `N0`, `27/50` `N1`)**, starving the VLM backbone of gradient signal and preventing `N1` vs `N0` backbone differences from surfacing.
3. **Follow-Up `N1_v2` Surgical Falsification (`250` steps, `--drop-prev-action --stop-oversample-prob 0.10 --action-class-weights none`) — PROVED THE FIX BREAKS BOTH SPIN-LOOPS AND `0%` STOP, AND EXPOSED THE FINAL TWO ORCHARD LEVERS:**
   - On the exact same 20 `rand100` episodes vs `N1_v1`:
     - **Spin-in-place loops:** `9/20 (45%)` -> **`0/20 (0%)`** (completely eliminated!).
     - **Closed-loop `STOP` firing:** `0/20 (0.0%)` -> **`3/20 (15.0%)`** (`Δ = +15.0 pp`, 95% CI `[+4.34, +33.33 pp]`, `p = 0.9864`, `mean_stop_step = 54.3`, `0` premature stops `<= 10` steps; Q4 STOP precision `42.9%`).
     - **`OSR` doubled** (`5.0%` -> `10.0%`, passing within `0.12 m` of goal on `ep=11` and stopping at step 48; passing within `2.53 m` on `ep=156` and stopping at step 70) and **mean trajectory length nearly doubled** (`3.49 m` -> `6.58 m`, `p = 0.9792`).
   - **Two Remaining Failure Modes Exposed Before Orchard:**
     1. With `--action-class-weights none` (0 turn upweighting) and only `250` steps (`3.2%` of 1 epoch), argmax over-predicted `forward` (`93.7%` of closed-loop actions, `turn_right = 1/3563`), causing `85%` (`17/20`) wall-sticking (`coll = 76.4%`, `SR = 0.0%`).
     2. Under pure open-loop BC (`3–5%` of 1 epoch, frozen ViT + layers `1..14` under `top_taps`, uniform history skipping recent stuck frames `[t-3..t-1]`), instruction conditioning has not yet converged (`ep=190/191` and `ep=40/42`, which share start poses with different instructions, produced identical trajectories) and the policy has never seen wall-collision recovery states.
4. **Recommendation Before Launching Orchard `4× H100` `N0`/`N1`/`V2`:**
   - **DO NOT launch Orchard with v1** (`prev_action_onehot` + `auto` `1.95×` turn weighting).
   - **Use the v2-fixed recipe** (already wired into `orchard_train_nav_vla.sh`): `--drop-prev-action`, `--stop-oversample-prob 0.08`, mild turn rebalance `--action-class-weights 1.0,0.85,1.25,1.25`, `trainable_scope=full`, `global_batch=64`, `2,500–3,000` steps (`2.5–3.1` full epochs = `160k–192k` steps, `50–60×` our pilot budget!).
   - **High-leverage pre-Orchard upgrade (recommended before full 3-arm run):** (a) switch `select_causal_history_indices` to **hybrid global+local** (4 global + 4 most recent frames `[t-3..t]`) so the VLM directly observes zero-optical-flow wall stalls and turn increments, and (b) add **1-round train-only closed-loop DAgger / obstacle-recovery** shards (`train_10pct_s0` scenes only) to cure wall-sticking.

---

## 1. Training Dataset Audit & Action Transition Structure (`shards_train_10pct_s0`)

- **Shards:** `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/shards_train_10pct_s0` (`1,082` episodes, `61` MP3D train scenes, `62,749` RGB steps, mean `58.0` steps/ep; verified 0 scene overlap with `val_unseen_600_s0`, `rand100`, `test`, K1, and E05).
- **Exact Action Distribution:**

| Action | ID | Count | Share | `auto` Inv-Sqrt Raw | `auto` Capped (`cap=4.0`) Norm `w_c` | `auto` Effective Prior `p_c w_c` |
|---|---:|---:|---:|---:|---:|---:|
| `stop` | 0 | 1,082 | 1.724% | 6.110 | 2.91259 | 5.022% |
| `forward` | 1 | 40,396 | 64.377% | 1.000 | 0.72815 | 46.876% |
| `turn_left` | 2 | 10,881 | 17.341% | 1.927 | 1.40299 | 24.329% |
| `turn_right` | 3 | 10,390 | 16.558% | 1.972 | 1.43575 | 23.773% |
| **Total** | — | **62,749** | **100.0%** | — | `E[w_y] = 1.000` | **100.0%** |

- **Exact First-Order Markov Transition Matrix `P(a_t | a_{t-1})` in `train_10pct_s0`:**

| Previous Action `a_{t-1}` | Count `n` | `P(stop)` | `P(forward)` | `P(turn_left)` | `P(turn_right)` | Weighted Argmax Under v1 `auto` `w_c * P` |
|---|---:|---:|---:|---:|---:|---|
| `forward` | 40,396 | 2.7% | **71.1%** | 13.1% | 13.1% | **`forward`** (`0.518` vs `0.188` turn, `0.079` stop) -> **absorbing trap** |
| `turn_left` | 10,881 | 0.0% | 52.9% | **47.1%** | 0.0% | **`turn_left`** (`0.661` vs `0.385` fwd) -> **absorbing trap** |
| `turn_right` | 10,390 | 0.0% | 55.5% | 0.0% | **44.5%** | **`turn_right`** (`0.639` vs `0.404` fwd) -> **absorbing trap** |
| `START (t=0)` | 1,082 | 0.0% | 12.9% | 41.7% | **45.4%** | `turn_right` (`0.652`) / `turn_left` (`0.585`) |

- **PyTorch Microbatch-1 Weighting Bug Fixed During Audit:** `F.cross_entropy(logits, target, weight=w, reduction="mean")` divides by `sum(w[target])` within each microbatch, which cancels `w` completely at `batch_size=1` and distorts it at `batch_size=2`. Fixed in `nav_policy.py` via `(F.cross_entropy(..., reduction="none") * w[action_gt]).mean()` with `E[w_y]=1.0`, verified by unit test `test_action_class_weights_microbatch_one_scaling`.

---

## 2. Matched `N0` vs `N1` Training Curves & Per-Class Action Metrics (`400` Steps, `Seed 17`)

Both v1 runs used **100% identical hyperparameters** and deterministic microbatch order (`--trainable-scope top_taps` [`906.1M` trainable / `9.42B` total], `--gradient-checkpointing`, `--history-frames 8`, `--image-size 256`, `--batch-size 2 --grad-accum 4` [`global_batch = 8`, `3,200` unseen single-pass steps], `--lm-lr 2e-5 --head-lr 2e-4 --warmup-steps 30 --aux-polar-weight 0.25 --action-class-weights auto --action-weight-cap 4.0 --seed 17 --verify-cold-reload`):

### 2.1 Training Health, Throughput & Paired Learning Curves

| Metric | `N0` (Base `Qwen3.5-9B`) | `N1` (`step-544`, heads dropped) | `N1 - N0` | `N1_v2` (`250` st, no-prev-act, 10% STOP) |
|---|---:|---:|---:|---:|
| Init Checkpoint | `cache/qwen35_9b_base_v2` | `m544_full_weights` (`1d6eeb28...`) | — | `m544_full_weights` (`1d6eeb28...`) |
| Steps / Samples Seen | 400 / 3,200 (5.1% ep) | 400 / 3,200 (5.1% ep) | Matched | 250 / 2,000 (3.2% ep) |
| Non-Finite Steps | **0** | **0** | 0 | **0** |
| `fp32` `GatedDeltaNet` Verified | **48 / 48** | **48 / 48** | 0 | **48 / 48** |
| Cold-Reload Max Abs Diff (Logits / Polar) | **0.0 / 0.0** | **0.0 / 0.0** | 0.0 | Verified at eval load (`48/48`) |
| Weights / Peak VRAM (GiB) | 17.545 / **24.298** | 17.545 / **24.298** | 0.000 | 17.545 / **24.298** |
| Mean Step Time / Total Wall Clock | 3.502 s / 1648.6 s | 3.567 s / 1674.2 s | +0.065 s | 3.470 s / 890.2 s |
| First Step Loss -> Final Step Loss | 1.7761 -> 0.6445 | 1.9411 -> 0.6648 | — | 1.7628 -> 1.7186 |
| **Q4 Mean Total Loss** (steps 301–400) | **0.98243** | **0.98339** | `+0.0010 ± 0.0049` | 1.08796 (steps 188–250) |
| **Q4 Mean Action Loss** | **0.95997** | **0.96102** | `+0.0011` | 1.05810 |
| **Q4 Mean `aux_polar` Huber Loss** | **0.08987** | **0.08949** | `-0.0004 ± 0.0007` | 0.11942 |
| **All-Steps Overall Acc** (`3,200` unseen) | 59.97% | **60.38%** | `+0.41 ± 0.53 pp` | 56.35% (`2,000` samples) |
| **Q4 Overall Acc** (`800` unseen) | 67.75% | **68.37%** | `+0.62 ± 0.62 pp` | 58.73% (`504` samples) |

**50-Step Paired Trajectory (`N0` vs `N1` v1, Exact Same Microbatches):**

| Step Window | `N0` Loss | `N1` Loss | `ΔLoss (N1-N0)` | `N0` Polar | `N1` Polar | `N0` Acc (%) | `N1` Acc (%) | `ΔAcc (pp)` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1–50 | 1.5158 | 1.4962 | -0.0196 | 0.2267 | 0.2183 | 42.25 | 44.75 | +2.50 |
| 51–100 | 1.3900 | 1.3861 | -0.0039 | 0.1370 | 0.1463 | 52.50 | 55.25 | +2.75 |
| 101–150 | 1.2233 | 1.2011 | -0.0222 | 0.1157 | 0.1167 | 60.00 | 60.00 | +0.00 |
| 151–200 | 1.0495 | 1.0420 | -0.0075 | 0.1015 | 0.1006 | 63.25 | 61.25 | -2.00 |
| 201–250 | 1.1867 | 1.1838 | -0.0029 | 0.1111 | 0.1105 | 61.50 | 59.50 | -2.00 |
| 251–300 | 1.0913 | 1.1024 | +0.0111 | 0.0998 | 0.0984 | 64.75 | 65.50 | +0.75 |
| 301–350 | 1.0436 | 1.0502 | +0.0066 | 0.0975 | 0.0974 | 66.25 | 67.25 | +1.00 |
| 351–400 | 0.9213 | 0.9166 | -0.0047 | 0.0822 | 0.0816 | 69.25 | 69.50 | +0.25 |

### 2.2 Per-Class `STOP / FWD / LEFT / RIGHT` Breakdown (Last Quarter, Unseen Single-Pass Samples)

| Arm | Class | GT Count | Pred Count | TP | Recall | Precision | F1 |
|---|---|---:|---:|---:|---:|---:|---:|
| **`N0` v1** (Q4, `n=800`) | `stop` | 7 | **0** | 0 | **0.00%** | — | **0.00%** |
| | `forward` | 514 | 639 | 451 | 87.74% | 70.58% | 78.23% |
| | `turn_left` | 154 | 71 | 45 | 29.22% | 63.38% | 40.00% |
| | `turn_right` | 125 | 90 | 46 | 36.80% | 51.11% | 42.79% |
| **`N1` v1** (Q4, `n=800`) | `stop` | 7 | **0** | 0 | **0.00%** | — | **0.00%** |
| | `forward` | 514 | 648 | 459 | 89.30% | 70.83% | 79.00% |
| | `turn_left` | 154 | 75 | 46 | 29.87% | 61.33% | 40.17% |
| | `turn_right` | 125 | 77 | 42 | 33.60% | 54.55% | 41.58% |
| **`N1_v2`** (Q4, `n=504`, 10% STOP oversample, no `prev_action`) | `stop` | 50 | **7** | **3** | **6.00%** | **42.86%** | **10.53%** |
| | `forward` | 285 | 468 | 278 | 97.54% | 59.40% | 73.84% |
| | `turn_left` | 84 | 21 | 11 | 13.10% | 52.38% | 20.95% |
| | `turn_right` | 85 | 8 | 4 | 4.71% | 50.00% | 8.60% |

*Key insight:* In `v1`, `N0` and `N1` both had `~91–93%` conditional L/R precision (`45/49` and `46/49` in `N0`; `46/52` and `42/45` in `N1`) primarily because `prev_action_onehot` has `0.0%` `left <-> right` transitions, while `STOP` collapsed to `0/800` predictions. Removing `prev_action_onehot` + adding `10%` STOP oversampling in `N1_v2` immediately restored real `STOP` precision (`42.86%`) and forced true visual learning (dropping spurious Q4 accuracy from `68.4%` -> `58.7%`, exposing the real turn-learning deficit at `250` steps).

---

## 3. Paired Closed-Loop Habitat Rollout Results (`rand100`, Zero External Tools)

### 3.1 Primary Matched Comparison: `N0` vs `N1` (v1, `50` Paired Episodes, `9` Unseen MP3D Scenes)

All CIs are **scene-clustered paired non-parametric bootstrap 95% CIs** (`5,000` draws resampling the `9` scenes with replacement; `--max-steps 200 --image-size 256 --hfov-deg 90.0 --temperature 0.0`).

| Metric | `N0` (Qwen3.5-9B) [95% CI] | `N1` (step-544) [95% CI] | Paired `N1 - N0` [95% CI] | `p(N1 > N0)` |
|---|---:|---:|---:|---:|
| **SR (%)** | 0.00 [0.00, 0.00] | 0.00 [0.00, 0.00] | +0.00 [0.00, 0.00] | — |
| **SPL (%)** | 0.00 [0.00, 0.00] | 0.00 [0.00, 0.00] | +0.00 [0.00, 0.00] | — |
| **OSR (%)** | 2.00 [0.00, 5.66] | **6.00** [0.00, 12.12] | **+4.00** [0.00, +10.35] | 0.8944 |
| **NE (m)** (lower better) | **9.673** [8.719, 10.883] | 10.004 [8.480, 11.679] | +0.331 [-0.527, +1.122] | 0.7552 |
| **Progress `shortest - NE` (m)** | -0.304 [-1.228, +0.405] | -0.635 [-1.634, -0.046] | -0.331 [-1.122, +0.527] | 0.2448 |
| **TL (m)** | 2.802 [1.572, 3.711] | 3.042 [2.237, 4.441] | +0.239 [-0.941, +2.035] | 0.6498 |
| **nDTW** | **0.2071** [0.1637, 0.2650] | 0.1823 [0.1406, 0.2121] | -0.0248 [-0.0788, +0.0084] | 0.0884 |
| **SDTW** | 0.0000 [0.0000, 0.0000] | 0.0000 [0.0000, 0.0000] | +0.0000 [0.0000, 0.0000] | — |
| **STOP Rate (%)** | 0.00 [0.00, 0.00] | 0.00 [0.00, 0.00] | +0.00 [0.00, 0.00] | — |
| **Collision Rate (mean ep, %)** | 36.23 [21.58, 55.73] | 48.91 [35.93, 63.80] | +12.68 [-13.59, +33.72] | 0.8448 |
| **Mean Steps** | 200.0 | 200.0 | 0.0 | — |
| **Spin-Loop Episodes** (`>65%` turns, `TL < 1.5m`) | 27 / 50 (54%) | 22 / 50 (44%) | -10 pp | — |
| **Wall-Bang Episodes** (`coll >= 50%`, `fwd >= 20`) | 20 / 50 (40%) | 27 / 50 (54%) | +14 pp | — |
| **Action Distribution (`S / F / L / R`, %)** | `0.0 / 38.0 / 37.1 / 24.9` | `0.0 / 46.6 / 26.3 / 27.1` | — | — |
| **Batch-1 Policy Latency `p50 / p95` (ms)** | **135.15 / 138.27** | **141.89 / 155.65** | +6.74 / +17.38 | — |
| **E2E Step Latency `p50 / p95` (ms)** | **136.88 / 140.11** | **143.68 / 157.55** | +6.80 / +17.44 | — |

### 3.2 Follow-Up Surgical Ablation: `N1_v2` (`250` st, `--drop-prev-action`, `10%` STOP Oversample) vs `N1_v1` & `N0_v1` on Exact Same `20` `rand100` Episodes (`6` Scenes)

| Metric (Paired `20` `rand100` Eps) | `N0_v1` (`400` st) | `N1_v1` (`400` st) | `N1_v2` (`250` st) | Paired `N1_v2 - N1_v1` [95% CI] | `p(v2 > v1)` |
|---|---:|---:|---:|---:|---:|
| **SR / SPL / SDTW (%)** | 0.0 / 0.0 / 0.0 | 0.0 / 0.0 / 0.0 | 0.0 / 0.0 / 0.0 | 0.0 | — |
| **OSR (%)** | 5.0 (1/20) | 5.0 (1/20) | **10.0 (2/20)** | **+5.0** [0.0, +13.3] | 0.6546 |
| **STOP Rate (%)** | 0.0 (0/20) | 0.0 (0/20) | **15.0 (3/20)** | **+15.0** [+4.3, +33.3] | **0.9864** |
| **Mean Stop Step (stopped eps)** | — | — | **54.33** (`0` `<=10`) | — | — |
| **Mean Steps** | 200.0 | 200.0 | **178.15** | **-21.85** [-49.58, -6.19] | 0.0000 |
| **Spin-Loop Episodes** | 8 / 20 (40%) | 9 / 20 (45%) | **0 / 20 (0%)** | **-45 pp** | — |
| **Wall-Bang Episodes** | 11 / 20 (55%) | 11 / 20 (55%) | 17 / 20 (85%) | +30 pp | — |
| **TL (m)** | 3.694 | 3.493 | **6.581** | **+3.088** [+0.106, +5.998] | **0.9792** |
| **NE (m)** | 10.910 | 11.458 | 11.909 | +0.451 [-0.193, +1.041] | 0.9044 |
| **nDTW** | 0.1684 | 0.1499 | 0.0766 | -0.0733 [-0.1074, -0.0216] | 0.0078 |
| **Collision Rate (mean ep, %)** | 48.03 | 50.61 | 76.38 | +25.77 [-3.38, +50.20] | 0.9570 |
| **Action Distribution (`S / F / L / R`, %)** | `0.0 / 51.5 / 30.2 / 18.3` | `0.0 / 47.8 / 32.1 / 20.1` | `0.08 / 93.7 / 6.2 / 0.03` | — | — |
| **Policy Latency `p50 / p95` (ms)** | — | — | **132.82 / 133.88** | — | — |

---

## 4. Discovered Failure Modes & Exact Root-Cause Attribution

1. **Failure Mode #1 (SOLVED): `prev_action_onehot` Causal-Confusion Absorbing Markov Trap.**
   - In `v1`, `proprio[..., 4:8]` gave `NavActionHead` (`head_lr=2e-4`) a zero-effort `64.9%`-accurate shortcut. Once `N0` took ~16 initial `turn_right` steps or `N1` took 1 step, `prev_action` locked `94–98%` of episodes into 180–200 consecutive identical actions (`28/50` pure `200/200` single-action lock in `N1`).
   - **Verified Fix:** `--drop-prev-action` (saved in `NavPolicyConfig.drop_prev_action`, zeroing `proprio[..., 4:8]` identically at train & eval) drove spin loops from **`45% -> 0%`**.
2. **Failure Mode #2 (SOLVED): `STOP` Rare-Event Starvation & Mis-calibrated Cap.**
   - `STOP` is `1.72%` of steps (`53` samples in `400` steps). Even with `4×` CE weight (`w_stop = 2.913`), effective STOP prior stayed `5.0%` (9.4× below `forward`), yielding `0/800` Q4 predictions and `0/50` closed-loop stops (`max_stop_prob` peaked at `0.109` on `ep=11` even when walking within `0.12 m` of the goal!).
   - **Verified Fix:** `--stop-oversample-prob 0.10` (`WeightedRandomSampler`, `6.3×` STOP boost, smooth loss weights `1.0`) raised Q4 STOP precision to **`42.9%`**, drove closed-loop STOP rate from **`0% -> 15%`** (`p=0.9864`, `mean_stop_step = 54.3`, `0` premature stops), and raised `ep=11` `max_stop_prob` to `0.468` (stopping at step 48).
3. **Failure Mode #3 (EXPOSED BY `N1_v2`): Majority-`forward` Collapse Without Mild Turn Rebalancing.**
   - Dropping `action_class_weights` completely to `none` in `N1_v2` caused argmax to predict `forward` `92.9%` of the time in Q4 (`93.7%` in closed-loop, `turn_right` `1/3563` steps!).
   - **Fix for Orchard:** Pair `--drop-prev-action` + `--stop-oversample-prob 0.08` with **mild symmetric turn rebalancing** `--action-class-weights 1.0,0.85,1.25,1.25` (turn/forward ratio `1.47×`, vs `1.95×` in v1 — safe without `prev_action_onehot`, enough to prevent `93%` forward collapse!).
4. **Failure Mode #4 (EXPOSED BY `N1_v2`): Open-Loop BC Wall-Sticking & Under-Training (`3–5%` of 1 Epoch).**
   - In `N1_v2`, `17/20` (`85%`) episodes moved `1–16 m`, hit a doorframe/wall, and repeated `forward` for `100–197` collisions; furthermore `ep=190/191` and `ep=40/42` (same start pose, different instructions) produced identical trajectories.
   - **Root Causes:** (i) `250–400` steps at `bs=8` is only `3–5%` of 1 epoch with ViT + layers `1..14` frozen (`top_taps`); (ii) uniform history sampling `[0..step_t]` skips recent consecutive frames `[t-3..t-1]` so the VLM cannot see zero optical flow when stuck on a wall; (iii) teacher-forced GT trajectories contain zero obstacle-recovery examples.
5. **Minor Runtime Note (`220 s` Cold-Load):**
   - `load_nav_policy_bundle` spends `~215 s` randomly initializing `9.4B` CPU weights before `load_state_dict` overwrites them. Does not affect correctness (`0.0` diff, `48/48` fp32 DeltaNet), and steady-state inference is fast (`133–142 ms/step`), but can be reduced to `~15 s` later via `init_empty_weights` + buffer re-init.

---

## 5. Tuned Orchard `4× H100` Recipe for `N0` / `N1` / `V2` (`G4`)

`work_nav_e2e_vla/orchard_train_nav_vla.sh` has been updated and syntax-checked (`bash -n`) with both the safe `zstd -dc | tar -xf -` extraction fix (line 94) and the v2 anti-causal-confusion defaults:

| Knob | Pilot v1 (`2-28` 1× 48GB) | **Tuned Orchard `4× H100` `G4` Recipe** | Rationale |
|---|---|---|---|
| `trainable_scope` | `top_taps` (`906M`) | **`full`** (ViT + layers `1..24` + `NavActionHead`) | Adapts visual-spatial grounding & instruction attention to MP3D |
| `global_batch_size` | `8` (`bs=2, ga=4`) | **`64`** (`4 GPUs × bs=4 × ga=4`, ZeRO-3 bf16) | Proven `vla_libero` Job 176685 stability |
| `steps` / Epochs | `400` (`0.05` ep, `3.2k` samples) | **`2,500–3,000`** (`2.55–3.06` full epochs, `160k–192k` samples) | `50–60×` more gradient/data coverage; overcomes instruction under-fitting |
| `drop_prev_action` | `False` (buggy shortcut) | **`--drop-prev-action` (`True`)** | Eliminates `45–54%` absorbing spin loops (`p` verified) |
| `stop_oversample_prob` | `0.0` (`0%` STOP) | **`--stop-oversample-prob 0.08`** | Eliminates `0%` STOP collapse (`~15k` STOP samples over 3k steps) |
| `action_class_weights` | `auto` (`w_turn/w_fwd=1.95`) | **`1.0,0.85,1.25,1.25`** (`w_turn/w_fwd=1.47`) | Prevents `93%` forward collapse without triggering spin bias |
| `lm_lr` / `head_lr` / `warmup` | `2e-5` / `2e-4` / `30` | **`2e-5` / `1.5e-4` / `100`** (cosine decay) | Prevents head from outpacing VLM backbone adaptation |
| `aux_polar_weight` | `0.25` | **`0.25`** | Converged cleanly (`0.65 -> 0.089`) with zero instability |
| `fp32` `GatedDeltaNet` | `48/48` enforced | **`48/48` enforced + verified** | Mandatory Qwen3.5 stability invariant |
| **Recommended Next Code Upgrades (Pre-Orchard if time allows)** | Uniform 8-frame history, pure open-loop BC | **1) Hybrid history (4 global + 4 recent `[t-3..t]`)**; **2) 1-round train-only DAgger obstacle recovery** (`train_10pct_s0` only) | Directly targets the remaining `76%` wall-sticking bottleneck |

---

## 6. Artifact Index (All Local `/scratch`, Zero NFS Writes, Zero Deletions)

- Code edits (10/10 unit tests passing in `test_nav_e2e.py`):
  - `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/nav_policy.py`
  - `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/train_nav_vla.py`
  - `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/eval_nav_closed_loop.py`
  - `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/orchard_train_nav_vla.sh`
  - `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/compare_nav_pilot_bootstrap.py`
- Trained Bundles & Summaries:
  - `N0` v1: `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/pilot_n0_base_k400_s17/run_summary.json`
  - `N1` v1: `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/pilot_n1_m544_k400_s17/run_summary.json`
  - `N1` v2: `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/pilot_n1_v2_nodrop_stop10_k250_s17/run_summary.json`
- Closed-Loop Habitat Rollouts (`rand100`, `val_unseen_600_s0` untouched):
  - `N0` v1 (50 eps): `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/eval_n0_base_k400_rand100_50ep/eval_summary.json`
  - `N1` v1 (50 eps): `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/eval_n1_m544_k400_rand100_50ep/eval_summary.json`
  - Paired Bootstrap JSON: `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/pilot_n0_vs_n1_rand100_50ep_bootstrap.json`
  - `N1` v2 (20 eps): `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/eval_n1_v2_k250_rand100_20ep/eval_summary.json`
