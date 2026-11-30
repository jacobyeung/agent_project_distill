# Orchard recovery inventory (read-only, 2026-11-30)

Sources: `repo_distill_push` launchers, `bluesky_20261128/{reports,logs,briefs}`, GCS `storage ls -l` via `gcloud_orchard.sh` (metadata only), `ls` of `/scratch/jjyeung` on trinity-2-18. No Orchard command, edit, upload, download, delete or Git was run.
P = `/project/community/jjyeung`, V = `$P/45e92888780e`, G = `gs://cmu-gpucloud-jjyeung`.

## Table 1: every `/project/community` dependency

| Path | Read by (stage) | Size | Intact copy elsewhere? |
|---|---|---|---|
| `$P/gcloud/` (gcloud auth config) | `orchard_submit_gcs.sh` (a) and every launcher (b–f) | 7.6 MB (`gcloud_cfg_orchard`) | **Yes**: `/scratch/jjyeung/gcloud_cfg_orchard/` (account `jjyeung@…`, credentials.db + access_tokens.db present) and `/scratch/jjyeung/gcloud_local/gcloud.tar.gz` (91 MB, includes SDK). Not on GCS (`G/gcloud/` holds only `tmp/`). |
| `V/envs/e_sv` (py3.10, torch 2.6.0+cu124, transformers 5.3.0, timm 1.0.30, peft 0.21.2, av 12.3.0, numpy 1.26.4) | stage2, stage3, eval_qa, vla_libero_s2 (train and policy worker), nav_s2, train_nav, eval_nav (b–f) | several GB | **No tarball anywhere.** Rebuild recipe: `kit/setup_stack.sh` (venv from uv py3.10, `pip install` with `--extra-index-url https://download.pytorch.org/whl/cu124`, then `pip freeze > envs/e_sv.freeze.txt`, 2965 B). Only the *listing* of the recipe survives, in `bluesky_20261128/logs/vla_eval_env_probe/probe_out.txt` (lines 276–362). Freeze content is not in any local file. |
| `V/envs/e_lb` (py3.10, torch 2.6.0+cpu, mujoco 3.2.3, robosuite 1.4.0, bddl, numpy 1.24.4, scipy 1.15.3, websockets 16.1.1, msgpack 1.2.4) | vla_libero_s2 eval client (e) | ~1–2 GB | **No tarball.** Built from `V/dl/lb.txt` (not preserved) via `uv pip install --index-strategy unsafe-best-match --extra-index-url …/whl/cpu`; freeze `envs/e_lb.freeze.txt` (1743 B) not preserved. Wheel fetcher `kit/fetch_wheels.sh` also gone. |
| `$P/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a` | stage2, stage3, train_nav (B0 parent); vla training | ~19 GB | **Public on HF** (`Qwen/Qwen3.5-9B`, pin revision `c2022362…`). Also embedded in GCS bundles (see Table 2). Not stored as a raw model on GCS. |
| `$P/okh7/i_bb09a77d/m.tar` (m544 full_weights + `ap/93ccadab/m544/artifact.json`) | `orchard_train_nav_vla.sh:356` (M544_TAR, only when a launch selects m544) | tens of GB | **Not on GCS, not on HF.** The only other copy is the processor fixture (22 MB) at `trinity-2-28:/scratch/jjyeung/stage3_eval_assets/qwen35_processor/` (and `work_vla_where_cache/m544_full_weights`, not weights). B1/m544 eval receipts are on GCS (`spatial_v2/eval7/b1_m544_eval6_v1/`, 8 MB), but not the weights. Decision 2026-11-30: nav default parent is clean B0, m544 is forbidden as default, so m544 is not needed for N0/N1 or later stages. |
| `$P/orch_qwen_stage/qwen35_9b_model` | older staging path in stage scripts | ~19 GB | HF (same as above). |
| `V/data/lerobot/libero_spatial_no_noops_1.0.0_lerobot` (+ `libero_10/goal/object`), `V/data/hdf5/libero_spatial/*_demo.hdf5` | vla_libero_s2 train (stage 4a) | several GB | **Public on HF**: `IPEC-COMMUNITY/libero_*_no_noops_1.0.0_lerobot` (revisions pinned 2026-11-11 in `setup_stack.sh` p_data4) and `yifengzhu-hf/LIBERO-datasets` (HDF5). **Not on GCS** (launcher's `GCS_LIBERO_TAR=…/vla_libero/datasets/libero_spatial_lerobot.tar` does not exist). |
| `V/kit/` (`subsets/{d1,d5,d50}_s0.json`, `build_subset.py`, `vl_eval.py`, `vl_server.py`, `vl_env.sh`, `plus_camera_ids.json` 13,860 B, `train_arm.sh`, `eval_plan.sh`, `libero_spatial_manifest.json`, `overlay_data_config.diff`) | stage 4a train + eval | small | **Not on GCS, not in repo** except as a text listing in `probe_out.txt`. Subsets are regenerable by `make_spec.py` (identical-to-pilot check exists in `setup_stack.sh`); `plus_camera_ids.json` regenerable by `kit/prep_checks.sh pin`. Original files are lost if `V/kit` was swept. |
| `V/src/{LIBERO-master,LIBERO-plus-main,starVLA-985c…,starVLA-pilot}`, `V/dl/{LIBERO,LIBERO-plus}.tar.gz` | stage 4a | <1 GB | **Public**: `Lifelong-Robot-Learning/LIBERO` master and `sylvestf/LIBERO-plus` main (codeload URLs in `setup_stack.sh`); starVLA commit `985c…` (GitHub, public) plus the local "pilot" overlay (`overlay_data_config.diff`, lost with kit). |
| `V/cfg/{libero,plus}/config.yaml`, `V/osmesa/`, `V/st/gl` | stage 4a eval (MuJoCo GL) | small | Regenerable (config via setup_stack p_cfg; osmesa from conda/apt build). `osmesa` build is not preserved. |
| `$P/spatial_v2_launch/`, `$P/nav_v3_launch/` (launcher copies, logs) | manual launches | small | Launchers are in repo and in GCS code tars. Logs: live mirror at `G/orchard_live_logs/`. |
| `$P/spv2_dyn4d_s{0,1}/`, `$P/newbench_dyn4d/` | dyn4d extraction | data | Teacher outputs on GCS (`spatial_v2/dyn4d_teachers_v1/shard00,01`, `dyn4d_inputs_v1/` 2.42 GiB). |

Stage grouping of the dependencies above:
- (a) `orchard_submit_gcs.sh`: only `$P/gcloud` (line `cp -r /project/community/jjyeung/gcloud/.`). Everything else comes from GCS.
- (b) Stage-2 and (c) Stage-3 train: gcloud, `e_sv`, Qwen3.5-9B snapshot. DA3 src/deps/weights, data and code come from GCS.
- (d) 6-bench QA eval: gcloud, `e_sv`. (Qwen via the Stage-3 bundle's tokenizer/config; B0 evals use the HF snapshot.)
- (e) Stage-4a LIBERO train + eval: gcloud, `e_sv`, `e_lb`, whole `V/` tree (kit, src, data, cfg, osmesa).
- (f) Stage-4b R2R-CE train + eval: gcloud, `e_sv` (`V/envs/e_sv/bin/python`), Qwen3.5-9B snapshot, m544 tar only if selected. Habitat env, Mesa and eval assets come from GCS.

## Table 2: what survived on GCS (`G/`; sizes from `storage ls -l`)

| URI | Size | Notes |
|---|---|---|
| `spatial_v2/stage2_data_v1/da3_nested_weights.tar` (+.sha256) | 6.76 GB | DA3 weights |
| `…/da3_src.tar.zst` / `da3_deps.tar.zst` | 0.31 MB / 6 KB | DA3 source; deps tar is tiny (6 KB, verify it is a wheel list, not wheels) |
| `…/k1_stage2_bundle.tar` | 6.96 GB | Stage-2 data |
| `…/e05_v2_all_verified.jsonl` | 24.1 MB | |
| `…/hab_multifov_train.tar.zst` | 250.9 MB | |
| `…/stage1b_mask_targets.tar.zst` | 3.69 MB | |
| `…/arm_c_v5_ckpt_best.pt` / `qmg_ab640_best_ckpt.pt` | 551 MB / 179 MB | Arm C and QMG checkpoints |
| `…/spatial_v2_code_v11.tar.zst` (S2) / `spatial_v2_code_s3_v11.tar.zst` (S3) | 342 KB / 426 KB | latest (22:59Z 11-29), plus `.prev_*` copies |
| `spatial_v2/dyn4d_inputs_v1/` (shard00 640 MB, shard01 1.96 GB) and `dyn4d_teachers_v1/shard00,01/` | 2.42 GiB + teachers | |
| `spatial_v2/s2_v11_smoke20/consolidated_bundle/model_consolidated.safetensors` | 43.28 GB | Stage-2 smoke bundle (Qwen weights inside) |
| `spatial_v2/s3_v11_smoke10/`, `spatial_v2/stage3_eval_v1/{geom,manifests,media}`, `spatial_v2/eval7/*` (B0 and B1/m544 eval receipts) | small–medium | |
| `vla_libero/code/vla_libero_s2_code_v1.tar.zst` (+.sha256, 7 `.prev_*`) | 94 KB | latest 01:24Z 11-30 |
| `vla_libero/B0_spd5_s0_s17_k10_j176727/` (pytorch_model.pt 19.16 GB), `B0_…k1_j176687`, `B1_…k10_j176717`, `B1_…k1_j176685` | 19.2 GB each (B0 k10 listed) | completed LIBERO baselines |
| `vla_libero/spatial_v2/s4_vla2_smoke20_r5/vla_consolidated_bundle/model_consolidated.safetensors` | 43.33 GB | Stage-4a smoke VLA bundle; `evalonly_s4_vla2_smoke20_r5_ms4/` also present |
| `nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst` / `v4_fsdp2` | 134 KB / 183 KB | v4 is latest (14:38Z 11-30) |
| `nav_e2e_vla/datasets/r2rce_train_10pct_s0.tar.zst` / `r2rce_wall_recovery_v3.tar.zst` | 914.8 MB / 167.2 MB | R2R-CE train data |
| `nav_e2e_vla/eval_assets/nav_habitat024_env.tar.zst` | 536.0 MB | Habitat 0.2.4 py3.9 conda env, relocatable |
| `…/nav_mesa_llvmpipe_26.3.1.tar.zst` | 78.1 MB | Mesa |
| `…/r2rce_val_unseen_eval_assets.tar.zst` / `r2rce_train_cal_dev_eval_assets.tar.zst` | 675.6 MB / 437.5 MB | |
| `nav_e2e_vla/nav_e2e_N0_10pct_s17_k2500/` and `…N1_10pct_s17_k2500/` | final_bundle 18.84 GB each (`policy_weights.safetensors`, tokenizer, lm_config), plus `metrics.jsonl` 628 KB, `TRAIN_COMPLETE` | **completed N0 and N1 bundles are intact** (N0 11-30 04:15Z, N1 08:08Z) |
| `nav_e2e_vla/nav_e2e_N0_10pct_s17_k20_j177192/` | smoke bundle | |
| `nav_e2e_vla/eval/evalhab_{N0,N1}_k2500_val_unseen_600_s0/`, smoke dirs | small | |
| `ae/` (point4d 5.8 GB, any4d 7.7 GB, moge 1.26 GB, b7 evac tar 11.2 GB, c346 shards 3.36 GB x4, 44.8 GiB total), `a15_stage/`, `orchard_data_20261103/`, `orchard_next/`, `orchard_live_logs/`, plus ~45 numeric-id prefixes | | older assets, not part of the 8 job types |
| **Not present:** `orchard_runtime/`, `models/`, `envs/`, `weights/`, `checkpoints/`, `eval_bench/`, any `e_sv`/`e_lb` tar, any raw `Qwen3.5-9B` snapshot, any `m544` weights, any LIBERO dataset/source tar, `gcloud` config | | |

## Table 3: recovery options (user decision)

**Option A: restore to `/project/community` (or a new persistent dir), rebuild on Orchard.** Zero Trinity NFS I/O.
1. `gcloud` config (7.6 MB; or 91 MB with SDK): one throttled copy from `/scratch/jjyeung/gcloud_cfg_orchard/` to `$P/gcloud/` (`rsync --bwlimit=4000`, ≈2 s at the 4 MB/s write cap; sub-1 MB essentials: `credentials.db`, `active_config`, `configurations/`). Alternative: re-auth on Orchard.
2. `e_sv`: uv venv py3.10 plus pinned pip install from the `cu124` index (torch 2.6.0, transformers 5.3.0, safetensors 0.8.0, timm 1.0.30, av 12.3.0, peft 0.21.2, numpy 1.26.4, einops 0.8.2, omegaconf 2.4.0, deepspeed and flash-linear-attention as imported by the launchers). **Exact freeze is lost**: derive the pin list from the import preflights in `receipt_vla_eval_env_and_nav_meta.md` plus the launcher imports, then re-freeze. Build time about 15 min on the login node (CPU only). Risk: transformers 5.3.0 versus 5.12.1 behaves differently (`fix_tf53_and_resmoke` brief), so pin 5.3.0.
3. `e_lb`: uv venv py3.10, torch 2.6.0+cpu from the cpu index, mujoco 3.2.3, robosuite 1.4.0, bddl, numpy 1.24.4, scipy 1.15.3, h5py 3.16.0, imageio 2.38.0, opencv 4.8.1, websockets 16.1.1, msgpack 1.2.4, plus LIBERO-master and LIBERO-plus-main from GitHub.
4. `Qwen3.5-9B` revision `c2022362…`: `hf download Qwen/Qwen3.5-9B --revision c202236235762e1c871ad0ccb60c8ee5ba337b9a` on Orchard into persistent `cache/hf` (≈19 GB, no Trinity traffic). Fallback: the Stage-2 smoke bundle on GCS contains the weights.
5. DA3: nothing to restore; launchers pull `da3_*` from GCS to `/tmp`.
6. `m544`: not restorable (see the checklist). Not needed with clean B0.
7. LIBERO data: `hf download IPEC-COMMUNITY/libero_spatial_no_noops_1.0.0_lerobot` (pinned revision from `setup_stack.sh`) plus the three other suites; rebuild subsets with `make_spec.py`/`build_subset.py`; regenerate `plus_camera_ids.json` with `prep_checks.sh pin`; osmesa rebuild or use EGL (`st/gl`).
8. Re-run the `orchard_submit_gcs.sh` dry run (`ORCH_SUBMIT_DRY_RUN=1`) and one Stage-2 smoke.
Cost: ~1–2 h of login-node work, 0 Trinity bytes, ≈40 GB HF pulls. Fragility remains (any later sweep repeats the loss).

**Option B: GCS-self-contained mode.** Only gcloud auth stays on Orchard, in `$HOME` or a new path (<1 MB).
1. On an Orchard compute node build `e_sv`, `e_lb`, and pull Qwen3.5-9B, DA3 (already on GCS), LIBERO data, LIBERO source. Pack each as `*.tar.zst` plus `.sha256`, `gcloud storage cp` to `G/orchard_runtime/{envs,models,libero}/`. Orchard→GCS traffic does not touch Trinity bandwidth. Expected sizes: `e_sv` ~6–10 GB, `e_lb` ~1–2 GB, Qwen ~19 GB, LIBERO data ~10 GB.
2. Patch the launchers (new round copies, per the immutable-round rule): replace `E_SV=$P/…/envs/e_sv` with a staged `/tmp/orch_${SLURM_JOB_ID}/envs/e_sv` (relocatable venv needs `uv venv --relocatable` or a conda-pack-style tar and an interpreter fixup), `B0_HF_DIR` with the `/tmp` extracted snapshot, `GCS_LIBERO_TAR` actually populated, `cp -r $P/gcloud` replaced by a `$HOME/gcloud` or GCS-held copy (a credentials tar in GCS needs a policy ruling; keep it Orchard-side only).
3. Patch `orchard_submit_gcs.sh` to fetch `orchard_runtime` tars after the code tars, with sha256 checks (already the pattern for code). Add `m544` only if the user wants it.
4. Dry-run via `ORCH_SUBMIT_DRY_RUN=1`, then one smoke per job type.
Cost: Option A first (needed to build the tars), then ~1 extra day of launcher patching and audits. After that, a full `/project` loss costs only `gcloud` auth.

**Recommendation:** run Option A steps 1–4 (gcloud, `e_sv`, `e_lb`, Qwen) first, since they restore Stage-2/3/eval/nav at once. Then use the same builds to produce the Option B tars. Stage-4a LIBERO needs steps 7 and the `kit/` rebuild in addition.

## Exact risk / missing-piece checklist

- [ ] `e_sv.freeze.txt` and `e_lb.freeze.txt`: not found anywhere local or on GCS. Exact pins must be reconstructed; the `e_sv`/`e_lb` import lists are in `receipt_vla_eval_env_and_nav_meta.md`. If Orchard `V/envs` survived the sweep, this is moot, but the SAVED_USER_QUESTIONS note says `e_sv`/`e_lb` vanished.
- [ ] `lb.txt`, `kit/*` (stack scripts, subsets, `plus_camera_ids.json`, `vl_*.py`, overlay diff), `osmesa`: Orchard-only, no GCS or Trinity copy. Only a text dump of script bodies is in `probe_out.txt`. Check whether the Stage-4a kit exists anywhere else (a teammate's checkout, `agent_project` backups) before rebuilding. Subset JSONs and the camera-id file are regenerable but must match the originals (identity check in `setup_stack.sh`).
- [ ] m544 weights (`okh7/i_bb09a77d/m.tar`): only on Orchard, not on GCS or HF. Not needed for N0/N1 or clean-B0 stages. Treat as lost unless Orchard recovers it; B1/m544 eval receipts exist on GCS.
- [ ] LIBERO `libero_spatial_d5_s0_lerobot`: `/tmp` copy is gone. The full HF set is public, but `GCS_LIBERO_TAR` in `orchard_vla_libero_s2_launch.sh` points to a nonexistent GCS object.
- [ ] Qwen3.5-9B: public on HF; confirm the pinned revision still downloads.
- [ ] gcloud creds: intact on Trinity at `/scratch/jjyeung/gcloud_cfg_orchard` (`active_config=default`, `credentials.db` 11-29), but the token files are refreshed from the active account; a new Orchard credential should be provisioned via the user, not copied if policy forbids it.
- [ ] `da3_deps.tar.zst` is 6 KB, so DA3 python deps are installed from the network or come from `e_sv`; confirm before relying on offline mode.
- [ ] Not inspected: `orchard/` repo dir and `agent_project` ledgers for older env builds. Not attempted: Orchard SSH (paused).
