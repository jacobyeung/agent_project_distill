# Receipt: Orchard restore kit draft (read-only, 2026-11-30)

**Verdict:** draft complete; `bash -n rebuild_orchard_envs.sh` **PASS**, and all 6 embedded Python heredocs compile. Nothing was run against Orchard, GCS or HF. No Orchard SSH, no upload or download, no repo edits, no Git, no deletion, no GPU.

Draft dir: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/orchard_restore_draft/`
- `e_sv_requirements.txt`, `e_lb_requirements.txt` (each line tagged VERIFIED or INFERRED)
- `rebuild_orchard_envs.sh` (phases `uv env_sv env_lb qwen libero_src libero_data kit_pins verify pack`; requires `ORCH_ROOT`; idempotent via `st/<phase>`; `pack` uploads only with `PACK_TO_GCS=1`)
- `kit_subsets/d5_s0.json` (byte-exact recovered kit file)
- `recovered_kit/{vl_env.sh,stage.sh,train_arm.sh,eval_ckpt.sh,eval_plan.sh}` (reference copies of the old kit, lifted from earlier run transcripts, not installed by the script)

## 1. Verified pins (2026-11-29 probe, `probe_out.txt` lines 94-159)
| | `e_sv` | `e_lb` |
|---|---|---|
| python | 3.10.22 (uv standalone) | 3.10.22 |
| torch | 2.6.0+cu124 (CUDA 12.4) | 2.6.0+cpu |
| transformers / safetensors / timm / peft / av | 5.3.0 / 0.8.0 / 1.0.30 / 0.21.2 / 12.3.0 | absent |
| accelerate / omegaconf / einops | 1.5.2 / 2.4.0 / 0.8.2 | absent / 2.4.0 / 0.8.2 |
| numpy / scipy / pillow / imageio | 1.26.4 / 1.15.3 / 12.3.0 / 2.38.0 | 1.24.4 / 1.15.3 / 12.3.0 / 2.38.0 |
| cv2 | 4.11.0 | 4.8.1 |
| mujoco / robosuite / h5py / gym / PyOpenGL | absent | 3.2.3 / 1.4.0 / 3.16.0 / 0.25.2 / 3.1.7 |
| bddl / easydict | absent | present, version printed `?` |
| websockets / msgpack | n/a | 16.1.1 / 1.2.4 (`fetch_wheels.sh`) |
| matplotlib | n/a | 3.5.3 (nspkg `.pth`) |

Other recorded pins: Qwen3.5-9B `c202236235762e1c871ad0ccb60c8ee5ba337b9a`; `IPEC-COMMUNITY/libero_spatial_no_noops_1.0.0_lerobot@bf14d6258218d12c2e3c1a3b9922e163cdf6455d` (from `d5_s0.json`); uv 0.13.3; starVLA commit `985c2238627481f25476fbee478083812dd82a21` (not rebuilt: the Spatial-V2 launcher reads LeRobot data with its own `libero_contact_dataset.py`).
Source tarball sha256 (2026-11-11): LIBERO `12971510…b4a0`, LIBERO-plus `e2f2915f…d295dd`, starVLA `23c03362…659110`. Both LIBERO downloads come from branch HEADs (`refs/heads/master`, `refs/heads/main`), so the script warns if the tarball shas differ and keeps going.

## 2. Imports cross-checked
Third-party roots found by AST scan of `spatial_v2/`, `work_vla_libero_s2/`, `work_nav_e2e_vla/` (repo_distill_push):
`torch transformers safetensors numpy PIL cv2 av decord(opt) deepspeed(opt-in) addict liger_kernel(opt) triton pandas psutil pyarrow h5py libero robosuite scipy tokenizers pytest`, plus first-party `depth_anything_3`, `navrun`. The DA3 source copy at `/scratch/jjyeung/geo_bakeoff_kit/assets/da3-src/` adds `huggingface_hub omegaconf einops imageio tqdm torchvision matplotlib` (the rest are lazy/export-only).
- Every root maps to a line in one of the two requirements files, or to a guarded optional import, except `habitat_sim`/`numba` (nav eval only, runs in the Habitat env, not `e_sv`) and `navrun` (shipped in the nav tar).
- `flash-linear-attention` and `causal-conv1d` are deliberately absent: the kit filters the "fast path is not available" warning, and `spatial_v2/fast_deltanet.py` uses triton 3.2.0 from torch 2.6.0.
- The `verify` phase asserts every VERIFIED version, imports every INFERRED package, imports `libero.libero` + `OffScreenRenderEnv` for both trees, and imports `depth_anything_3.api` when `DA3_SRC_DIR` is set.

## 3. Byte-for-byte recoverability
| artifact | status |
|---|---|
| `kit/subsets/d5_s0.json` | **Recovered byte-for-byte** (1,744 B, sha256 `3159848f37d19bc0dab303dd39aaa4af602ffc37050f6d1529041f0238a86cd9`). Source: Read result in `runs/run_vla_where_cache_r3/transcript.jsonl` of `/project/.../kit/subsets/d5_s0.json`. Fields: `demos_per_task=5, seed=0, 50 episodes (6, 14, 29, …), frames=6281`, `source=…@bf14d625…`. The script installs it, checks the sha, and checks all 50 episodes and the 6,281-frame sum against the downloaded `episodes.jsonl`. `make_spec.py` is lost, so it is not regenerated. |
| `kit/plus_camera_ids.json` | **sha256 known** (`9be97c3a012f04e24cf0f67f664d957ba16eadddf1c2d7c635c8e5ae0705f658`, 13,860 B, from the ms4 smoke receipt). The file body is not saved anywhere local. The script rebuilds it from LIBERO-plus `task_classification.json` using the eval's own rule (`id-1` where category is `Camera Viewpoints`), the recorded `source_tarballs` string, `indent=1`, and tries 4 variants (file order or sorted, with or without trailing newline) against the recorded sha. Byte-identical needs (a) the `main` HEAD still having `task_classification.json` sha256 `faa87cce3e3ba434da01df7c77523a391b5f2912e4774330b0aa1be5f6a999e6` and (b) my guess of the serializer matching. If only (a) holds, the script installs a semantically identical file (counts 376/396/408/419 asserted) and prints WARN. If (a) fails, it aborts. **Not proven byte-identical until run.** |
| `d1_s0`, `d50_s0`, other-suite subsets | Not recovered (never read in logs). Not needed by the current eval or `SUBSET=d5_s0` launches. |
| Other 3 LeRobot suites | Original revisions lost; script pulls `main`, records the resolved sha in `<dir>.REVISION`. |
| `e_sv.freeze.txt` / `e_lb.freeze.txt` | Lost. Unprinted packages are INFERRED (see tags): `deepspeed`, `pandas`, `psutil`, `addict`, `tqdm`, `torchvision==0.21.0+cu124` (torch 2.6.0 pair), `pyarrow==14.0.1` (from `e_tool` pin), `opencv-python-headless==4.11.0.86` and `opencv-python==4.8.1.78` (patch levels), `bddl==1.0.1`, `easydict==1.9` (LIBERO pins). |

## 4. Open risks
1. `uv pip install` of `torch==2.6.0+cu124` with `--index-strategy unsafe-best-match` mirrors the original `setup_stack.sh` flags, but the original `e_sv` used `python -m venv` + pip; a pip-resolver difference could shift transitive versions. `verify` catches any VERIFIED-pin drift.
2. Venvs are absolute-path and `uv` python lives in `$ORCH_ROOT/py`; `pack` bundles `py/` but the tar must be extracted to the same absolute path.
3. The LIBERO `config.yaml` is written from my reading of the kit's argument order (`assets, bddl_files, benchmark_root, datasets, init_states`); the `verify` LIBERO import test confirms it loads.
4. `kit/shims`, `osmesa`, `st/gl`, `vl_*.py`, `prep_checks.sh`, `make_spec.py` bodies are not restored. The 11-29 launcher falls back to EGL when `st/gl` is absent and tolerates a missing `kit/shims` via `EVAL_KIT_SHIMS=0`.
5. DA3 optional deps (open3d, pycolmap, gsplat, xformers, …) are not installed; `depth_anything_3.api` itself needs none, but the `verify` DA3 step is skipped unless `DA3_SRC_DIR` is set.
6. `starVLA` is not restored (only needed for the old kit training path).
