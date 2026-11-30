# Audit: Orchard restore kit vs. the 8 Orchard launchers (read-only, 2026-11-30)

**Verdict: NEEDS_PATCH.** The two env paths (`e_sv`, `e_lb`) and the LIBERO tree layout match the launchers, but the kit puts the Qwen3.5-9B snapshot one directory too deep and does not restore the gcloud config, so Stage-2, `train_nav` (default `ARM=N0`) and every `orchard_submit_gcs.sh` submission would fail at start.

Scope: `stage/orchard_restore_draft/{rebuild_orchard_envs.sh,e_sv_requirements.txt,e_lb_requirements.txt,kit_subsets/,recovered_kit/}` against `repo_distill_push/spatial_v2/orchard_{submit_gcs,stage2_launch,stage3_launch,eval_qa_launch,extract_4d_teachers}.sh`, `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh`, `work_nav_e2e_vla/orchard_{train_nav_vla,nav_s2_launch,eval_nav_launch}.sh`. No Orchard SSH, no GCS/HF traffic, no edits, no Git, no deletion. Abbreviations: `P=/project/community/jjyeung`, `V=$ORCH_ROOT` (intended `$P/45e92888780e`), `R=rebuild_orchard_envs.sh`.

## 1. Path & env-var compatibility matrix

Columns give the path each launcher reads by default. Rebuild output: ✅ = the kit writes exactly that path (with `ORCH_ROOT=$P/45e92888780e`), ❌ = the kit writes nothing there or writes a different path, — = the launcher does not read it.

| Launcher | gcloud cfg `$P/gcloud` | `e_sv` `$P/45e9…/envs/e_sv` | `e_lb` `$P/45e9…/envs/e_lb` | Qwen `$P/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c2022362…` | LIBERO tree under `V` |
|---|---|---|---|---|---|
| `orchard_submit_gcs.sh` (wrapper) | **reads, hard** `:67` (`cp -r` under `set -e`) ❌ | — | — | — | — |
| `stage2` | fallback `:189-192` ❌ | `:99-100` ✅ | — | **required** `:101`, FATAL `:356-358` ❌ (kit writes `V/cache/hf/hub/…`) | — |
| `stage3` | fallback `:140-143` ❌ | `:76-77` ✅ | — | tokenizer fallback only `:311-321` (when the Stage-2 bundle lacks `tokenizer/`) ❌ | — |
| `eval_qa` | fallback `:126-129` ❌ | `:61-62` ✅ | — | no default; `HF_BASELINE_DIR` user-supplied `:203,:382-385` (hub layout parsed: kit layout OK, root must be passed explicitly) | — |
| `extract_4d_teachers` | none: ambient `gcloud` auth (`:111-151`) | **not used**: `PYTHON_BIN=/scratch/jjyeung/envs/p1cpu/bin/python3` `:30`, `REPO_ROOT=/scratch/jjyeung/orch_home_distill` `:29` (Trinity paths) ❌ | — | — | — |
| `vla_libero_s2` | fallback `:141-144` ❌ | `:94-96` ✅ | `:97-100` ✅ | — (Qwen comes inside the sealed bundle; `TOKENIZER_PATH` optional `:325,:538`) | see LIBERO table ✅/❌ |
| `train_nav` | fallback `:136-139` ❌ | `ENV_BIN` `:217-221` ✅ | — | **required for N0 (default `:42`) and N1** `:355,:365-372` ❌; N1 also needs `M544_TAR=$P/okh7/i_bb09a77d/m.tar` `:356` ❌ (not restorable, no GCS copy) | — |
| `nav_s2` | fallback `:122-125` ❌ | `ENV_BIN` `:206-213` ✅ (silently falls back to `command -v python3` `:211-213` if missing) | — | — | — |
| `eval_nav` | fallback `:190-193` ❌ | `ENV_BIN` `:797-799` ✅ | — | — (Habitat env + assets from GCS `:351-357`) | — |

"Fallback" = used when `CLOUDSDK_CONFIG` is not already a `/tmp/*` dir. Through `orchard_submit_gcs.sh`, the wrapper dies at `:67` first, so the launcher never runs.

### Stage-4a LIBERO detail (`work_vla_libero_s2/orchard_vla_libero_s2_launch.sh`, `ORCHARD_LIBERO_ROOT=ORCHARD_PROJECT=$P/45e92888780e` `:94,:103`)

| Path the launcher reads | Launcher line | Kit writes | Match |
|---|---|---|---|
| `V/src/LIBERO-master` | `:381-383` | `R:95` (codeload top dir `LIBERO-master/`, checked `R:97`) | ✅ |
| `V/src/LIBERO-plus-main` | `:384-386` | `R:96` (`LIBERO-plus-main/`), assets symlink to master `R:99` | ✅ |
| `V/cfg/libero/config.yaml`, `V/cfg/plus/config.yaml` | `:438-441` (needs `bddl_files:` + `init_states:` `:433`) | `R:101-110` (all 5 keys) | ✅ |
| `V/data/lerobot/libero_spatial_no_noops_1.0.0_lerobot/{data,videos}` | `:361-364`, globs `:394,:408` | `R:118-131` (`local_dir`, pinned `bf14d625…`) | ✅ |
| `V/kit/subsets/d5_s0.json` | `:365,:374` | `R:138-139` (sha `3159848f…` re-checked locally: matches) | ✅ |
| `V/kit/plus_camera_ids.json` (reads `obj["ids"][suite]`, `eval_spatial_v2_libero.py:1041-1045`) | `:549-554` | `R:153-182` (semantically equal; byte identity unproven) | ✅ (see P1-4) |
| `V/st/gl` (`MUJOCO_GL` default) | `:266-270`, `:516-519` | **not written**: launcher falls back to `egl`; originals ran `osmesa` (receipts ms1:13,32; ms3:11) | ❌ (P1-3) |
| `V/osmesa/lib` (`LD_LIBRARY_PATH`) | `:302`, `:520` | **not built** | ❌ (P1-3) |
| `V/kit/shims` (`sitecustomize.py`) | `:288-290` (skipped when the dir is absent; `EVAL_KIT_SHIMS=0` not needed) | **not restored**; copy saved at `logs/vla_libero_eval_smoke_ms2/shim_sitecustomize.txt` | ⚠️ (P2-16) |
| `TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1` | `:526` | set by launcher, not needed by kit | ✅ |

## 2. Ranked bugs and mismatches

### P0 (a launch fails at start)
1. **Qwen snapshot sits one directory too deep.** `R:38` sets `HF_HOME=$V/cache/hf` and `R:76-80` downloads into `$V/cache/hf/hub`, giving `$P/45e92888780e/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c2022362…`. Every launcher that reads it expects `$P/cache/hf/hub/…`: `stage2:101` (FATAL `:356-358`), `train_nav:355` (N0/N1 `:365-372`; `cp -L "$BASE_HF_DIR"/*` with a missing dir copies a literal `*` and fails), `stage3:78` (tokenizer fallback `:319`). The old kit confirms the parent location: `recovered_kit/stage.sh:9` `BASE=$V/../cache/hf/hub/…`. `pack` (`R:260`) inherits the same wrong root. **Fix:** add `QWEN_HUB="${QWEN_HUB:-$(dirname "$V")/cache/hf/hub}"`, pass it as `cache_dir` in `p_qwen`, assert the final path equals the launchers' `B0_HF_DIR` string, and pack from `$(dirname "$V")`. (Alternative: `ln -s` the parent path, but a real dir is simpler for `cp -L`.) The header claim "Writes ONLY under $ORCH_ROOT" (`R:4`) must change to match.
2. **gcloud config `$P/gcloud` is not restored.** `orchard_submit_gcs.sh:67` runs `cp -r /project/community/jjyeung/gcloud/. …` under `set -euo pipefail` (`:62`), so every submission of the 7 wrapped launchers dies before the launcher starts. The 7 launchers' own fallbacks (matrix column 1) also FATAL. The kit has no gcloud phase. **Fix:** add a `gcloud` phase, or a checklist line before `uv`, that installs a user-provisioned credential into `$P/gcloud` (inventory: Trinity copy at `/scratch/jjyeung/gcloud_cfg_orchard`, 7.6 MB; copying it needs the user's policy ruling, `orchard_recovery_inventory.md:88`). `verify` should then run `CLOUDSDK_CONFIG=<tmp copy> gcloud storage ls gs://cmu-gpucloud-jjyeung/` against a `/tmp` copy, never against `$P/gcloud` itself.

### P1 (wrong result, silent drift, or a scope gap that blocks a launcher)
3. **Renderer silently changes from OSMesa to EGL.** The kit writes neither `V/st/gl` nor `V/osmesa/` (`R:35` only creates `st/`). The launcher then defaults to `egl` (`libero:266-270, 515-519`). Recorded Orchard LIBERO smokes ran `MUJOCO_GL=osmesa` from `st/gl` (`receipt_orchard_vla_libero_eval_smoke_ms1.md:13,32`; `…ms3.md:11`), and the completed B0/B1 LIBERO baselines ran through `recovered_kit/vl_env.sh:15-16`. A renderer switch changes pixels and can shift success rates against those baselines. `verify` (`R:239-244`) only imports `OffScreenRenderEnv`; it never renders, so it cannot catch this. **Fix:** either build OSMesa into `$V/osmesa` (e.g., conda-forge `mesalib`) and write `osmesa` to `st/gl`, or write `egl` on purpose and rerun the B0 smoke under EGL; in both cases have `verify` render one LIBERO-Spatial frame under the chosen GL.
4. **`plus_camera_ids.json` fallback writes before it asserts.** `R:178` writes the regenerated file and `R:181` asserts afterwards. On a semantic mismatch the phase dies but leaves a wrong `V/kit/plus_camera_ids.json`, and the launcher only checks `-f` (`libero:549-551`). **Fix:** write to `out + ".tmp"`, assert, then `os.replace`.
5. **`pack` uses the wrong gcloud, writes ~40 GB to `/project`, and overwrites GCS objects.** `R:255,265` call bare `gcloud` with no `CLOUDSDK_CONFIG`, so it reads `~/.config/gcloud` on Orchard `/home`, not `$P/gcloud`. The Trinity wrapper `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh:2-4` hardcodes Trinity paths and does not apply on Orchard. `PACK_DIR` defaults to `$V/pack` (`R:25`), roughly 30–40 GB (e_sv, e_lb, Qwen ~19 GB, LIBERO) on the volume that filled up before. `gcloud storage cp` without `--no-clobber` overwrites existing `orchard_runtime/<n>/` objects. **Fix:** copy `$P/gcloud` to `/tmp/…/gcloud_cfg` and export `CLOUDSDK_CONFIG`, default `PACK_DIR` to node-local `/tmp`, and add `--no-clobber`. Orchard→GCS traffic does not touch the Trinity 30 MB/s cap, so no rate flag is needed.
6. **`ORCH_ROOT` has no default and no guard** (`R:18`). All 7 `e_sv` users and `vla_libero_s2` hardcode `$P/45e92888780e` (matrix). Any other value leaves every launcher without its interpreter unless `E_SV`/`E_LB`/`ORCHARD_PROJECT`/`ENV_BIN` are overridden per submission. **Fix:** default to `/project/community/jjyeung/45e92888780e` and die on any other value unless `ALLOW_OTHER_ROOT=1`.
7. **`extract_4d_teachers` (8th launcher) is outside the kit's reach.** Its defaults are Trinity paths (`:29-30`), it does no gcloud staging, it is absent from `orchard_submit_gcs.sh:43-51`, and its Point4D/Any4D/MoGe dependencies are not in `e_sv_requirements.txt`. **Fix:** record it as "not restored", or add an env spec and an `orchard_submit_gcs.sh` entry in a new round.
8. **`train_nav ARM=N1` needs `$P/okh7/i_bb09a77d/m.tar`** (`:356,:375`), which the kit does not restore and which has no GCS copy (`orchard_recovery_inventory.md:57`). N0 and V2 are unaffected once P0-1 is fixed.
9. **The gcloud SDK binary is assumed, not checked.** The launchers and the wrapper need `gcloud` on `PATH` on compute nodes (`eval_qa:227`; wrapper payload `:81,:94`). If Orchard's SDK lived under `/project`, it is gone too. **Fix:** `verify` should run `command -v gcloud && gcloud --version` on a compute node.

### P2 (robustness, idempotency, verification gaps)
10. **The Python patch level is not pinned** (`R:54-55`). `uv python install 3.10` takes whatever 3.10 uv 0.13.3 ships, not necessarily 3.10.22 (`e_sv_requirements.txt:1`), and `uv python find 3.10` can return an active venv, a conda env or the system python. **Fix:** `uv python install 3.10.22` and `UV_PYTHON_PREFERENCE=only-managed uv python find 3.10.22`.
11. **`deepspeed` is an unpinned sdist** (`e_sv_requirements.txt:23`). A build or resolver failure aborts the whole `e_sv` install, yet DeepSpeed is only a legacy opt-in (`train_nav:19`; FSDP2 is the default). **Fix:** pin a torch-2.6-era release, or install it in a separate, non-fatal step.
12. **The `uv` bootstrap needs `python3 -m pip`** (`R:49-50`). On RHEL hosts, `python3` can lack pip or carry an old pip. `--target` already skips the PEP 668 check, so `--break-system-packages` is not needed. **Fix:** add a static `uv` release tarball as a fallback.
13. **`pack` is not idempotent.** `zstd -o` without `-f` refuses an existing file (`R:257`), which contradicts "Idempotent" (`R:3`).
14. **`verify` can fail on a login node.** `MUJOCO_GL=egl` makes robosuite import `OpenGL.EGL`, which needs `libEGL` (`R:239`), and `import deepspeed` (`R:191`) can fail without CUDA. The header (`R:3`) says a login node works. **Fix:** run `verify` on a GPU compute node.
15. **`verify` checks too little.** It does not assert `tokenizer.json` (required by `stage2:363`) or `model.safetensors.index.json` in the Qwen snapshot (`R:82` checks only `config.json`). It does not load LIBERO init states (that would need `TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1`, as at `libero:526`), and it does not check gcloud.
16. **`kit/shims` is not restored.** The launcher skips it when the directory is absent (`libero:288-290`), and robosuite then logs to node-local `/tmp/robosuite.log`, which is harmless. Restore it from `logs/vla_libero_eval_smoke_ms2/shim_sitecustomize.txt` for parity.
17. **Two `e_lb` packages are untested source builds.** `robosuite==1.4.0` pulls in `pynput` → `evdev` (Linux), and `gym==0.25.2` ships only as an sdist; both may need `gcc` or kernel headers on the build node.
18. **Info only:**
    - `OTHER_SUITES` (`R:23`) and `data/hdf5` (`R:35`) are unpinned or empty, and no launcher reads them; only `libero_spatial` is used (`libero:361`).
    - `orchard_submit_gcs.sh:5` says "6 launchers" but lists 7.
    - `recovered_kit/vl_env.sh:2` uses `V=$P/vla_libero`, not `45e92888780e`. This matters only if the old kit scripts are rerun.

## 3. Items checked and found OK
- **No deletion or other unsafe patterns:** the script has no `rm`, `rmdir`, `unlink`, `find -delete` or `curl | bash`. It overwrites in place in these spots only: `ln -sfn` (`R:51,99`), the config `cat >` (`R:103`), `install` of `d5_s0.json` (`R:138`), the `plus_camera_ids` write (`R:176/178`), and the freeze files `>` (`R:63,71`). The only remote overwrite is the GCS upload (P1-5).
- **Install flags:** `uv pip install -p <venv python>` targets a venv, so no `--break-system-packages` is needed. `--index-strategy unsafe-best-match` with the `whl/cu124` and `whl/cpu` extra indexes matches the original recipe. `torch==2.6.0+cu124`, `torchvision==0.21.0+cu124` and `torch==2.6.0+cpu` all exist on those indexes. `transformers==5.3.0` with `torch==2.6.0` is the pair the 11-29 probe printed from the live original `e_sv`, so it is known to work together.
- **Interpreter wiring:** the `torchrun` console script and absolute venv shebangs line up with the `nav_s2:285` and `stage2/3`/`train_nav` `-m torch.distributed.run` calls.
- **`d5_s0.json`:** the local sha256 equals `REC_D5_SHA`. Its `source` ends with `@bf14d625…` (the `R:144` assert holds), and the file has 50 episodes / 6,281 frames.
- **LIBERO data layout:** the LeRobot paths, the subset preflight globs (`data/chunk-*/episode_*.parquet`, `videos/chunk-*/observation.images.image/`) and the two config keys the launcher checks all match.
