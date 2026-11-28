# Task: Build & Run `Astra BS3` Fast-Falsification Probe — High-Res Relational `GeoControlSlots` + `SE(3)` Structured Slots & Intervention Supervision (`2-28` GPU `7`)

**Host / GPU:** `trinity-2-28` GPU `7` ONLY (wrap ALL GPU Python commands in `/data3/shared/scripts/vnice/vnice.sh`, set `CUDA_VISIBLE_DEVICES=7`). **NEVER touch GPUs 0..3 (`mgaur`), GPU `4` (`Stage-1B-Geom`), GPU `5` (`build_nav_e2e_vla`), or GPU `6` (`build_c2_mask_targets`).**
**Workspace (Zero Conflict!):** `/scratch/jjyeung/orch_home_distill/work_bs3_slots_probe/` ONLY — **DO NOT edit `/scratch/jjyeung/orch_home_distill/spatial_v2/`** while Codex `gpt-6-astra` audits `G0` and GPU 4 runs `Stage-1B-Geom`! Import `spatial_v2` read-only.
**Hard Constraints:** Zero deletion (`rm_guard`), zero Git commands, zero broad NFS scans, zero `/data2`/`/home` writes.

## Scientific Goal (`Astra BS3` Top-2 Upgrades: `bs3_post_breakthrough_astra.md`)
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/bs3_post_breakthrough_astra.md` first!
`Astra BS3` diagnosed two concrete defects in the current `spatial_v2/native_slots.py` and proposed our highest-leverage upgrades for beating BOTH `B0` AND `B1` (`90%` `d5`) on `+Cam`, `d1/d2`, identical distractors (`0/62` LIBERO bowls!), `<1%` micro-objects (`14%` SAM-3 LoRA ceiling), and hard Spatial QA:

1. **Defect 1 (`native_slots.py:334`):** `HighResRGBStem` currently enters **AFTER** `box_head` proposes boxes from coarse patches — so `<1%` tiny targets invisible in coarse patches can NEVER guide their own initial crop, and two identical distractors ("the black bowl *between* the plate and ramekin") collapse without relational competition!
   - **BS3 Fix (`GeoControlSlotsV2`):**
     - Feed a **stride-2/4 high-res RGB pyramid** directly into **full-frame proposal attention BEFORE `box_head`** (keeping `K=32` slots: 1 camera/scale + 31 entity/region slots, 100% differentiable `grid_sample` `28×28` masklets).
     - Add **soft background-aware pixel-to-slot competition** (explicit background channel in the slot-assignment softmax so empty frames push all 31 entity slots to background!) + **2 fixed rounds of instruction-conditioned relational refinement** over slots (distance, directional vector in declared frame, "between / left of / closest to") so identical-category distractors stay separated in distinct slots until language resolves them!
2. **Defect 2 (`native_slots.py:429, 522`):** Cross-view fusion currently averages equal slot indices instead of transforming geometric states & matching correspondences!
   - **BS3 Fix (`SE(3)` Structured Slots + Transported Belief + Intervention Loss):**
     - Separate invariant scalar channels (appearance, identity, presence, extents, pairwise distances) from equivariant geometric vector/tensor channels (`pos_3d ∈ R^3` transforming as $Rx+t$, `vel_3d ∈ R^3` as $Rv$, full `cov_3x3 ∈ R^{3×3}` SPD covariance transforming as $R\Sigma R^\top$).
     - Cross-view & streaming fusion: transform slot states into the active reference frame, then **soft-match** observations to persistent slots via appearance + Mahalanobis geometric likelihood + an explicit **unmatched / occluded / observed-empty** option!
     - **Intervention Supervision Loss:** On matched pairs (physical viewpoint subset/reference change -> slots preserve 3D object identity & transformed coordinates; controlled distractor/target swap or spatial-relation flip -> selected target slot & relational readout flip cleanly!).

## Exact Deliverables (Fast 1–2 Hour Falsification Probe on `2-28` GPU `7`)
1. **Implement `work_bs3_slots_probe/geo_slots_v2.py` + `work_bs3_slots_probe/test_slots_v2.py`:**
   - Clean, drop-in upgrade over `spatial_v2/native_slots.py` (exact same `K=32` interface so once validated we can promote it directly into `spatial_v2/native_slots.py`!).
   - Verify with `pytest`:
     - Exact `SE(3)` equivariance under random rotation $R$ & translation $t$ (`pos → Rx+t`, `vel → Rv`, `cov → RΣRᵀ`, invariant scalars error `<1e-5`).
     - Mirror / signed-`fx` coordinate parity and streaming causality (future frames do not perturb earlier slot outputs).
     - `action_loss`-only gradient flow through pre-box high-res RGB pyramid, pixel-to-slot competition, relational refinement, `grid_sample` masklets, and cross-view soft matching.
2. **Equal-Budget Controlled A/B Falsification Probe (`GeoControlSlots` `G0` baseline vs `GeoControlSlotsV2` BS3 upgrade) on `2-28` GPU `7` (`vnice.sh`):**
   - Use **real K1 train rooms (`n=214`, `0` leaks)** — check if `/scratch/jjyeung/orch_home_distill/stage1b_mask_targets/` (being built on GPU 6) is ready; if still building, start immediately using K1's real projected 3D instance masks (`<1%` micro-positives, ordinary clutter, multi-instance identical-class distractors like multiple chairs/lamps/bowls in the same room, and verified empty frames) + real multi-view K1 camera pairs for cross-view viewpoint-change interventions! (And if `stage1b_mask_targets/` finishes before you run the full A/B, include it too!)
   - Use a **strictly room-disjoint K1 train-dev validation slice** (NEVER touch `K1-heldout` or `DEV-MASK 117` for tuning — hold out ~20 K1 train rooms as internal dev, then evaluate BOTH arms once on the fixed held-out dev split covering: (i) `<1%` micro-positive recall, (ii) empty-frame FPR at train-dev-fixed threshold, (iii) identical-category relational disambiguation accuracy ("the chair closest to the desk" / "left of the lamp"), and (iv) physical viewpoint-change transformed 3D position error & cross-view identity match!).
   - Run **equal-budget training** (same `Arm C` Step-1k frozen/last-block features, same optimizer, same wall-clock / `500–800` steps) comparing **`G0` `GeoControlSlots` baseline** vs **`BS3` `GeoControlSlotsV2`**!
   - Also run the **causal slot-intervention check** (`Astra BS3` kill criterion): shuffling/swapping slot geometric coordinates between two identical-category instances MUST flip the relational target readout!
3. **Report & Kill/Promote Verdict:**
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_bs3_slots_probe.md` with exact A/B tables, pytest receipts, latency/VRAM overhead (`ms`, `MiB`), and strict **PROMOTE / KILL** verdict against `Astra BS3`'s kill bars (`+15 pp` micro-recall, `+15 pp` relational accuracy, `≤5%` empty FPR, `-20%` transformed 3D position error).
