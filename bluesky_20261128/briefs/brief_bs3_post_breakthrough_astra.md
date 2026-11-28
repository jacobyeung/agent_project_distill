# Blue-Sky Round 3 (Post-Breakthrough Synthesis & Pie-in-the-Sky Ideation)

**Trigger:** Two major verified empirical breakthroughs just landed in parallel:
1. **`Test L` (`LIBERO-Spatial`, 5-demo `d5_s0`, `1,000` steps, identical `ZeRO-3 bf16`, identical QwenOFT head, ZERO external tools, single E2E checkpoint):**
   - Base `Qwen3.5-9B` (`B0`, `Job 176687`): **`39 / 100` (`39.0%` SR)**
   - Spatial-pretrained `step-544` (`B1`, `Job 176685`): **`90 / 100` (`90.0%` SR)**
   - **Paired Delta: `+51.0 pp` (`8/10` task wins, `2/10` ties at `10/10`, `0/10` losses, `0` NaN, `0` client errors)!**
2. **`Arm C` (`DA3-Nested` multi-view alternating-attention trunk + `VLMGeometryBridge`, `kt6_s1a_arm_c_v1`, `1,000` steps) & Geometry Receipts:**
   - Cleared 100% of `G1` gates on `K1-heldout` (`n=53` unseen rooms): **`rot_med 7.64°`** (`4.53°` clip-med, **`92.37% <15°`**), **`trans_dir 9.48°`**, **`AbsRel 0.0909`**, **`d1 95.38%`**, **`grav 4.53°`**, **`FoV err 5.07%`**, linear 3D probe on `4096-d` VLM tokens **`P_cam R²=0.9296` (`0.22 m`), `P_world R²=0.6788` (`1.46 m`)**, and bit-exact **`0.000°` parity** inside `spatial_v2/arm_c_loader.py`.
   - `DA3-Nested + FoVFix` hit **`90.4% d1` (`AbsRel 0.100`, `5.5 cm` leg err)** on `90°` Habitat `R2R-CE` (vs `V-C` raw `14.4% d1`, `AbsRel 0.891`), AND `DA3-Nested + ScaleAnchor(FK) + calibK` hit **`1.52 cm`** 3D error on LIBERO (`-42.1%` vs `G3T` `2.62 cm`, `cross_view` drops `55 → 3`).
   - Meanwhile, **`step-544` zero-shot pointing failed (`0/62`) on mirrored `256×256` LIBERO `agentview` with two identical distractor bowls** (whereas `SAM 3` found the GT bowl `88.7%`, `0.975` median IoU), AND `C2` (`SAM 3` LoRA) showed `<1%` small-object recall plateaus at `14%` on `stride-14` (`72×72`) feature maps even while slashing empty-frame FPR `-61.6%`.
   - **`Test N` (`2,240` Habitat runs)** proved `ClickTranslator` is confounded (`standoff_m=0.5 m` deadband + overshoot reward) → navigation VLA transfer MUST use a native end-to-end discrete action/stop head.

## Hard Constraints
- **100% SINGLE END-TO-END DIFFERENTIABLE CHECKPOINT** for VLA fine-tuning & inference (zero external `DA3`/`SAM 3`/`Point4D`/XML subprocesses at serving or policy FT).
- Build on our verified `spatial_v2/` `Arm C` + `z0/K` + `K=32 GeoControlSlots` + `Qwen3.5-9B` architecture (`bluesky_20261128/reports/astra62_e2e_master_plan_20261128.md`).
- Read-only ideation & surgical design critique — do NOT modify any files.

## Questions to Push Beyond Incremental Thinking (Be Bold, Rigorous & Mechanistic)
1. **Why did `B1` (`step-544`) jump `+51.0 pp` (`39% → 90%`) over `B0` at `1k` steps on 5-demo `LIBERO-Spatial`—and what does that reveal about WHERE `Spatial-V2` can achieve an even bigger, undeniable breakthrough over `B1` (`step-544`)?**
   - If `B1` already nears ceiling (`90%+`) on fixed-camera 5-demo `LIBERO-Spatial`, where will `B1` break down? Consider: (a) zero-demo unseen camera viewpoints (`LIBERO-Plus +Cam`, `376` eps), (b) **1-demo / 2-demo ultra-low-data sample efficiency** (`d1_s0` / `d2_s0`), (c) identical-distractor spatial disambiguation (remember `step-544` got `0/62` on mirrored `agentview` bowls!), (d) **unseen-building `R2R-CE` navigation (`val_unseen_600_s0`)**, and (e) **general spatial QA across static/dynamic/multi-view/long-horizon** (`VSI/ReVSI/VSTI/ReSTI/DSI/Ego-Exo4D/HD-EPIC`).
2. **Propose 4–6 genuinely pie-in-the-sky yet end-to-end-differentiable mechanisms (trainable INSIDE our single `Spatial-V2` checkpoint) that go far beyond `Stage-1B/2/3` as currently drafted:**
   - Think across:
     - **Viewpoint-Invariant 3D Representation & Camera-Extrinsics Equivariance for `+Cam` Zero-Shot Robustness:** How can `Arm C`'s alternating attention + `GeoControlSlots` + `CanonField3D` make a policy fine-tuned ONLY on canonical LIBERO viewpoints succeed zero-shot under massive camera rotations/translations (`+Cam`) AND unseen `R2R-CE` floorplans—without needing robot data during pretraining?
     - **Solving the Identical-Distractor & `<1%` Small-Object Bottleneck Natively (`0/62` bowls & `14%` `<1%` recall):** How do we make `Spatial-V2`'s native `GeoControlSlots` + shallow multiscale RGB stem achieve **spatial relational disambiguation** ("the black bowl *between the plate and the ramekin*" / "the tiny white outlet *to the left of the lamp*") without external `SAM 3`?
     - **Self-Supervised / Synthetic Physics & 3D Geometric Pretraining Flywheel (Zero New Robot Labels):** Using our unlimited Gemini API (`E05 v2` already >`1,640` verified traces & `1,200` consensus boxes at `11+ rows/min`) + `Arm C` + `Point4D` + `Habitat`/3D-asset view synthesis (`GaugeTwin` camera-pose jitter!), what is the single highest-leverage training objective that simultaneously boosts **general Spatial QA AND downstream VLA generalization**?
     - **Fast-Inference (<50–100 ms/chunk) Single-Checkpoint Architecture Trick:** Right now `Arm C` (`16` views) takes `364 ms` (`p95 = 370 ms`), while 2-view VLA inference (`agentview + wrist` or streaming `1` new nav frame) needs **`≤100–150 ms/chunk`**. How do we make `Arm C` + `GeoControlSlots` + `Qwen3.5-9B` run blazingly fast at batch-1 VLA deployment while keeping `7.6°` / `95% d1` geometric power?
3. **Rank the Top 3 High-Impact Additions We Should Fold Into `Stage-1B` / `Stage-2` / `Stage-3` Immediately (and What to Explicitly Defer/Kill):**
   - For each Top 3 addition, give: (i) exact mechanism inside `spatial_v2/`, (ii) exact 2-hour fast-falsification test (`fast_eval.py` or `1k`-step probe), (iii) expected gain on BOTH Spatial QA and VLA (`+Cam`, `d1/d5` LIBERO, `R2R-CE`), and (iv) exact kill criterion.

Output a crisp, high-density research memo (no fluff, no pleasantries).
