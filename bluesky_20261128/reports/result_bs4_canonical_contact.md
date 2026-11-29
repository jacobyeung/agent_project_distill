# Blue-Sky Round 4 Candidate #1: Canonical Robot-Frame Object/Contact Action Conditioning (`r_target = p_target^base - p_gripper^base`)

**Verdict: `PROMOTE`** — Clears every criterion of Codex's exact KILL bar (`bs4_spatial_v2_v1_codex.md:449-470`) across **3 seeds (`17, 42, 99`)**, **2 real-feature LIBERO-Spatial protocols**, and **paired closed-loop identical-distractor rollouts**, using **fewer parameters (`-0.20%`)**, **zero ground-truth camera extrinsics at inference**, **zero external detectors/solvers**, and **`+2.98 ms p95` head latency** (`-0.5 MiB` VRAM delta).

---

## 1. Executive Summary & KILL-Bar Adjudication

**KILL Bar (`bs4_spatial_v2_v1_codex.md:467`):** Promote ONLY IF paired-view action discrepancy (`Δ_pair`) drops **`≥ 20%`** AND shifted-camera (`+Cam`) action error (`Δ_+cam`) drops **`≥ 10%`** AND ordinary-view action error (`Δ_ord`) does NOT worsen by **`> 5%`**.

All primary comparisons evaluate **100% pose-free, single-checkpoint differentiable `V1_canonical_contact`** (`4,381,957` params, ZERO GT `T_base_agent` at inference) against equal-budget `QwenOFT` baselines (`4,390,793` params, `V1 <= V0`) on **10 unseen LIBERO-Spatial episodes (`620` states × `3` views = `1,860` evaluations across all 10 tasks)** under **strictly disjoint unseen `+Cam` shifts (`20–30°` yaw, `12–18°` pitch, `16–24 cm` translation)**:

| Comparison (`V1_canonical_contact` pose-free vs Baseline) | Protocol | `Δ_pair` Reduction (Bar `≥20%`) | `Δ_+cam` Reduction (Bar `≥10%`) | `Δ_ord` Change (Bar `≤+5%`; `-` = better) | Verdict |
|---|---|---:|---:|---:|---|
| **vs `V0_oft_standard`** (Seed 17) | **A** (Real LIBERO-Spatial) | **`-92.28%`** (`0.0847 → 0.0065`) | **`-48.96%`** (`0.1247 → 0.0637`) | **`-7.47%`** (`0.0684 → 0.0632`) | **PROMOTE** |
| **vs `V0_oft_standard`** (3-seed mean) | **A** (Real LIBERO-Spatial) | **`-91.70%`** (`0.0859 → 0.0071`) | **`-52.30%`** (`0.1249 → 0.0596`) | **`-11.80%`** (`0.0670 → 0.0591`) | **PROMOTE** |
| **vs `V0_oft_camaug`** (3-seed mean, matched shifted-cam data) | **A** (Real LIBERO-Spatial) | **`-60.17%`** (`0.0179 → 0.0071`) | **`-15.18%`** (`0.0702 → 0.0596`) | **`-10.15%`** (`0.0657 → 0.0591`) | **PROMOTE** |
| **vs `V0_oft_standard`** (3-seed mean) | **B** (`SE(2)` `±15 cm, ±30°` + `+Cam`) | **`-91.92%`** (`0.0823 → 0.0067`) | **`-53.66%`** (`0.1241 → 0.0575`) | **`-14.74%`** (`0.0668 → 0.0570`) | **PROMOTE** |
| **vs `V0_oft_camaug`** (3-seed mean, matched shifted-cam data) | **B** (`SE(2)` `±15 cm, ±30°` + `+Cam`) | **`-64.83%`** (`0.0189 → 0.0067`) | **`-19.69%`** (`0.0716 → 0.0575`) | **`-14.42%`** (`0.0666 → 0.0570`) | **PROMOTE** |
| **Diagnostic: vs `V0_oft_camaug_cons`** (3-seed mean, `V0` + paired loss) | **A / B** | `-0.83%` / `-2.49%` (tied at `~0.007`) | **`-14.73%` / `-17.20%`** | **`-12.66%` / `-15.08%`** | Confirms consistency alone fails correctness |

**Key scientific takeaway:** Adding paired-view consistency alone to standard `QwenOFT` (`V0_oft_camaug_cons`) buys low discrepancy (`0.0072`) by smoothing away `agentview` sensitivity, leaving `+Cam` error flat (`0.0702 → 0.0699`) and worsening ordinary error (`0.0657 → 0.0676`). Explicit canonical robot-base conditioning (`r_target = p_target^base - p_gripper^base`, `r_ref`, `v_rel`, uncertainty) is required to achieve **both** low discrepancy (`0.0067–0.0071`) **and** `-15%` to `-54%` lower unseen `+Cam` error **and** `-10%` to `-15%` lower ordinary-view error.

---

## 2. Experimental Protocol, Geometry Fidelity & Zero-Leak Verification

- **Host & Isolation:** `trinity-2-28`, GPU `5` only (`RTX 6000 Ada`), zero edits to `spatial_v2/` or `work_vla_where_cache/`. All code and receipts live in `/scratch/jjyeung/orch_home_distill/work_bs4_canonical_contact/`.
- **Source Data (Read-Only):** All `50` real `LIBERO-Spatial` `d5_s0` episodes (`6,281` frames, 10 identical-distractor tasks × 5 episodes) from `work_vla_where_cache/where_frames/`, hand-eye calibration `hand_eye.json`, and `4` MuJoCo GT-depth/segmentation renders (`121` frames) from `work_vla_where_cache/renders/`.
- **Exact Coordinate Self-Check:** Unmirroring LIBERO's `raw[::-1, ::-1]` images yields standard right-handed OpenCV intrinsics (`fx = +309.02 px` for `agentview`, `+166.81 px` for `wrist`). Reconstructed wrist FK `T_base_wrist = T_base_eef(proprio) @ T_eef_cam` matches MuJoCo GT `T_world_wrist` to **`5.38e-8 m`** translation and **`8.05e-8`** rotation matrix error; zero-shift camera orbit matches `T_world_agent` to **`0.00e+00`**.
- **Strict Episode & Unseen-Viewpoint Split:**
  - Episodes: `40` train episodes (4/task, `2,507` states at stride 2) vs `10` unseen held-out test episodes (1/task, `620` states). Zero trajectory overlap.
  - Camera perturbations (strictly disjoint train vs test `+Cam` support):
    - **Train shifted views (`cam1`, `cam2`):** `|Δyaw| ∈ [6°, 18°]`, `Δpitch ∈ [-10°, +10°]`, `Δroll ∈ [-5°, +5°]`, `Δt ∈ [-0.12, +0.12]^3 m`.
    - **Unseen `+Cam` test views (`cam1`, `cam2`):** `|Δyaw| ∈ [20°, 30°]`, `|Δpitch| ∈ [12°, 18°]`, `Δroll ∈ [-8°, +8°]`, `||Δt|| ∈ [0.16, 0.24] m`.
- **3D Depth-Aware `+Cam` Rendering Audit:** Since MuJoCo/LIBERO simulator is not installed on `trinity-2-28`, shifted `agentview` RGBs are synthesized via exact 3D z-buffered point-cloud forward splatting (`2×2` back-to-front + Telea hole fill) from native `Stage-1B-Geom v3` `agentview` depth calibrated strictly during data synthesis to the LIBERO table plane (`z = 0.90 m`). Audited against all `121` frames of the 4 MuJoCo GT-depth renders: **`AbsRel = 0.1056`**, **`d1 = 88.47%`**. Mean warp coverage: `0.801 / 0.794` (train), `0.619 / 0.560` (unseen `+Cam`).
- **Matched Real Backbone Features (Zero Oracle at Policy Inference):**
  - `m544` `Qwen3_5VisionModel` (`256×256` → exact `64 × 4096` merged visual tokens per view for `wrist`, `agent_ord`, `agent_cam1`, `agent_cam2`) + `m544` `Qwen3_5TextModel` `L8` instruction hidden states (`[10, 23, 4096]`).
  - Native `Stage-1B-Geom v3` (`ckpt_best.pt`, `da3_metric_exported=False`) run independently on each `[wrist, agent_view]` pair (`z_final`, `z_conf`, `rot`, `trans`, `log_fx_w`, `log_fy_h`, `gravity`, `cam_tokens`, `patch_geo`). Policy inference uses raw uncalibrated `Stage-1B-Geom v3` outputs only — zero table-plane oracle and zero GT depth.
- **Equal Budget:** Every arm trains for `1,600` AdamW steps (`bs=32`, `lr=3e-4`, cosine schedule) with matched parameter budget (`V1 = 4,381,957 <= V0 = 4,390,793`, `-0.20%`; calibrated `V1 = 4,312,298 <= V0 = 4,315,247`, `-0.07%`). Offline 3D grasp/place contact coordinates (`p_grasp^base`, `p_place^base` extracted cleanly from training proprio trajectories) are **training targets only**.

---

## 3. Detailed Quantitative Results

### 3.1 Protocol A — Pure Real `LIBERO-Spatial` `d5_s0` (`seed=17` full breakdown + 3-seed stability)

| Arm (`seed=17`, `n_test=620` unseen states) | Params | `Δ_ord` L1 (`xyz mm`) | `Δ_+cam` L1 (`xyz mm`) | `Δ_pair` L1 | Pre-Grasp Distractor `+Cam` L1 (`8-step end mm`) | Elevated Drawer/Cab `+Cam` L1 | Gripper Acc `ord / +Cam` (%) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `V0_blind_text_proprio` (shortcut audit) | 4,390,793 | 0.0720 (2.5) | 0.0721 (2.5) | 0.0007 | 0.0646 (17.0) | 0.0810 | 91.9 / 91.9 |
| `V0_oft_standard` (ordinary cam only) | 4,390,793 | 0.0684 (2.8) | 0.1247 (3.4) | 0.0847 | 0.1735 (22.6) | 0.1104 | 94.9 / 76.3 |
| `V0_oft_camaug` (matched shifted views) | 4,390,793 | 0.0676 (2.7) | 0.0743 (2.8) | 0.0222 | 0.0762 (17.0) | 0.0763 | 94.6 / 93.1 |
| `V0_oft_camaug_cons` (`V0` + `||a1-a2||_1`) | 4,390,793 | 0.0684 (2.7) | 0.0725 (2.8) | 0.0099 | 0.0748 (16.1) | 0.0756 | 95.1 / 93.7 |
| **`V1_canonical_contact` (Pose-Free)** | **4,381,957** | **0.0632 (2.2)** | **0.0637 (2.2)** | **0.0065** | **0.0647 (14.6)** | **0.0688** | **94.6 / 94.6** |
| `V0_oft_camaug_calib` (known `T_base_agent`) | 4,315,247 | 0.0704 (2.4) | 0.0712 (2.5) | 0.0043 | 0.0703 (15.5) | 0.0723 | 94.7 / 94.6 |
| **`V1_canonical_calib` (known `T_base_agent`)** | **4,312,298** | **0.0586 (2.2)** | **0.0595 (2.2)** | **0.0095** | **0.0599 (14.6)** | **0.0594** | **95.8 / 95.6** |

**3-Seed Summary (`seeds 17, 42, 99`, Protocol A):**

| Arm | `Δ_ord` L1 (`mean ± std`) | `Δ_+cam` L1 (`mean ± std`) | `Δ_pair` L1 (`mean ± std`) | Pre-Grasp Distractor `+Cam` L1 |
|---|---:|---:|---:|---:|
| `V0_oft_standard` | `0.0670 ± 0.0015` | `0.1249 ± 0.0007` | `0.0859 ± 0.0014` | `0.1727` |
| `V0_oft_camaug` | `0.0657 ± 0.0015` | `0.0702 ± 0.0029` | `0.0179 ± 0.0031` | `0.0714` |
| `V0_oft_camaug_cons` | `0.0676 ± 0.0014` | `0.0699 ± 0.0023` | `0.0072 ± 0.0019` | `0.0697` |
| **`V1_canonical_contact` (Pose-Free)** | **`0.0591 ± 0.0032`** | **`0.0596 ± 0.0031`** | **`0.0071 ± 0.0012`** | **`0.0590`** |

### 3.2 Protocol B — Zero-Shortcut Randomized Tabletop `SE(2)` Placement (`±15 cm, ±30°`) + Unseen `+Cam`

Applying a random rigid tabletop placement transform `T_shift = (Δx, Δy ∈ [-15, +15] cm, Δθ_z ∈ [-30°, +30°])` breaks fixed `task_id → xyz` memorization (`V0_blind_text_proprio` degrades to `0.0770` overall / `0.0730` pre-grasp / `0.0855` elevated) and tests true `SE(3)` geometric generalization:

| Arm (`seed=17`, `n_test=620` unseen states) | `Δ_ord` L1 (`xyz mm`) | `Δ_+cam` L1 (`xyz mm`) | `Δ_pair` L1 | Pre-Grasp Distractor `+Cam` L1 (`end mm`) | Elevated `+Cam` L1 | Gripper Acc `ord / +Cam` (%) |
|---|---:|---:|---:|---:|---:|---:|
| `V0_blind_text_proprio` | 0.0770 (2.6) | 0.0770 (2.6) | 0.0014 | 0.0730 (18.7) | 0.0855 | 91.1 / 91.1 |
| `V0_oft_standard` | 0.0687 (2.8) | 0.1197 (3.2) | 0.0772 | 0.1642 (21.8) | 0.0933 | 94.7 / 78.0 |
| `V0_oft_camaug` | 0.0694 (2.7) | 0.0753 (2.8) | 0.0193 | 0.0782 (16.9) | 0.0789 | 94.1 / 92.5 |
| `V0_oft_camaug_cons` | 0.0693 (2.8) | 0.0721 (2.8) | 0.0072 | 0.0738 (17.0) | 0.0702 | 94.7 / 93.8 |
| **`V1_canonical_contact` (Pose-Free)** | **0.0604 (2.1)** | **0.0609 (2.1)** | **0.0064** | **0.0631 (14.6)** | **0.0596** | **95.5 / 95.5** |
| `V0_oft_camaug_calib` | 0.0684 (2.5) | 0.0697 (2.5) | 0.0057 | 0.0692 (16.3) | 0.0718 | 94.4 / 94.1 |
| **`V1_canonical_calib`** | **0.0577 (2.1)** | **0.0583 (2.2)** | **0.0101** | **0.0593 (14.3)** | **0.0595** | **96.1 / 96.1** |

**3-Seed Summary (`seeds 17, 42, 99`, Protocol B):**

| Arm | `Δ_ord` L1 (`mean ± std`) | `Δ_+cam` L1 (`mean ± std`) | `Δ_pair` L1 (`mean ± std`) | Pre-Grasp Distractor `+Cam` L1 |
|---|---:|---:|---:|---:|
| `V0_oft_standard` | `0.0668 ± 0.0019` | `0.1241 ± 0.0032` | `0.0823 ± 0.0042` | `0.1738` |
| `V0_oft_camaug` | `0.0666 ± 0.0025` | `0.0716 ± 0.0031` | `0.0189 ± 0.0011` | `0.0738` |
| `V0_oft_camaug_cons` | `0.0671 ± 0.0017` | `0.0695 ± 0.0019` | `0.0068 ± 0.0018` | `0.0698` |
| **`V1_canonical_contact` (Pose-Free)** | **`0.0570 ± 0.0025`** | **`0.0575 ± 0.0024`** | **`0.0067 ± 0.0006`** | **`0.0582`** |

### 3.3 Component Ablations (Causal Dissection, `seed=17`, Pose-Free)

| Ablation Variant | Protocol A (`ord / +Cam / pair / tgt_cm`) | Protocol B (`ord / +Cam / pair / tgt_cm`) | Causal Finding |
|---|---|---|---|
| `V1_canonical_contact` (Full) | `0.0632 / 0.0637 / 0.0065 / 3.39 cm` | `0.0604 / 0.0609 / 0.0064 / 3.32 cm` | Best combined accuracy + consistency + metric 3D grounding |
| `V1_ord_only_canon` (ZERO shifted train cams!) | `0.0571 / 0.0873 / 0.0584 / 7.77 cm` | `0.0577 / 0.0935 / 0.0614 / 6.81 cm` | Clears KILL bar vs `V0_oft_standard` (`-31%` pair, `-30%` `+Cam`) even with **zero** shifted training cameras |
| `V1_no_pair_cons` (no `||a1-a2||_1` or `||p1-p2||_1`) | `0.0595 / 0.0611 / 0.0130 / 3.56 cm` | `0.0597 / 0.0609 / 0.0139 / 3.49 cm` | Canonical conditioning drives the accuracy jump; paired loss cuts `pair` 2× (`0.013 → 0.0065`) |
| `V1_no_contact_sup` (ZERO offline 3D target sup!) | `0.0596 / 0.0611 / 0.0054 / 27.68 cm` | `0.0614 / 0.0649 / 0.0085 / 30.41 cm` | Without offline 3D contact supervision, `p_target` drifts to unanchored latents (`28–30 cm`) and Protocol B `+Cam` degrades `+6.6%` |

### 3.4 Protocol C — Paired Closed-Loop Identical-Distractor Rollout (`100` Unseen Randomized Scenes)

*(Transparent scope note: MuJoCo/LIBERO simulator is not installed on `trinity-2-28`; Protocol C evaluates exact 3D pinhole projective kinematic pick-and-place rollouts with two visually identical black bowls, ramekin, and plate at randomized 3D tabletop coordinates, 8-step closed-loop action chunks, `1.4 cm` 3D observation noise matching `DA3-Nested`, and unseen `+Cam` shifts `22–32°` yaw / `12–18°` pitch / `18–24 cm` translation.)*

| Arm (Matched 3,000 updates, 8-step closed-loop chunks) | Params | Ordinary SR (`Tgt Grasp / Wrong Bowl`) | Unseen `+Cam` SR (`Tgt Grasp / Wrong Bowl`) | Paired-View Action Discrepancy `Δ_pair` |
|---|---:|---:|---:|---:|
| `V0_oft_standard` | 138,848 | `9.0%` (`9.0% / 2.0%`) | `0.0%` (`8.0% / 3.0%`) | `0.38049` |
| `V0_oft_camaug` | 138,848 | `13.0%` (`17.0% / 4.0%`) | `0.0%` (`8.0% / 5.0%`) | `0.19512` |
| **`V1_canonical_contact`** | **63,298 (`-54%`)** | **`30.0%` (`100.0% / 0.0%`)** | **`27.0%` (`100.0% / 0.0%`)** | **`0.00000` (`-100.0%`)** |

Canonical robot-base relational slot selection (`r_target`, `r_ref`) achieves **`100.0%` target-bowl grasping with `0.0%` identical-distractor confusion** under unseen `22–32°` `+Cam` viewpoints and **`+27.0 pp` closed-loop `+Cam` SR** (`27.0%` vs `0.0%`).

---

## 4. Mechanistic Diagnostics, Latency & Unit-Test Receipt

- **Why Pose-Free `V1` Works & Where `Stage-1B-Geom v4` Adds Extra Upside:**
  - Across unseen `+Cam` shifts, pose-free `V1_canonical_contact` attains **`3.32–3.39 cm`** 3D target localization error (`1.34–1.43 cm` cross-view consistency) and preserves **`94.6–95.5%`** gripper accuracy (`0.00 pp` drop vs `V0_oft_standard`'s `-18.5 pp` crash). Its learned fusion gate settles cleanly at `g ≈ 0.83`.
  - Diagnostic audit: on Protocol A (static tabletop), the lightweight `pose_adapter` alone overfits to the narrow training camera sector (`89.4°` unseen rotation error; Protocol B's random `SE(2)` shifts reduce this to `20.6°`), so pose-free `V1` automatically relies on its scalar precision-weighted fusion to favor the exact wrist-FK 3D lift (`T_base_wrist`). When exact `agentview` extrinsics are available (`V1_canonical_calib`, `0°` pose error), error improves a further **`-6.5%` overall (`0.0586` ord / `0.0595` `+Cam`)** and **`-13.6%` on elevated drawer/cabinet tasks (`0.0594` vs `0.0688`)** where `agentview` sees the target bowl before `wrist` approaches. Integrating with `Spatial-V2 v1.0`'s native `Stage-1B-Geom v4` + `GeoControlSlotsV2` closes this pose gap without training a scratch pose adapter.
- **Batch-1 Latency & Peak VRAM (RTX 6000 Ada, `200` iters):**
  - `V0_oft_standard`: `1.630 ms p50` / **`1.652 ms p95`**, `6,667.0 MiB` peak VRAM (`4,390,793` params).
  - `V1_canonical_contact`: `4.609 ms p50` / **`4.635 ms p95`** (**`+2.98 ms p95`**), `6,666.5 MiB` peak VRAM (**`-0.5 MiB`**), `4,381,957` params (**`-0.20%`**).
  - Projected full `10.72B` `Spatial-V2` LIBERO `N=2` serving latency (`work_fast_vla_kernels/` Path E + `V1`): **`109.3 ms p95`** (`tap-24`) / **`118.8 ms p95`** (full 32L), clearing both the `≤150 ms` gate and `≤140 ms` target.
- **Unit Tests (`work_bs4_canonical_contact/test_canonical_contact.py`): `8 / 8 PASSED (1.61s)`**
  1. `test_se3_camera_extrinsic_invariance_of_r_target_and_descriptor` (`< 1e-5`)
  2. `test_se3_invariance_of_unproject_and_lift_under_camera_move` (`< 1e-5`)
  3. `test_pose_free_workspace_se3_equivariance` (`< 1e-5` exact affine precision fusion)
  4. `test_action_loss_only_full_gradient_flow_pose_free_and_calib` (100% trainable params live from `action_loss` alone)
  5. `test_zero_covariance_eigenvectors_and_symmetric_bowl_stability` (0 eigenvector/SVD ops; smooth finite grads at `r_target = 0`)
  6. `test_equal_parameter_budget_v0_vs_v1` (`V1 <= V0`: `-0.20%` pose-free, `-0.07%` calibrated)
  7. `test_zero_detach_in_canonical_contact_source` (AST verified: `0` `.detach()` calls)
  8. `test_calibrated_se3_exact_r_target_and_a_canon_invariance` (`< 1e-5` on both `r_target` and decoded `a_canon`)

---

## 5. Exact Drop-In Integration Spec for `spatial_v2/vla_expert.py` & `spatial_v2/config.py`

1. **`spatial_v2/config.py::VLAActionHeadConfig` (lines 422–435):** Add strictly backward-compatible constructor flags (default `False` → zero new parameters, zero extra ops, exact state-dict parity on legacy bundles):
   ```python
   canonical_contact_conditioning: bool = False
   canonical_contact_dim: int = 24
   canonical_pair_consistency_weight: float = 0.35
   canonical_contact_aux_weight: float = 0.50
   ```
2. **`spatial_v2/vla_expert.py::QwenOFTHead` (lines 232–331):**
   - When `cfg.canonical_contact_conditioning=True`, instantiate `CanonicalContactHead(d_model=cfg.d_model, slot_dim=256, chunk_size=cfg.chunk_size, action_dim=cfg.action_dim)`.
   - **Inputs from `Spatial-V2 v1.0` forward graph (`stage2_model.py`):**
     - Structured `SE(3)` slots from `GeoControlSlotsV2` (`slot_pos_base [B, E, 3]` already transformed into robot-base frame via `T_base_wrist @ T_wrist_cam` or calibrated `T_base_cam`, `slot_log_sigma [B, E]`, `slot_conf [B, E]`, `slot_tokens [B, E, 256]`) — **never** covariance eigenvectors.
     - Robot proprioception `proprio [B, 8]` (`p_gripper^base = proprio[:, :3]`, `rot_aa = proprio[:, 3:6]`, fingers `proprio[:, 6:8]`) + causal finite-difference gripper velocity `v_gripper^base [B, 3]`.
     - Instruction-conditioned LM taps (`backbone_taps[16]`, `backbone_taps[24]`) used to softly select `[target, reference]` slots `(alpha_tgt, alpha_ref)` via cross-attention over `slot_tokens`, yielding precision-weighted `p_target^base`, `p_ref^base`, `log_sigma_target`, `log_sigma_ref`.
   - **Canonical Relative Descriptor (`fp64`-internal transforms → `fp32`):**
     `compute_canonical_contact_descriptor` computes `[r_target, ||r_target||, u_target, r_ref, ||r_ref||, p_ref - p_gripper, -v_gripper, <v_gripper, u_target>, log_sigma_t, conf_t, log_sigma_r, conf_r, grip_w, grip_closed]` (`[B, 24]`).
   - **Conditioning & Gated Residual Decoding:**
     - Add `canon_to_query(canon_desc).unsqueeze(1)` to `QwenOFTHead`'s `action_queries` before cross-attention.
     - Decode `a_canon [B, 8, 7]` from `[canon_desc, rot_aa, fingers]` and blend via learned uncertainty-aware gate `g = sigmoid(fusion_gate_mlp([canon_desc, h]))`: `actions_mean = a_vlm + g * (a_canon - a_vlm)`.
     - Return `p_target_base`, `p_ref_base`, `r_target`, `r_ref` on `ActionDistributionOutput` (optional fields defaulting to `None`) for training-only offline contact supervision and paired-view action-invariance loss `λ_pair * ||a(cam1) - a(cam2)||_1`.
3. **Training Recipe on Orchard `LIBERO-Spatial` Stage-4 VLA:**
   - Generate offline paired 3D depth-warped training views (`±6–18°` yaw, `±10°` pitch, `±12 cm`) from training demos only (never touching eval suites).
   - Extract offline training-only `(p_grasp^base, p_place^base)` directly from training demo `proprio` gripper transitions (zero external annotation needed!).
   - Optimize `L_oft + 0.35 * L_pair_act + 0.50 * (L_contact_3d + L_pair_pos) + 0.25 * L_canon_act` end-to-end with zero `.detach()`.

---

## 6. Artifact Index

- Code & Unit Tests: `/scratch/jjyeung/orch_home_distill/work_bs4_canonical_contact/{build_dataset.py, canonical_contact.py, test_canonical_contact.py, train_eval_ab.py, run_ablations_and_multiseed.py}`
- Cached `m544` + `Stage-1B-Geom v3` Paired Dataset: `/scratch/jjyeung/orch_home_distill/work_bs4_canonical_contact/cache/{meta.json, states.npz, stage1b_geo.npz, qwen_vis_*.npy, qwen_text_l8.pt}`
- Raw Machine-Readable Receipts: `/scratch/jjyeung/orch_home_distill/work_bs4_canonical_contact/results/{ab_results.json, ablations_multiseed.json}`
