# Stage-1B Grounding Distillation Targets: Offline `C2`-LoRA `SAM 3` Eroded Masklets & Verified Empty-Frame Hard Negatives

- **Date:** `2026-11-28` (`trinity-2-28`, GPU `6` wrapped in `/data3/shared/scripts/vnice/vnice.sh`, peak VRAM `6.06 GiB`, `739.7 s` wall clock, `0` `/data2`/`/home` writes, `0` deletions, `0` git ops)
- **Verdict:** **`READY_FOR_STAGE_1B`** — **`7,170`** verified grounding targets (`6,437` `train` across `192` rooms / `208` captures + `733` room-disjoint `train_dev` across `22` rooms / `25` captures; `233` clean K1 captures / `214` physical rooms / `2,920` distinct frames total), exact **`40.0%` micro (`<1%`) / `30.0%` empty hard-negatives / `30.0%` ordinary positives**, **`0`** benchmark leaks (`21/21` canaries passed), **`0`** rectangular box fills (`max box_mask_fill_ratio = 0.8996`, `max 28×28 fill = 0.8316`), **`6/6` `pytest` tests passed (`1.53 s`)**.

---

## 1. Zero-Leakage & Room-Disjoint Split Audit

`work_c2_mask_targets/split_guard.py` enforces a fail-closed dual guard combining `e05_api_factory.exclusions.RoomExclusionGuard` (`11/11` SHA256-pinned canaries), `spatial_v2.data_k1_local.RoomExclusionGuard` (`5/5` canaries), and explicit `DEV-MASK 117` (`PROMPTS_J1.json`, `46` captures / `35` rooms) + `VSTI-450` + `ReSTI` (`scene0000..0149`, incl. rescans) + unknown-ID canaries (`5/5` extra canaries).

| Guard / Split Invariant | Measured Value | Status |
|---|---|---|
| Sealed `split_guard_sha256` | `92d8bf522cc974a978f7e3da5c5ebf614e66dcc71148f6d66bf90d658a962505` | **PINNED** |
| Canary Suite (`E05` 11 + `K1` 5 + `DEV-MASK 117` / `VSTI-450` / `ReSTI` 5) | `21 / 21` blocked fail-closed | **PASS** |
| Overlap with `K1-heldout`, `DEV-MASK 117`, `BENCH_v2`, `R0-dev`, `R0-rl`, `dev-S1`, `withheld-80`, `ReSTI`, `VSTI-450` | **`0 / 7,170`** rows (`0 / 233` captures, `0 / 214` rooms) | **PASS** |
| `train` Split (Stratified ~90% Physical Rooms) | `192` rooms / `208` captures (`103` ARKit, `25` ScanNet, `64` ScanNet++) | **PASS** |
| `train_dev` Split (Stratified ~10% Physical Rooms for G2 FPR Calibration) | `22` rooms / `25` captures (`12` ARKit, `3` ScanNet, `7` ScanNet++) | **PASS** |
| `train` vs `train_dev` Physical Room / Capture Overlap | **`0` rooms / `0` captures** | **PASS** |

---

## 2. Offline Extraction Acceptance & Rejection Breakdown

All `3,261` unique frames (`13,193` candidate queries across `233` clean K1 train captures) ran through `SAM 3` `1008×1008` with the `C2` Step-1000 rank-16 LoRA checkpoint (`work_c2_sam3/run_v1/final_c2_lora.pt`, sha256 `bfe62b5a201e144e...`):
- **Text-only C2 presence pass** computes calibrated `c2_presence_score` and `c2_joint_score` for every positive and empty query on shared FPN features.
- **Box-prompted C2-SAM3 pass** (`text = query_text` + `append_boxes(box_1000)`) decodes `288×288` masks, upsamples to the capture's native `(H, W)` (`240×320` landscape or `320×240` portrait ARKit), clips strictly to `box_1000`, applies **1-px morphological erosion** (`binary_erosion`), and rejects any empty (`<4 px`) or degenerate rectangular (`fill_ratio >= 0.90` or `28×28` fill `>= 0.95`) mask — never falling back to rectangle fill.
- **`k1_gt_c2_verified`** additionally filters out shifted/occluded GT projections (`sam3_gt_iou_raw < 0.35` for `<1%`, `< 0.45` for `>=1%`).
- **`k1_empty_hardneg`** enforces 0-pixel GT absence + symmetric synonym/stem/token-overlap exclusion against all frame-present labels (including 1-px fragments) and rejects probable unannotated positives (`c2_presence >= 0.85` and `c2_joint >= 0.70`).

### 2.1 Source-Level Extraction Summary

| Source Stream | Evaluated | Accepted (`Rate`) | Rejected (`Rate`) | Rejection Breakdown |
|---|---:|---:|---:|---|
| **`e05_v2_c2_eroded`** (`v2_s1` `440` + `v2_s2` `852` snapshot, `258` dupes -> `1,034` unique across `157` caps / `148` rooms) | `1,034` | **`1,013` (`97.97%`)** | `21` (`2.03%`) | `degenerate_rectangular_fill_ge_090`: `21` |
| **`k1_gt_c2_verified`** (all `233` clean K1 train captures, stuff/junk excluded) | `7,965` | **`5,247` (`65.88%`)** | `2,718` (`34.12%`) | `empty_sam3_mask_in_box`: `1,187`; `low_sam3_gt_iou_lt_0.35`: `908`; `low_sam3_gt_iou_lt_0.45`: `511`; `empty_after_1px_erosion`: `102`; `degenerate_rectangular_fill_ge_090`: `10` |
| **`k1_empty_hardneg`** (`2,989` in-capture + `1,205` cross-capture) | `4,194` | **`4,038` (`96.28%`)** | `156` (`3.72%`) | `c2_probable_unannotated_positive`: `156` |
| **Total Extracted Pool** | **`13,193`** | **`10,298` (`78.06%`)** | `2,895` (`21.94%`) | — |

### 2.2 Acceptance & Rejection by Pre-Erosion GT Area Bucket

| Stream / GT Area Bucket | Evaluated | Accepted (`Rate`) | Rejected (`Rate`) |
|---|---:|---:|---:|
| `e05_v2_c2_eroded` — `micro_<1pct` | `54` | **`54` (`100.00%`)** | `0` (`0.00%`) |
| `e05_v2_c2_eroded` — `small_1_5pct` | `361` | **`361` (`100.00%`)** | `0` (`0.00%`) |
| `e05_v2_c2_eroded` — `regular_>5pct` | `619` | **`598` (`96.61%`)** | `21` (`3.39%`) |
| `k1_gt_c2_verified` — `micro_<1pct` | `4,732` | **`2,719` (`57.46%`)** | `2,013` (`42.54%`) |
| `k1_gt_c2_verified` — `small_1_5pct` | `2,532` | **`1,914` (`75.59%`)** | `618` (`24.41%`) |
| `k1_gt_c2_verified` — `regular_>5pct` | `701` | **`614` (`87.59%`)** | `87` (`12.41%`) |

---

## 3. Final Balanced `Stage-1B` Dataset Counts (`40% / 30% / 30%`)

Balanced selection retains `100%` of accepted `e05_v2_c2_eroded` targets (`1,013` items) and tops up each bucket via capture-round-robin from `k1_gt_c2_verified` and `k1_empty_hardneg` independently inside `train` and `train_dev`.

### 3.1 Split × Area Bucket & Sampling Mix

| Split | Total Rows | Distinct Captures / Rooms / Frames | `micro_<1pct` (`micro_pos_40`) | `empty` (`empty_hardneg_30`) | `small_1_5pct` + `regular_>5pct` (`ordinary_pos_30`) |
|---|---:|---|---:|---:|---:|
| **`train`** | **`6,437`** | `208` caps / `192` rooms / `2,610` frames | `2,575` (**`40.00%`**) | `1,931` (**`30.00%`**) | `1,102` + `829` = `1,931` (**`30.00%`**) |
| **`train_dev`** | **`733`** | `25` caps / `22` rooms / `310` frames | `293` (**`39.97%`**) | `220` (**`30.01%`**) | `133` + `87` = `220` (**`30.01%`**) |
| **`all`** | **`7,170`** | **`233` caps / `214` rooms / `2,920` frames** | **`2,868` (`40.00%`)** | **`2,151` (`30.00%`)** | **`1,235` + `916` = `2,151` (`30.00%`)** |

### 3.2 Source × Post-Erosion Area Bucket & Domain Coverage (`all` / `train` / `train_dev`)

| Source × Area Bucket | `all` (`N=7,170`) | `train` (`N=6,437`) | `train_dev` (`N=733`) |
|---|---:|---:|---:|
| `e05_v2_c2_eroded` — `micro_<1pct` | `63` | `59` | `4` |
| `e05_v2_c2_eroded` — `small_1_5pct` | `327` | `286` | `41` |
| `e05_v2_c2_eroded` — `regular_>5pct` | `623` | `577` | `46` |
| `k1_gt_c2_verified` — `micro_<1pct` | `2,805` | `2,516` | `289` |
| `k1_gt_c2_verified` — `small_1_5pct` | `908` | `816` | `92` |
| `k1_gt_c2_verified` — `regular_>5pct` | `293` | `252` | `41` |
| `k1_empty_hardneg` — `empty` (`in_capture` / `cross_capture`) | `2,151` (`1,524` / `627`) | `1,931` (`1,362` / `569`) | `220` (`162` / `58`) |
| **By Domain (`arkitscenes` / `scannet` / `scannetpp`)** | `2,729` / `1,037` / `3,404` | `2,441` / `904` / `3,092` | `288` / `133` / `312` |

---

## 4. Eroded Mask Quality, Fill-Ratio Distribution & `train_dev` G2 Calibration

| Diagnostic Metric | Mean | p10 | p25 | Median | p75 | p90 | Max |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`box_mask_fill_ratio`** (all `5,019` positives, strict `<0.90`) | `0.4845` | `0.2302` | `0.3583` | `0.4931` | `0.6190` | `0.7195` | **`0.8996`** |
| **`mask_28x28_fill_ratio`** (canonical `28×28` masklet, strict `<0.95`) | `0.4439` | `0.2079` | `0.3265` | `0.4515` | `0.5696` | `0.6620` | **`0.8316`** |
| **`e05_v2_c2_eroded` Eroded Mask IoU vs K1 GT** (`n=1,013`) | `0.6588` | `0.2424` | `0.5207` | `0.7374` | `0.8583` | `0.9181` | `0.9709` |
| **`k1_gt_c2_verified` Eroded Mask IoU vs K1 GT** (`n=4,006`) | `0.6077` | `0.3710` | `0.4840` | `0.6176` | `0.7422` | `0.8295` | `0.9663` |

- **C2-LoRA Presence Separation (`all` / `train_dev`):** `c2_presence_auroc = 88.90%` / `88.28%` (`pos_mean = 0.7179`, `neg_mean = 0.2243` on `all`; `0.7063` vs `0.2210` on `train_dev`).
- **`train_dev` G2 Empty-Frame FPR `<= 5.0%` Reference Calibration (`N = 733`, `513` pos / `220` empty):**
  - `c2_presence_score >= 0.7461` → **`5.00%` FPR (`11/220`)**, `96.58%` precision, `60.62%` TPR (`311/513`).
  - `c2_joint_score >= 0.3021` → **`5.00%` FPR (`11/220`)**, `96.49%` precision, `58.87%` TPR (`302/513`).

---

## 5. Verification & Ready-to-Use Artifact Paths for `Stage-1B`

- **Pytest Verification (`/scratch/jjyeung/envs/p1cpu/bin/pytest -v work_c2_mask_targets/test_mask_targets.py`):** **`6 / 6` PASSED in `1.53 s`** (zero-leak canaries across all held-out benchmarks, 0/N emitted leaks + room-disjoint `train`/`train_dev`, 100% schema & eroded non-rectangularity, raw rectangle fill rejection unit test, compressed `28×28` + `56×56` `.npz` decode round-trip & `native_slots.py::build_differentiable_box_grid` exact parity, balanced `40/30/30` multi-source mix).
- **Stage-1B Dataset Artifacts (`/scratch/jjyeung/orch_home_distill/stage1b_mask_targets/`):**
  - `manifest_train.jsonl` (`6.6 MB`, `6,437` rows, `192` rooms / `208` captures)
  - `manifest_train_dev.jsonl` (`770 KB`, `733` rows, `22` room-disjoint calibration rooms / `25` captures)
  - `manifest_all.jsonl` (`7.4 MB`, `7,170` rows)
  - `masks/<capture_stub>.npz` (`233` compressed archives, `2.47 MB` total; `uint8` `mask_28x28` `(K, 28, 28)` + `mask_56x56` `(K, 56, 56)` + `item_ids`, indexed by `mask_28x28_npz` + `mask_npz_index`)
  - `split_manifest.json` & `build_summary.json`
- **Builder, Reader & Tests (`/scratch/jjyeung/orch_home_distill/work_c2_mask_targets/`):**
  - `split_guard.py`, `mask_target_io.py` (`load_mask_target`, `Stage1BMaskTargetReader`), `build_c2_mask_targets.py`, `test_mask_targets.py`.
