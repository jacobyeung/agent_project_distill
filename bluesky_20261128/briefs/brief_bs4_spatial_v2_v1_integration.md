# Blue-Sky Round 4 + `Spatial-V2 v1.0` Modular Codebase & Experimental Breakthrough Plan (`Codex gpt-6-astra`)

We just landed **FOUR verified, high-impact breakthroughs** across our single-checkpoint end-to-end `Spatial-V2` program (PLUS one sharp fast-falsification catch on our `R2R-CE` navigation pilot!). Before integrating into `spatial_v2/` (`Spatial-V2 v1.0`) and launching Orchard `4× H100` Stage-2/3/4, we are running an event-driven **Blue-Sky Round 4 + Hard Technical Architecture & Codebase Plan**.

## Hard Constraints (Non-Negotiable)
- **ONE single end-to-end differentiable checkpoint** for BOTH general 3D/4D Spatial QA (`VSI-5130`, `ReVSI-999`, `VSTI-450`, `ReSTI`, `DSI`, `Ego-Exo4D`, `HD-EPIC`) AND downstream VLA fine-tuning (`LIBERO-Spatial` / zero-demo `LIBERO-Plus +Cam` `376` eps AND `R2R-CE` `val_unseen_600_s0`). Zero external detectors/geometry/tool subprocesses at VLA fine-tuning or inference!
- **Real-time VLA budget:** `<= 150 ms p95` batch-1 end-to-end (`~7–9 Hz`), `72/72` strict `fp32` `GatedDeltaNet` parameters preserved across train/FSDP2/export/reload, zero held-out leakage.
- **Modular "Fail Quick, Improve Quicker" codebase:** Clean plugin/config flags inside `spatial_v2/` so every new architectural lever can be ablated cleanly without breaking `48/48` pytest or `4× H100` FSDP2!

## Required Reading (Read Directly Before Designing!)
1. `/scratch/jjyeung/orch_home_distill/SPATIAL_V2_FINDINGS_AND_WINNERS.md`
2. `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_qwen_micro_grounder.md` (Native `QwenMicroGrounder`: `89.4%` unseen-room AUROC, `4.55%` empty FPR, `15.7×` micro E2E@0.25, `6.4 ms` head, `11/11` pytest — **PROMOTE!**)
3. `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_bs3_slots_probe.md` (`BS3` `SE(3)` structured `GeoControlSlots` + `RΣRᵀ` + transported belief fusion: `-51.1%` physical viewpoint-change 3D error, `+20.0 pp` cross-view ID — **PROMOTE!**)
4. `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_bs3_fast_causal.md` (Fast-causal `Arm C` KV cache `43.9 ms` + unpooled past-window bidir `Arm C` — **PROMOTE!**; `2×2` pooling & zero-shot causal mask — **KILL!**)
5. `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_stage1b_geom_v1.md` (`Stage-1B-Geom v3`: `K1 d1=87.8%`, `grav 3.13°`, `FoV 2.39%`, `rot 8.00°`; plus `v4` with `120` zero-leak multi-FoV `55°–105°` MP3D clips already snapped `Hab90 predHFOV` `73.0° -> 87.6°` and `+42.2 pp` `Hab90 fix d1` by Step 250!)
6. `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/remediation_g0_v3.md` (`G0-v3` `10.82B` FSDP2 + `2,500/2,500` zero-tool `E05 v2_s3` + `48/48` pytest)
7. Also read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_multifov_and_fast_kernels.md` and `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_nav_e2e_pilot_n0_n1.md` if present on disk!

## Deliverables (Be Concrete, Technical, & Ruthlessly Prioritized!)

### Part 1 — `Spatial-V2 v1.0` Modular Codebase Integration Blueprint (Ready for `Neon` to Implement!)
Design the EXACT clean, FSDP2-safe, `<=140 ms p95` single-forward-pass architecture inside `spatial_v2/` fusing ALL 4 proven winners:
1. **Single-Pass Dataflow (`Qwen3.5` `L0..L8` -> `QwenMicroGrounder` -> 3D Lift via `Stage-1B-Geom v4` -> `BS3 SE(3) GeoControlSlots` -> `L16/L24` Injection -> `QwenOFT`/`NavActionHead`/QA):**
   - Exact module boundaries, file layout (`spatial_v2/micro_grounder.py`, `spatial_v2/fast_deltanet.py`, `spatial_v2/causal_arm_c.py`, upgrades to `native_slots.py` & `stage2_model.py`), config flags (every component toggleable with zero-overhead default-off backward compatibility!), and exact tensor shapes/dtypes (`fp32` vs `bf16` + FSDP2 collective-order safety!).
   - **Critical question:** In multi-view Spatial QA (`N=16`) vs streaming VLA (`N=1` Nav / `N=2` LIBERO), how should `QwenMicroGrounder` (`640px` vs `768px` pre-merge `x17`/`x26norm` + `HighResRGBStem` + `L0+L8` prompt-only text) handle:
     (a) **Query-conditioned grounding** (Spatial QA prompt or manipulation instruction `"pick up the black bowl next to the ramekin"`) -> feeding top-`M` peaks + `28×28` eroded masklets + calibrated presence score directly into `SE(3)` `GeoControlSlots` 3D depth lifting (`z_final`, `K`, `c2w`) without breaking `P0.5` zero gold-answer leakage?
     (b) **Compute/VRAM budget at `N=16` views during Stage-2 training on `4× H100` (`80 GB`):** Do we run `QwenMicroGrounder` on `640px` on `k` selected/key views (or all `N=16` views at `384/640` with activation checkpointing) and `640px` at VLA `N=1/N=2` (`23.7 ms` full E2E!), and how do we initialize `QwenLast2BlocksLoRA` (`blocks.25..26` + `merger`) cleanly under FSDP2 without breaking `Qwen3.5` vision rotary or `Step-0` identity?
   - **Critical question #2 (`Stage-1B-Geom` + `causal_arm_c`):** Should `Spatial-V2` Stage-2 train `Arm C` with mixed bidirectional (`N=2, 4, 8, 16`) + block-causal (`N=4, 8`) attention masks (so KV-cached streaming `N=1` ALSO gets `>=90% d1` instead of zero-shot collapse!), OR stay strictly unpooled bidirectional over `[t-W+1..t]` (`W=2` LIBERO `53 ms`, `W=4` Nav `75 ms`)? Give exact math & latency tradeoff!

### Part 2 — Root-Cause Plan for Native End-to-End `R2R-CE` Navigation VLA (`N0`/`N1`/`V2`)
Our `400`-step Trinity fast-falsification pilot (`bs=8`, `3,200 / 62,749` steps = `5%` of 1 epoch, `--trainable-scope top_taps`) exposed `0 / 10,000` `STOP` calls (`SR=0.0`, `OSR=0.06`, `87.4%` forward collisions). Give the exact prioritized checklist + recipe fixes (data/action/frame alignment sanity checks, `STOP` binary gate vs class weighting, action chunking / multi-step horizon, trainable scope & LR/epochs, and how `Spatial-V2`'s native depth + `SE(3)` slots + `NavActionHead` should condition on 3D free-space/goal bearing!) so our next fast Trinity pilot clears `SR >= 25–35%` BEFORE launching Orchard `4× H100` `G4`!

### Part 3 — Blue-Sky Round 4 (Pie-in-the-Sky Breakthrough Ideas — Strictly Single-Checkpoint E2E!)
Now that we have proven:
- `+51.0 pp` on 5-demo `LIBERO-Spatial` (`B1 90% vs B0 39%`),
- Native `QwenMicroGrounder` beating `SAM 3` LoRA (`89.4%` unseen-room AUROC, `4.55%` FPR, `0` external detectors),
- `SE(3)` `GeoControlSlots` cutting 3D viewpoint-change error `-51.1%` and jumping cross-view ID `+20.0 pp`,
- Real `10.72B` full-32L single-checkpoint VLA at **`108–127 ms p95`** (`8–9 Hz`, zero visual compression),

Propose **3–5 bold, concrete, scientifically falsifiable "pie-in-the-sky" breakthroughs** that stay **100% inside ONE end-to-end differentiable checkpoint** and target our biggest remaining ceilings:
1. **Breaking past `B1` (`90%` fixed-cam) by `+15–30 pp` on zero-demo `LIBERO-Plus +Cam` (`376` unseen viewpoints), `d1/d2` 1-demo learning, and identical-distractor disambiguation** (e.g., 3D canonical viewpoint-invariant slot-centric action conditioning? Explicit 3D affordance / contact-point projection inside `QwenOFT`? Viewpoint-equivalized counterfactual slot supervision during Stage-2?).
2. **Breaking `<1%` micro-object recall from `26%` → `50%+` `T1@50` & solving open-vocabulary unseen queries (`77% → 90%+` AUROC) with zero external detector** (e.g., native two-stage differentiable foveal zoom / RoI re-encoding through `Qwen3.5` ViT on top-`K` heatmap peaks inside one checkpoint?!).
3. **True 4D dynamic motion + camera-egomotion disentanglement across `VSTI-450` / `DSI` / `Ego-Exo4D` / `HD-EPIC`** using our `400+` real `Point4D` clips (`shard00` + `shard01`).
4. **Stage-2/Stage-3 training curriculum & loss-balancing breakthroughs** (e.g., online difficulty/counterfactual twin curriculum, explicit slot-utilization bottleneck / dropout so the LLM *cannot* ignore `GeoControlSlots` during Stage-2/3!).

For EACH Blue-Sky idea, specify: (1) core mechanism, (2) why it stays 100% single-checkpoint E2E, (3) a **<= 1-hour Trinity fast-falsification test with an explicit KILL bar**, and (4) priority rank (`NOW for Spatial-V2 v1.0` vs `Stage-2/3 follow-on`).
