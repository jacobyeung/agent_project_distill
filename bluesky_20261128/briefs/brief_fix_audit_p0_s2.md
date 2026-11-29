# Lane: `spatial_v2_v11/fix_audit_p0_s2` — Remediate All Stage-2 P0 & Critical P1 Findings from Astra-6.2 Audit

## Source Audit
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit_spatial_v2_v11_codex.md` in full first.
You are fixing ALL Stage-2 P0s and critical Stage-2 P1s in `/scratch/jjyeung/orch_home_distill/spatial_v2/` so the `4x H100` Orchard Stage-2 20-step smoke and 1,000-step candidate run are 100% bug-free, leak-free, path-verified, and fail-closed.

## Scope (ONLY `spatial_v2/` — do NOT edit `work_nav_e2e_vla/` or `work_vla_libero_s2/`)

## Exact Required Fixes
1. **P0 #1 — Fail-closed `forward_unified` gold-leak boundary (`stage2_model.py:2589–2601,3905,4050`):**
   - Change `forward_unified` default from `allow_full_prompt_slots: bool = True` to `allow_full_prompt_slots: bool = False`.
   - Require an explicit `prompt_mask` or `labels` when `allow_full_prompt_slots=False`; only allow `allow_full_prompt_slots=True` as an explicit caller opt-in for verified prompt-only inference (e.g., `eval_spatial_v2_libero.py` / `spatial_v2_nav_bridge.py` / prompt-only `generate` where no gold tokens exist — check all internal callers inside `spatial_v2/` so no legitimate prompt-only caller breaks!).
   - Add a unit test in `tests/test_spatial_v2_v1.py` verifying: (a) calling `forward_unified` without `labels`/`prompt_mask` raises `ValueError` by default, and (b) mutating gold tokens in `[prompt | gold]` with `labels` or `prompt_mask` produces exact `0.0` change in L0/L8/predicted QMG/ordinary slots/relational slots!
2. **P0 #2 — Zero-feature inactive `qmg_sup_out` sentinel (`stage2_data.py:1370–1384`, `stage2_model.py:2901–2915`):**
   - Keep the attention mask sentinel (`pos 0 = True`) so softmax never NaNs, BUT explicitly multiply the inactive query embeddings by `qmg_valid.to(emb.dtype).view(B, 1, 1)` (or zero out inactive target embeddings before QMG cross-attention) so inactive targets feed literal **0.0** features instead of real pad-token embeddings!
   - Add a unit test mutating `pad_token_id` on inactive `qmg_valid=False` rows and asserting `0.0` diff in QMG auxiliary output, slots, and loss!
3. **P0 #4 & DA3 teacher file path (`stage1a_model.py:369–376`, `arm_c_loader.py:35–46,163–173`, `train_stage2.py:1081–1085`):**
   - Make `DA3GiantTeacher` (`stage1a_model.py`) resolve a directory containing `model.safetensors` cleanly to `Path(ckpt_path) / "model.safetensors"` (as defense-in-depth) AND also make `orchard_stage2_launch.sh` pass the exact `model.safetensors` file path directly to `--da3-ckpt`!
4. **P1 — Grounder-only QMG warm-start & complete v5 head verification (`stage2_model.py:1223–1244,2093–2096,2383–2458`, `arm_c_loader.py:611–630`, `train_stage2.py:1120`):**
   - Add `--qmg-grounder-only` (default `True` when `--freeze-qwen-vision` is passed, or explicit bool flag in `train_stage2.py` / `load_qmg_checkpoint(..., load_vision_lora=False)`): when enabled, load ONLY `micro_grounder` weights from `--qmg-ckpt` and **NEVER overwrite `vision_lora` `B=0` weights**!
   - Fix the attribute typo in `train_stage2.py:1120` (`qmg_load_info` -> `qmg_load_manifest`).
   - In `arm_c_loader.py` / `stage2_model.py`: verify complete `Stage-1B-Geom v5` trunk + native depth head + native pose head key coverage when `--arm-c-ckpt` is passed (fail closed if a v5 checkpoint has unexpected missing/deferred native depth or pose keys!).
   - At step 0 in `train_stage2.py`, log & assert:
     - When `--freeze-qwen-vision` is set: `base_vision_trainable_params == 0` AND max `abs` norm of all `vision_lora` `B` matrices `== 0.0`!
     - Compute and store a deterministic SHA-256 fingerprint of frozen base Qwen ViT + merger tensors at step 0, and re-verify at training end / export that it is **100% bit-identical** (zero drift)!
5. **P1 — Legacy `zhi_loss_weight` parity (`config.py`, `stage2_model.py:1660–1661`, `train_stage2.py`):**
   - Set base/legacy default `zhi_loss_weight: float = 0.0` so flags-off truly preserves legacy training loss; set `zhi_loss_weight = 0.30` in `--preset spatial_v2_v1` (and allow explicit `--zhi-loss-weight` CLI override).
6. **P1 — Antialiased resize parity + Dyn4D frame alignment + stream receipts (`stage2_data.py`):**
   - Add `antialias=True` to bilinear tensor resizes in `HabMultiFovStage2Dataset` and `Dyn4DStage2Dataset` (`stage2_data.py:1402–1404,2760–2761,3027–3031`).
   - In `Dyn4DStage2Dataset` (`stage2_data.py:3019–3026`): refuse/fail-closed if an item has fewer RGB frames than requested teacher frames (do NOT silently repeat the last RGB frame!). Also inspect actual `dyn4d` shard layout on GCS/2-28 if needed so valid clips never trip false positives.
   - Log clear startup join receipts in `train_stage2.py` (actual K1 capture count, E05 matched count, active QMG masklet hits, Hab clip count, Dyn4D clip count).
7. **P0 #3 + P0 #4 + Part B — Harden `spatial_v2/orchard_stage2_launch.sh` against REAL archive layouts & Astra-6.2 Part B recipe:**
   - **Inspect real archive layouts FIRST** (via single batched SSH to `trinity-2-28.ib` and `gcloud_orchard.sh storage ls`):
     - Check `tar -tf /scratch/jjyeung/stage2_gcs_pack/k1_stage2_bundle.tar | head -n 40` (and check where manifest, exclusions, frames, gt live inside it!)
     - Check `tar -tf /scratch/jjyeung/stage2_gcs_pack/stage1b_mask_targets.tar.zst | head -n 20` (with `zstd -dc | tar -tf -`)
     - Check `zstd -dc /scratch/jjyeung/stage2_gcs_pack/hab_multifov_train.tar.zst | tar -tf - | head -n 20`
     - Check `zstd -dc /scratch/jjyeung/stage2_gcs_pack/da3_src.tar.zst | tar -tf - | head -n 20`
     - Check `zstd -dc /scratch/jjyeung/stage2_gcs_pack/da3_deps.tar.zst | tar -tf - | head -n 20`
     - Check `ls -la /scratch/jjyeung/geo_bakeoff_kit/assets/da3/` (find exact `model.safetensors` path inside `da3_nested_weights.tar`!)
     - Check `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1/` via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage ls -r gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1/ | head -n 30`
   - **Hard-pin pre-VLA `B0` snapshot** (`/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a`), copy to `/tmp` with `cp -L`, and **COMPLETELY REMOVE any `m544` fallback** (fail closed if B0 missing!).
   - **Pin `CODE_ROOT` independently of Slurm `$0` spool path:** Stage `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst` into `/tmp/.../code` (unless caller explicitly passes `CODE_ROOT` pointing to an existing directory containing `spatial_v2/train_stage2.py`).
   - **Use `"$E_SV/bin/python" -m torch.distributed.run --standalone --nproc_per_node=4 -m spatial_v2.train_stage2`** (never bare `torchrun` from `$PATH`!).
   - **Stage BOTH `da3_src.tar.zst` AND `da3_deps.tar.zst` (`addict`)** onto `PYTHONPATH` and run an upfront Python import preflight (`torch`, `transformers`, `depth_anything_3`, `addict`, `spatial_v2.train_stage2`) BEFORE downloading heavy datasets!
   - **Pin SHA-256 of `arm_c_v5_ckpt_best.pt`** (`b79d4eee8f88b083a18fc5a1a66410d41560c6cf7c355631a07a09a21e221c7f`) and `qmg_ab640_best_ckpt.pt` (`4cf2282b505ae6b6ed565000eb4ed128e0fd129ec9943a28ad7a1b4abb106182`).
   - **Wire exact Astra-6.2 Part B defaults:**
     - `STEPS="${STEPS:-1000}"` (override `STEPS=20` for smoke!)
     - `--preset spatial_v2_v1 --frontend arm_c_native --sharding fsdp2`
     - `--init-ckpt "$B0_TMP" --tokenizer-path "$B0_TMP"`
     - `--freeze-qwen-vision --vision-lora-rank 16`
     - `--arm-c-ckpt "$V5_CKPT" --arm-c-trunk-mode last4 --arm-c-attention-mode bidirectional`
     - `--da3-ckpt "$DA3_SAFETENSORS"`
     - `--qmg-ckpt "$QMG_CKPT" --qmg-grounder-only`
     - `--fast-deltanet-backend solve_triangular`
     - `--batch-size 1 --grad-accum 4 --seed 17 --num-views 16 --grid-h 20 --grid-w 20 --seq-len 512`
     - `--lm-lr 2e-6 --frontend-lr 1e-5 --head-lr 1e-4 --warmup-steps 50 --max-grad-norm 1.0 --weight-decay 0.01`
     - `--hab-multifov-dir "$HAB_DIR" --hab-mix-prob 0.20 --dyn4d-dir "$DYN_DIR" --dyn4d-mix-prob 0.15`
     - `--whole-vis-mask-prob 0.25 --slot-gate-init 0.25 --qmg-loss-weight 0.50 --zhi-loss-weight 0.30 --vla-head-mode none`
     - `--random-subsample --save-every 0 --skip-final-save`
     - NO `--use-gauge-twins` by default (`USE_GAUGE_TWINS="${USE_GAUGE_TWINS:-0}"`), plus allow forwarding extra trailing args (`"$@"`).
   - **Check `/tmp` free space >= 300 GiB**, run an isolated offline cold-reload verification subprocess (`HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1`) checking consolidated bundle weights, tokenizer, 72 FP32 GDN tensors, and pre/post-reload parity, and **REMOVE `|| true` from GCS uploads** so any failed upload/digest verification fails the Slurm job with nonzero exit code!
8. **Sync & Verify 100% CPU Pytest PASS:**
   - Sync ONLY modified `spatial_v2/` files from `trinity-2-18` to `trinity-2-28.ib` via `.ib` tar pipe.
   - Run FULL `spatial_v2/tests/` CPU pytest on `trinity-2-28.ib` (`CUDA_VISIBLE_DEVICES=""`) using `/scratch/jjyeung/envs/p1cpu/bin/python -m pytest -q /scratch/jjyeung/orch_home_distill/spatial_v2/tests/`.
   - Run `bash -n /scratch/jjyeung/orch_home_distill/spatial_v2/orchard_stage2_launch.sh`.
   - Report back in <= 15 lines with exact files modified, verified archive path mappings, pytest count (`XX passed / 0 failed`), and `bash -n` status.

## Hard Constraints
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands (orchestrator owns Git).
- NEVER touch `work_nav_e2e_vla/` or `work_vla_libero_s2/`.
- NEVER touch GPUs on `trinity-2-28` (`CUDA_VISIBLE_DEVICES=""`).
