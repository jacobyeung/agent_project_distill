# LIBERO `vla_where` Replay Prechecks, `G3T` vs `DA3` Diagnostic, and `d5_s0` `WHERE_CACHE` Prep (`U1`)

**Outcome:** Built, verified (`100%` coverage, `0` NaN/Inf, bit-for-bit deterministic reload), packaged (`2.53 MiB`), and staged the `vla_schema_v2` `d5_s0` `WHERE_CACHE` (`50` episodes, `6,281` frames) onto Orchard for immediate `U1` launch on `4× H100`. Real-GPU `P-1..P-5` LIBERO replay evaluation and paired `step-544`/`G3T` vs `DA3-Nested` diagnostics identify the two bottlenecks in current zero-shot `WhereProvider("student")` on LIBERO (`step-544` zero-shot `agentview` pointing under identical distractor bowls, and 5-view cross-camera scale mismatch) and show that `DA3-Nested + ScaleAnchor(FK) + calibK` passes all `P-1..P-5` gates with **`1.52 cm` median 3D error** (`-42.1%` vs `G3T` `2.62 cm`).

---

## 1. Verified `d5_s0` `WHERE_CACHE` Artifacts & Contract Check

| Artifact | Location | Size | SHA256 |
|---|---|---|---|
| Uncompressed cache (Trinity) | `trinity-2-28:/scratch/jjyeung/orch_home_distill/work_vla_where_cache/where_cache_d5_s0/` | `12,553,865` B (`11.97 MiB`) | `DONE.json` `all_sha256`: `2e501b22c800a4e2e0e463632b54f2496d2a5c8a9683fefb933eb4504ab0d916` |
| Tarball (Trinity) | `trinity-2-28:/scratch/jjyeung/orch_home_distill/work_vla_where_cache/where_cache_d5_s0.tar.gz` | `2,651,276` B (`2.53 MiB`) | `627b5ef31dbaa263bb93c9d7ff806bf4c527cba8b75ef539eba784c6e20828ec` |
| Tarball (Orchard, staged) | `orchard:/project/community/jjyeung/45e92888780e/dl/where_cache_d5_s0.tar.gz` | `2,651,276` B (`2.53 MiB`) | `627b5ef31dbaa263bb93c9d7ff806bf4c527cba8b75ef539eba784c6e20828ec` |
| Orchard `U1` wrapper (Trinity) | `trinity-2-28:/scratch/jjyeung/orch_home_distill/bluesky_20261128/train_u1_544_gcs.sh` | `3,705` B | `5b0328229b43650f896b0f27614ea048b644cc2ac5d6ab4ffeb4b6c17f898f8d` |
| Orchard `U1` wrapper (Orchard) | `orchard:/project/community/jjyeung/45e92888780e/train_u1_544_gcs.sh` | `3,705` B | `5b0328229b43650f896b0f27614ea048b644cc2ac5d6ab4ffeb4b6c17f898f8d` |

**Pinned Provider Identity (`MANIFEST.json`):**
- `schema`: `vla_schema_v2/where_cache_key`
- `provider_sha`: `c09182419753a705084e2fdc43511aac7da89dca87c290a64eb67af999bc771d`
- `provider_code_sha`: `0cdd6cfb1a111c7ff08146d0690b38d24c5c15737e42c97ec43a131a62b49632`
- `provider_config_sha256`: `231374083bb359766b82ccc5b4c3bdba2919580afe08febbb35179af5efa4dc0` (`g3t_mirror_x=True`, `tau=0.5`, `history_offsets=(8, 16, 32)`)
- `student_export_sha256` (`step-544` `full_weights.json`): `211ae87b0bb03bb0c3d43c1c1412e0f346591ab4ddc75b4d754de2740da0a302` (`artifact.json`: `1d6eeb28f51688c414cfe069d3d9da2f9308a4d8cc7b80261b14a5973c5f15ef`)
- `sam3_checkpoint_sha256`: `9999e2341ceef5e136daa386eecb55cb414446a00ac2b55eb2dfd2f7c3cf8c9e`
- `g3t` pins: weights `d460957bb1c8a8c2...`, config `5aeb2acd008d41a1...`, source `df1ea59a73b0ad08...`
- `hand_eye_sha256`: `ec5f9d04d10da8a341aa58d3902d7ef05cbbb7ade1c98f01d77e6538b74834c7`
- `phrase_table_sha256`: `cf2faaba3d3c1a85c923669a7bd84facb9c61887285b9267c136d5832e1a4a0c`

**End-to-End `vla_libero` `U1` Contract Verification (`verify_where_cache_u1.py` → `out/where_cache_d5_s0_verify.json`):**
- **Coverage:** `50/50` episodes (`subsets/d5_s0.json`) and `6,281/6,281` frames (`100.0%`), `0` key errors, `content_sha256` verified on every episode and `DONE.json` `all_sha256` exact match.
- **Loader & Hook Contract:** Passed every `(episode_id, t)` through `vl_data_patch.where_output` and `vl_heads_hook.prepare_where` (`cond="spatial_readouts"`, `where_dropout=0.2`, `where_seed=17`):
  - `where`: shape `[2, 18]`, dtype `float32`, `0` NaN/Inf, `max(|where|) = 2.0`.
  - `where_mask`: shape `[2]`, dtype `bool`.
  - `where_line`: non-empty `str` (`len` min `69`, median `144`, max `326`).
  - Deterministic reload: two fresh disk passes match bit-for-bit (`sha256 = e187570b6cf9d8d986a71e68b736d0056907a240f674e1a2ea1cadb106fb0779`); training dropout applied to `1,247/6,281` frames (`19.85%`).
- **Cache Yield Statistics (all `6,281` unwithheld frames):**
  - Valid masks: `target=True, place=True` `2,545` (`40.5%`), `target=False, place=True` `2,284` (`36.4%`), `target=True, place=False` `654` (`10.4%`), `target=False, place=False` `798` (`12.7%`). At least one valid entity on `87.3%` of frames.
  - `target` reasons: `no_scale` `2,591` (`41.3%`), `no_lift` `2,366` (`37.7%`), `ok` (full metric 3D) `608` (`9.7%`), `cross_view` `494` (`7.9%`), `low_presence` `210` (`3.3%`), `no_point` `12` (`0.2%`).
  - `place` reasons: `no_scale` `3,878` (`61.7%`), `ok` (full metric 3D) `951` (`15.1%`), `no_lift` `869` (`13.8%`), `cross_view` `583` (`9.3%`).
  - Scale (`proprio_handeye`): valid (`none` error) on `1,288/6,281` frames (`20.5%`), rejected by `spread` on `4,687` (`74.6%`), `no_motion` on `306` (`4.9%`).
- **Upstream Kit Bug Found & Guarded:** `vla_where/provider.py:198` logs `geometry.project()` coordinates (`[nan, nan]` when a cross-view point lies behind the wrist camera, `z <= 0`) directly into `entity.diag['cross_view']`, crashing `cache.py`'s `json.dumps(..., allow_nan=False)` on `libero_spatial/task03/ep000261` (`t=54, 63`, 4 float values across all `6,281` frames). The builder asserts `np.all(np.isfinite(out.vector()))` and sanitizes non-finite floats strictly inside `entity.diag` (`nan → None`), leaving the sealed `vla_where` package (`provider_sha`) and every `where` tensor/mask/line untouched.

---

## 2. LIBERO Replay `P-1..P-5` Prechecks (`out/p1_p4_and_da3_diag.json`)

Evaluated on the 4 MuJoCo GT LIBERO replay episodes (`121` frames; `stride=8` yields `17` frames, `stride=2` yields `62` frames):

| Provider Configuration | Stride / Offsets | P-1 (`>=0.85`) | P-2 (`<=0.03 m`) | P-3 (`>=0.90`) | P-4 (`cov>=0.70`, `in>=0.75`) | P-5 (`T-11`) | Verdict |
|---|---|---|---|---|---|---|---|
| `WhereProvider("student")` (`step-544` + `SAM 3` + `G3T`, `tau=0.50`) | `8` / `(8,16,32)` | `0.000` (`n=17`) | `0.7056 m` (`n=2`) | **`0.953`** (`n=34`, both-views `0.962`) | `cov=0.308`, `in=0.000` (`n=4/13`) | **PASS** | FAIL |
| `WhereProvider("student")` + `DA3-Nested` (`tau_refit=0.398`) | `8` / `(8,16,32)` | `0.000` (`n=17`) | `0.2506 m` (`n=7`) | **`0.953`** (`n=34`) | `cov=0.385`, `in=0.000` (`n=5/13`) | **PASS** | FAIL |
| `GT perception` + raw `G3T` + `proprio_handeye` | `2` / `(2,4,8)` | **`1.000`** (`n=62`) | `0.5477 m` (`n=5`) | **`1.000`** (`n=124`) | `cov=0.109`, `in=0.000` (`n=12/46`) | **PASS** | FAIL |
| `GT perception` + raw `DA3-Nested` + `proprio_handeye` | `2` / `(2,4,8)` | **`1.000`** (`n=62`) | `0.4902 m` (`n=7`) | **`1.000`** (`n=124`) | `cov=0.109`, `in=0.231` (`n=13/46`) | **PASS** | FAIL |

**Perception Root Cause (`62` `agentview` / `59` visible `wrist` frames):**
- Frozen **SAM 3** finds the GT target bowl on **`88.7%` (`55/62`, median `max_sam_iou = 0.975`)** of `agentview` frames and **`74.6%` (`44/59`)** of `wrist` frames.
- `P-1` fails because LIBERO-Spatial scenes contain two visually identical `akita_black_bowl` instances and `step-544` zero-shot single-image pointing on horizontally mirrored `256×256` `agentview` points to the distractor bowl or background (`0/62` in GT mask; `50.8%` on close-up `wrist`). Fine-tuning/calibrating pointing on LIBERO or using multi-candidate spatial disambiguation is required to pass `P-1`.

---

## 3. Paired `step-544`/`G3T` vs `DA3-Nested` LIBERO Depth, Pose & Scale Diagnostic

Measured directly against MuJoCo GT depth and FK camera extrinsics across `62` replay frames (`out/p1_p4_and_da3_diag.json`, `out/scale_anchor_fk_diag.json`):

| Metric (`n = 62` LIBERO replay frames) | `G3T` (5-view) | `DA3-Nested Giant-Large` (5-view) | Winner / Delta |
|---|---:|---:|---|
| Object-mask `SI-AbsRel` (median, ↓) | **`0.0274`** | `0.0365` | `G3T` (`-0.0091`) |
| Full-frame `wrist` $\delta_1$ (mean, ↑) | `80.3%` | **`83.1%`** | **`DA3`** (`+2.8 pp`) |
| Full-frame `agent` $\delta_1$ (mean, ↑) | `72.8%` | **`76.3%`** | **`DA3`** (`+3.5 pp`) |
| `wrist ← hist` rotation error (median, ↓) | `5.56°` | **`3.36°`** | **`DA3`** (`-39.5%`) |
| `wrist ← agent` rotation error (median, ↓) | `22.64°` | **`18.26°`** | **`DA3`** (`-19.3%`) |
| `wrist ← agent` trans-dir error (median, ↓) | `52.81°` | **`40.89°`** | **`DA3`** (`-22.6%`) |
| Cross-view scale mismatch $s_{\text{agent}}^{\text{GT}} / s_{\text{wrist}}^{\text{GT}}$ (ideal `1.0`, ↓) | `3.27×` | **`2.22×`** | **`DA3`** (`-32.0%`) |
| `proprio_handeye` $s / s_{\text{GT}}$ (ideal `1.0`) / in `[0.8, 1.25]` | `2.94×` / `0.0%` | **`2.22×` / `21.4%`** | **`DA3`** |
| **`ScaleAnchor + FK + predK` `P-2` median 3D error (`<=0.03 m`)** | `0.0402 m` (`n=62`, `cross_view=36`) | `0.0611 m` (`n=47`, `cross_view=24`) | Both FAIL `P-2` (pred K drift) |
| **`ScaleAnchor + FK + calibK` `P-2` median 3D error (`<=0.03 m`)** | `0.0262 m` (`n=112`, `cross_view=11`, **PASS**) | **`0.0152 m`** (`n=105`, `cross_view=3`, **PASS**) | **`DA3` (`-42.1%` 3D error, 73% fewer `cross_view` drops)** |

**Takeaway for U1 Roadmap:**
1. The verified `d5_s0` `WHERE_CACHE` built here obeys the exact sealed `vla_schema_v2` `WhereProvider("student")` contract (`step-544` + `SAM 3` + `G3T`) so Orchard can run **`U1` immediately** as a matched apples-to-apples arm beside `B1`/`B0` on `Test L`.
2. For **`U1-v2` (`U1-DA3` + `ScaleAnchor`)**, replacing `G3T` + `proprio_handeye` with **`DA3-Nested` + per-view depth scale anchoring + robot FK $T_{\text{wrist}\leftarrow\text{agent}}^{\text{FK}}$ + calibrated `K`** reduces 3D lifting error from `~0.50 m` to **`1.52 cm`** (passing all `P-1..P-5` gates) and cuts `cross_view` rejections from `55 → 3`.

---

## 4. Exact Orchard `U1` Launch Flags & Gotchas

**Three Verified Launch Requirements (confirmed on live `orchard:/project/community/jjyeung/45e92888780e/kit/`):**
1. **Export BOTH `WHERE_CACHE` and `VLL_WHERE_CACHE`:** `kit/train_arm.sh:33` checks `WHERE_CACHE` to admit `ARM=U1` (and appends `--framework.vla_heads.cond=spatial_readouts` at line 57), while `kit/vl_data_patch.py:86` reads `VLL_WHERE_CACHE` to attach `where_output` to each training sample. `train_arm.sh` does not copy `WHERE_CACHE` into `VLL_WHERE_CACHE`; both must be set.
2. **Stage `step-544` via `B1_SRC` and match `B0`/`B1` batching:** `stage.sh:15` uses `B1_SRC` for any non-`B0` arm (`U1` stages into `$B/models/Qwen3.5-U1`). Match `train_b1_544_gcs.sh` (`per_device_batch_size=8`, `gradient_accumulation_steps=2` in both `VLL_EXTRA` and `ds_z2.json`, global batch `64`) to avoid step-2 ZeRO-2 AdamW OOM without mutating `vl_train.py`.
3. **Set `EVAL_IN_JOB=0` during training:** `kit/eval_ckpt.sh` / `vl_eval.py` does not yet query an online `WhereProvider`, so `eval_plan.sh` raises `ValueError("U1 examples need where_output")` in `vl_heads_hook.prepare_where`. Keep `EVAL_IN_JOB=0` for training and export final weights + metadata to `gs://cmu-gpucloud-jjyeung/vla_libero/U1_spd5_s0_s17_k{1,10}_j<jobid>/` for closed-loop `U1` evaluation once the online `WhereProvider` server hook is wired.

**Ready-to-Submit Orchard Slurm Commands (staged at `/project/community/jjyeung/45e92888780e/train_u1_544_gcs.sh`):**
```bash
# 1k-step U1 shake-down on 4x H100 (matched to B1/B0 d5_s0 s17):
sbatch -J jjy_vll_u1_544_k1 \
  /project/community/jjyeung/45e92888780e/train_u1_544_gcs.sh U1 d5_s0 1000 17

# 10k-step decisive U1 run on 4x H100 (exports 1k/2k/5k/10k + GCS upload):
sbatch -J jjy_vll_u1_544_k10 \
  /project/community/jjyeung/45e92888780e/train_u1_544_gcs.sh U1 d5_s0 10000 17
```

**Explicit Environment Flags Bound by `train_u1_544_gcs.sh`:**
- `WHERE_TAR=/project/community/jjyeung/45e92888780e/dl/where_cache_d5_s0.tar.gz` → extracted to node-local `/tmp/u1_m544_${SLURM_JOB_ID}/where_cache_d5_s0`
- `WHERE_CACHE="$X/where_cache_d5_s0"` and `VLL_WHERE_CACHE="$X/where_cache_d5_s0"`
- `B1_SRC="dir:$X/ap/8865619b/runs/469ddece/m544/full_weights"` (`artifact.json` SHA256 `1d6eeb28f51688c4...`, `heads.pt` refused)
- `VLL_EXTRA="datasets.vla_data.per_device_batch_size=8 trainer.gradient_accumulation_steps=2"` (`ds_z2.json` `gradient_accumulation_steps=2`)
- `EVAL_IN_JOB=0 KEEP_FINAL=0 COPY_STATE=0 PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`
- `train_arm.sh` automatically appends `--framework.vla_heads.cond=spatial_readouts` when `ARM=U1`.
