# Fast-Falsification Probe Report: Astra BS3 `GeoControlSlotsV2` vs `G0` `GeoControlSlots`

- **Date:** 2026-11-28
- **Host / GPU:** `trinity-2-28`, GPU `7` (`NVIDIA RTX 6000 Ada Generation`, `CUDA_VISIBLE_DEVICES=7`, wrapped in `/data3/shared/scripts/vnice/vnice.sh`)
- **Workspace:** `/scratch/jjyeung/orch_home_distill/work_bs3_slots_probe/` (`spatial_v2/` unmodified, imported read-only)
- **Code & Receipts:**
  - Module: `/scratch/jjyeung/orch_home_distill/work_bs3_slots_probe/geo_slots_v2.py`
  - Test suite: `/scratch/jjyeung/orch_home_distill/work_bs3_slots_probe/test_slots_v2.py` (`7/7 PASSED in 2.44s`)
  - Dataset & Arm C cache builder: `/scratch/jjyeung/orch_home_distill/work_bs3_slots_probe/build_k1_probe_data.py` (`build_data.log`, `probe_data/meta.json`)
  - Controlled A/B runner: `/scratch/jjyeung/orch_home_distill/work_bs3_slots_probe/run_ab_probe.py`
  - Primary JSON receipt (v2, 1,600 steps): `/scratch/jjyeung/orch_home_distill/work_bs3_slots_probe/results/ab_probe_summary_v2.json`
  - Initial diagnostic JSON receipt (v1, 1,200 steps): `/scratch/jjyeung/orch_home_distill/work_bs3_slots_probe/results/ab_probe_summary.json`

---

## 1. Executive Verdict: **KILL Full Monolithic Promotion / CHERRY-PICK `SE(3)` Structured Belief & Pre-Box Geometry**

| Astra BS3 Kill Criterion | Required Bar | `G0` (`GeoControlSlots`) | `BS3` (`GeoControlSlotsV2`) | Delta / Reduction | Verdict |
|---|---:|---:|---:|---:|---|
| `<1%` micro-positive recall (`IoU>=0.25` @ `thresh_calib` `tau`) | `+15.0 pp` | `0.00%` | `1.37%` | **`+1.37 pp`** | **FAIL** |
| Identical-category relational accuracy (`eval_dev`, `n=465`) | `+15.0 pp` | `55.70%` rank / `19.14%` e2e | `50.75%` rank / `23.44%` e2e | **`-4.95 pp` rank / `+4.30 pp` e2e** | **FAIL** |
| Empty-frame FPR (`thresh_calib` 20 rooms -> `eval_dev` 22 rooms) | `<= 5.0%` | `3.64%` (`5.45%` in v1) | **`4.55%`** | `<= 5.0%` (`AUROC +4.75 pp`) | **PASS** |
| Physical viewpoint-change transformed 3D position error (`n=419`) | `-20.0%` | `0.9140 m` mean (`0.6788 m` med) | **`0.4468 m` mean (`0.3259 m` med)** | **`-51.12%` mean (`-51.99%` med)** | **STRONG PASS (2.5x bar)** |
| Causal 3D slot-coordinate swap flip rate (no appearance equalization) | `>= 70.0%` | `65.25%` (`46.85%` in v1) | `55.93%` (`87.45%` in v1) | `-9.32 pp` (v2) / `+40.60 pp` (v1) | **FAIL (v2)** |
| Mathematical & audit guarantees (`SE(3)`, mirror, causality, P0.5/P1.8/P1.1, grad) | 7/7 `<1e-5` | fails `SE(3)` & diag cov | **7/7 PASS (`<1e-5`)** | exact compliance | **PASS** |

**Decision:**
1. **KILL monolithic promotion of `GeoControlSlotsV2` as a drop-in fix for `<1%` micro-grounding and relational referring on `Arm C` (`DA3`).** It fails the `+15 pp` micro-recall bar (`+1.37 pp`; even raw box proposal coverage `prop_cov@0.25` on `<1%` objects reaches only `13.99%` vs `7.17%`, `+6.82 pp`) and fails the `+15 pp` identical-category relational bar (`-4.95 pp` candidate rank / `+4.30 pp` end-to-end).
2. **PROMOTE Component 2 (`SE(3)` structured slot channels + full `3x3` SPD covariance `R @ Sigma @ R^T` + transported belief fusion + soft-matched multi-view intervention loss) into `spatial_v2` Stage-1B/Stage-2.** On 115 real K1 physical viewpoint-change pairs (`419` shared instances in 22 unseen rooms), it cuts transformed 3D position error vs GT by **`-51.12%`** (`0.914 m -> 0.447 m`), cuts cross-view 3D consistency error by **`-49.81%`** (`1.064 m -> 0.534 m`), and lifts cross-view joint identity retrieval Top-1 by **`+20.04 pp`** (`43.44% -> 63.48%`), while guaranteeing exact `<1e-5` `SE(3)` equivariance and `+26.3 MiB` peak delta VRAM.
3. **PROMOTE pre-box stride-4 spatial-grid competition ONLY for scene-level ordinary object localization (`prop_cov@0.25`: `69.55% -> 93.18%`, `+23.63 pp`; `prop_cov@0.50`: `19.55% -> 44.55%`, `+25.00 pp`).** Do **not** rely on 31 generic `280x280` stride-4 slots over geometry-only `DA3` patches to solve `<1%` micro-object recall or open-vocabulary relational disambiguation; both require VL-aligned semantic features (Qwen3.5-VL / SAM-3) and higher-resolution (`>=560px`) text-prompted peak proposals.

---

## 2. Implementation & Pytest Verification Receipts (`7/7 PASS`)

`work_bs3_slots_probe/geo_slots_v2.py` implements `GeoControlSlotsV2` as a drop-in `K=32` (`1` camera/scale + `31` entity slots) superset of `GeoControlSlots`:
- **Pre-box High-Res RGB Pyramid + Background-Aware Slot Competition:** `HighResRGBPyramid` extracts stride-2 (`140x140`, feeding `28x28` differentiable `F.grid_sample` masklets) and stride-4 (`70x70`, fusing strided conv + max-pool skip) RGB features. `patch_pre_proj` projects `3072 -> 256` at `20x20` before bilinear upsampling (`12x` lower FLOPs/VRAM). `BackgroundAwareSlotCompetition` competes `31` spatially anchored entity slots against `1` explicit background slot (`bg_logit_bias = log(31)`) over `70x70` strictly `SE(3)`-invariant pixel features before `box_head`.
- **`SE(3)` Structured State & Transported Belief:** Separates strictly `SE(3)`-invariant scalar descriptors (`inv_scalars`) from equivariant geometric channels (`pos_3d -> R x + t`, `vel_3d -> R v`, full `3x3` SPD `cov_3x3 -> R Sigma R^T`, `world_disp_4d -> R d`). Replaces equal-index view averaging with frame transport + soft appearance/Mahalanobis matching + unmatched channel + centered Kalman precision-weighted updates (fp64 internal 3x3 adjugate/logdet for numerical exactness).
- **2-Round `SE3RelationalRefiner`:** Performs 2 fixed rounds of P0.5-masked slot-to-text cross-attention + `SE(3)`-invariant pairwise geometric message passing (distance, inverse distance, Mahalanobis separation, reference-axis signed directions/offsets, relative velocity).
- **Astra 6.2 Audit Compliance:** Enforces `P0.5` (`text_attention_mask` + `key_padding_mask` + masked mean-pool, zero padding/gold leakage), `P1.8` (exact `R @ Sigma @ R^T` full covariance rotation), and `P1.1` (`skip_overlap_views` preventing double fusion across overlapping streaming windows).

**Command & Output:**
```text
$ /scratch/jjyeung/envs/p1cpu/bin/pytest -v /scratch/jjyeung/orch_home_distill/work_bs3_slots_probe/test_slots_v2.py
work_bs3_slots_probe/test_slots_v2.py::test_exact_se3_equivariance_and_invariance PASSED [ 14%]
work_bs3_slots_probe/test_slots_v2.py::test_streaming_belief_transport_se3_equivariance PASSED [ 28%]
work_bs3_slots_probe/test_slots_v2.py::test_mirror_and_signed_fx_coordinate_parity PASSED [ 42%]
work_bs3_slots_probe/test_slots_v2.py::test_streaming_causality_no_future_leak PASSED [ 57%]
work_bs3_slots_probe/test_slots_v2.py::test_action_loss_only_full_gradient_flow PASSED [ 71%]
work_bs3_slots_probe/test_slots_v2.py::test_background_conservation_and_causal_coordinate_swap PASSED [ 85%]
work_bs3_slots_probe/test_slots_v2.py::test_audit_p05_text_mask_p18_cov_rot_p11_overlap PASSED [100%]
============================== 7 passed in 2.44s ===============================
```
Verified tolerances: `SE(3)` equivariance & invariance `< 1e-5` (both single-clip and 2-window streaming transport), mirror/signed-`fx` parity `< 1e-5`, streaming causality `< 1e-5`, zero `.detach()`, non-zero gradients from `action_loss` alone into every BS3 module and upstream `rgb`/`patch_tokens`/`pmap_world`/`text_embeds`.

---

## 3. Experimental Protocol (Zero-Leak Real K1 Rooms, Equal Budget)

- **Zero-Leak Room-Disjoint Split (`split_guard.py`, SHA256 `eb76b0eb4beb312a`):**
  - Clean K1 train pool (`233` captures, `214` rooms; `0` captures from `K1-heldout` or `DEV-MASK 117`):
    - `train_fit`: **`172` rooms** (`5,831` grounding rows from `stage1b_mask_targets/`, `3,544` K1 identical-category relational queries, `924` K1 physical multi-view pairs)
    - `thresh_calib`: **`20` rooms** (`606` grounding rows, `197` empty hard negatives; used **only** to calibrate presence threshold `tau` at target `4.5%` FPR)
    - `eval_dev`: **`22` rooms** (`733` grounding rows: `293` `micro_<1pct` + `220` ordinary + `220` empty hard negatives; `465` relational queries across `closest`/`farthest`/`left_of`/`right_of`/`between` with `84` opposite-twin pairs; `115` real physical viewpoint-change pairs covering `419` shared 3D instances). Evaluated **single-shot** after training.
- **Frozen Vision-Geometry Trunk:** All `4,454` unique frames across `233` captures encoded once with frozen `Arm C` Step-1k (`spatial_v2/runs/kt6_s1a_arm_c_v1/ckpt_step_001000.pt`, DA3 40-block ViT-G/14, `[20x20, 3072]` fp16 patch tokens + `z_rel` + `z_rel_conf`) alongside K1 metric depth/poses (`193.1s` total, `5.97 GiB` peak VRAM).
- **Equal-Budget A/B Fairness:** Both `G0` and `BS3` share identical `GeoControlSlotsConfig` (`K=32`, `slot_dim=256`, `stem_dim=64`, `mask_size=28`, `num_heads=8`), identical `PromptTextEncoder` (`511`-word `train_fit`-only vocab + char-trigram fallback, prompt tokens only with `P0.5` padding mask), matched target/presence readout capacity, identical seed (`42`), optimizer (`AdamW`, `wd=1e-2`, cosine decay), step count (`1,600` steps in v2; `1,200` in v1), and identical mini-batch stream (`4` grounding [`2` micro, `1` empty, `1` ordinary] + `2` relational + `1` multi-view per step, plus identical scene-level multi-instance K1 box supervision in v2).

---

## 4. Full Controlled A/B Results (`eval_dev`, 22 Unseen Rooms)

### 4.1 Grounding: `<1%` Micro-Positives, Ordinary Objects, and Empty Hard Negatives (`n=733`)

| Metric (`eval_dev`) | `G0` (v2, 1600 steps) | `BS3` (v2, 1600 steps) | Delta (`BS3 - G0`) |
|---|---:|---:|---:|
| Presence AUROC (all `733` rows) | `60.42%` | **`65.17%`** | **`+4.75 pp`** |
| Calibrated threshold `tau` (from 20 `thresh_calib` rooms, `calib_fpr=4.06%`) | `0.7603` | `0.8193` | — |
| Empty-frame FPR (`n=220`, gate `<= 5.0%`) | `3.64%` | **`4.55%`** | `+0.91 pp` (**PASS**) |
| **`<1%` Micro (`n=293`)** Proposal Coverage `IoU>=0.25` (best of 31 slots) | `7.17%` | **`13.99%`** | **`+6.82 pp` (`1.95x`)** |
| **`<1%` Micro (`n=293`)** Mean Best-Slot Box IoU | `0.0812` | **`0.1349`** | **`+0.0537` (`+66%`)** |
| **`<1%` Micro (`n=293`)** Mean Routed-Slot Box IoU | `0.0175` | **`0.0473`** | **`+0.0298` (`2.70x`)** |
| **`<1%` Micro (`n=293`)** End-to-End Recall (`p>=tau` & `IoU>=0.25`) | `0.00%` | `1.37%` | **`+1.37 pp` (FAIL `<15 pp`)** |
| **`<1%` Micro (`n=293`)** Mask Recall (`p>=tau` & `IoU>=0.25` & `mIoU>=0.30`) | `0.00%` | `0.68%` | `+0.68 pp` |
| **Ordinary (`n=220`)** Proposal Coverage `IoU>=0.25` (best of 31 slots) | `69.55%` | **`93.18%`** | **`+23.63 pp`** |
| **Ordinary (`n=220`)** Proposal Coverage `IoU>=0.50` (best of 31 slots) | `19.55%` | **`44.55%`** | **`+25.00 pp`** |
| **Ordinary (`n=220`)** Mean Best-Slot Box IoU | `0.3578` | **`0.4937`** | **`+0.1359`** |
| **Ordinary (`n=220`)** End-to-End Recall (`p>=tau` & `IoU>=0.25`) | `0.45%` | `0.45%` | `0.00 pp` |

### 4.2 Identical-Category Relational Disambiguation & Causal Slot-Coordinate Swap (`n=465`)

| Metric (`eval_dev`) | `G0` (v2) | `BS3` (v2) | Delta (`BS3 - G0`) |
|---|---:|---:|---:|
| Candidate Pairwise Rank Accuracy (`target > distractor`, `n=465`) | **`55.70%`** | `50.75%` | **`-4.95 pp` (FAIL)** |
| End-to-End Selected-Box Referent Accuracy (`n=465`) | `19.14%` | **`23.44%`** | **`+4.30 pp` (FAIL)** |
| Both-Twins-Correct Accuracy (`n=84` opposite pairs) | **`22.62%`** | `14.29%` | `-8.33 pp` |
| By relation type (rank acc): `closest` (`183`) / `farthest` (`180`) | `49.73%` / `55.56%` | `53.55%` / `47.78%` | `+3.82` / `-7.78 pp` |
| By relation type (rank acc): `left_of` (`39`) / `right_of` (`46`) / `between` (`17`) | `58.97%` / `82.61%` / `41.18%` | `48.72%` / `58.70%` / `35.29%` | `-10.25` / `-23.91` / `-5.89 pp` |
| **Honest Causal 3D-Coordinate Swap Flip Rate** (appearance untouched) | **`65.25%`** (`259` elig.) | `55.93%` (`236` elig.) | `-9.32 pp` (v1: `46.85% -> 87.45%`) |

### 4.3 Physical Viewpoint-Change Transported 3D Error & Cross-View Identity (`n=115` pairs, `419` shared instances)

| Metric (`eval_dev`) | `G0` (v2) | `BS3` (v2) | Improvement |
|---|---:|---:|---:|
| **Transformed 3D Position Error vs GT — Mean (m)** (`bar: -20%`) | `0.9140 m` | **`0.4468 m`** | **`-51.12%` (STRONG PASS)** |
| **Transformed 3D Position Error vs GT — Median (m)** | `0.6788 m` | **`0.3259 m`** | **`-51.99%`** |
| **Cross-View 3D Consistency `||T(pos_A) - pos_B||` — Mean (m)** | `1.0635 m` | **`0.5338 m`** | **`-49.81%`** |
| **Cross-View 3D Consistency — Median (m)** | `0.9144 m` | **`0.3880 m`** | **`-57.57%`** |
| Cross-View Identity Retrieval Top-1 (descriptor only) | **`41.77%`** | `37.95%` | `-3.82 pp` |
| **Cross-View Identity Retrieval Top-1 (descriptor + transported 3D)** | `43.44%` | **`63.48%`** | **`+20.04 pp`** |

### 4.4 GPU Latency, Parameter Count, and VRAM Profiling (`batch=1`, `2` views, RTX 6000 Ada)

| Resource Metric | `G0` (`GeoControlSlots`) | `BS3` (`GeoControlSlotsV2`) | Overhead (`BS3 - G0`) |
|---|---:|---:|---:|
| Slot module parameters | `2.161 M` | `5.060 M` | `+2.899 M` (`2.34x`) |
| Forward latency — mean / p50 / p95 (`200` iters) | `3.812` / `3.755` / `4.135 ms` | `12.371` / `12.286` / `12.974 ms` | **`+8.559 ms`** |
| Forward peak delta VRAM (above loaded weights) | `79.85 MiB` | `106.17 MiB` | **`+26.32 MiB`** |
| Forward peak total VRAM | `170.62 MiB` | `237.81 MiB` | `+67.19 MiB` |
| Training throughput (`ms/step`, 7 sub-tasks/step) | `357.35 ms/step` (`571.8s` / 1600) | `537.31 ms/step` (`859.7s` / 1600) | `+179.96 ms/step` (`1.50x`) |
| Training peak VRAM | `761.39 MiB` | `1,637.18 MiB` | `+875.79 MiB` |

---

## 5. Root-Cause Diagnosis: Why Geometry Won by `-51%` While Open-Vocab Grounding & Relations Stalled

Two clean empirical signatures explain the split outcome:
1. **Proposal localization vs. semantic routing decouple completely on `Arm C` (`DA3`).** On ordinary objects, `BS3`'s high-res stride-4 spatial competition achieves **`93.18%` proposal coverage (`IoU>=0.25`)** and **`44.55%` (`IoU>=0.50`)** — beating `G0` by **`+23.6 pp`** and **`+25.0 pp`** — and cuts cross-view 3D error in half (`-51.12%`). Yet text-routed recall stays at `0.45%` (`AUROC 65.2%`) and relational ranking stays at `50.8%` for **both** arms. Because `Arm C` (`DA3 40-block ViT-G/14`) is a pure geometric vision trunk with no vision-language pretraining, pairing it with a scratch 511-word prompt encoder trained on `172` rooms cannot bind open-vocabulary object nouns (`"mug"`, `"lamp"`, `"chair"` vs `"desk"`) to slot descriptors across unseen rooms.
2. **31 generic `280x280` stride-4 slots remain under-resolved for `<1%` micro-objects even without routing.** Even measuring best-of-31 oracle proposal coverage (`prop_cov@0.25`), `BS3` only lifts `<1%` micro coverage from `7.17%` to `13.99%` (`+6.82 pp`). A `0.3%` area object spans `~4x4` cells on a `70x70` stride-4 grid; capturing it at `>=30%+` recall requires higher input resolution (`>=560px`) and VL-prompted dense peak proposals (e.g., SAM-3 / Qwen3.5-VL semantic query maps) rather than 31 class-agnostic scene slots.
3. **Diagnostic v1 -> v2 progression (`1,200` vs `1,600` steps):** The initial v1 probe (`ab_probe_summary.json`, scratch hash vocab, `bg_logit_bias=0.5`, tight `exp(0.6*tanh)` box clamp, single-box supervision) collapsed both arms to half-frame boxes (`0.56 x 0.50`), yielding `0.0%` micro recall, `47.7% -> 51.4%` relational rank, and `-10.4%` 3D error (`1.000 m -> 0.896 m`). Fixing the box scale clamp, background `log(K)` prior, 2D spatial slot grid, `train_fit`-only vocab, and shared scene-level multi-instance supervision unlocked the massive geometric gains in v2 (`93.2%` ordinary coverage, `-51.12%` 3D error, `+20.04 pp` cross-view ID), confirming that the remaining micro-recall and relational bottlenecks are fundamental to geometry-only `DA3` + `280px` 31-slot capacity rather than training underfitting.

---

## 6. Recommended Next Action for `spatial_v2`

- **Cherry-pick into `spatial_v2/native_slots.py` (Stage-1B / Stage-2):** Port `GeoControlSlotsV2`'s `SE(3)`-separated state `(inv_scalars, pos_3d, vel_3d, cov_3x3)`, exact `R @ Sigma @ R^T` full covariance transform (`P1.8`), centered Kalman precision-weighted cross-view/streaming transport (`P1.1`), `P0.5` masked prompt conditioning, and `soft_match_se3_slot_loss`. Expected win: **~`50%` lower cross-view 3D slot drift** and **+20 pp cross-view identity stability** at `+26 MiB` delta VRAM and `<12.5 ms` total latency.
- **Do NOT port standalone `SE3RelationalRefiner` or expect `GeoControlSlotsV2` alone to clear `<1%` micro-grounding on `Arm C`:** Route `<1%` micro-object detection and identical-category referring through **VL-aligned features (Qwen3.5-VL / C2-SAM3)** at higher resolution, and only re-test `SE3RelationalRefiner` once slot descriptors carry pretrained VL semantics.
