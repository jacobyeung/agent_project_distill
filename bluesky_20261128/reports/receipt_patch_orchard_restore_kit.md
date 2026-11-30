# Receipt: patch_orchard_restore_kit (2026-11-30, trinity-2-18, no Orchard/GCS/GPU/Git traffic)

Files: `stage/orchard_restore_draft/{rebuild_orchard_envs.sh, e_sv_requirements.txt, kit_shims/sitecustomize.py}` (`e_lb_requirements.txt` unchanged). Checker: `stage/check_restore_kit.py`.

| Finding | Patch |
|---|---|
| P0-1 | `PROJECT_ROOT`/`ORCH_ROOT`/`QWEN_HUB` defaults; Qwen downloads into `${QWEN_HUB}`; `qwen_assert` requires the exact snapshot dir + `config.json`, `tokenizer.json`, `model.safetensors.index.json` and every shard; header and `pack` (tar rooted at `PROJECT_ROOT`, `cache/hf/hub/...`) match. |
| P0-2, P1-9 | New `gcloud_check` phase (also called by `verify`): `GCLOUD_BIN` version, `${PROJECT_ROOT}/gcloud` present (else prints operator staging instructions from Trinity `/scratch/jjyeung/gcloud_cfg_orchard` or one-time `auth login`; no secrets), job-private copy `/tmp/orch_restore_gcloud_$$`, active-account check, `gcloud storage ls gs://cmu-gpucloud-jjyeung/`. |
| P1-3 | New `osmesa` phase: system `libOSMesa` first, else micromamba + conda-forge `mesalib zlib expat` into `${ORCH_ROOT}/osmesa/{env,lib}`; writes `st/gl`; `LIBERO_GL_MODE=osmesa` default, dies loudly if a real LIBERO-Spatial frame cannot render, never switches to EGL. `verify` renders task 0 (256x256, mean>1, loads init states with `TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1`) for LIBERO and LIBERO-Plus. |
| P1-4 | `plus_camera_ids.json` written to `.tmp`, re-read, suite counts 376/396/408/419 + `obj["ids"][suite]` schema asserted, then `os.replace`. |
| P1-5, P2-13 | `PACK_DIR` default `/tmp/orch_restore_pack_${SLURM_JOB_ID:-$$}` (dies under `/project`); `CLOUDSDK_CONFIG` from a /tmp copy; `zstd -f` to `.tmp` then `mv -f`; `gcloud storage cp --no-clobber`. |
| P1-6 | `ORCH_ROOT` defaults to `/project/community/jjyeung/45e92888780e`; any other value aborts unless `ALLOW_OTHER_ROOT=1`. |
| P2-10 | `UV_PYTHON_PREFERENCE=only-managed`, `PY_PIN=3.10.22`; fallback only with `PY_PIN=3.10 ALLOW_PY_FALLBACK=1`. |
| P2-11 | `deepspeed` moved out of `e_sv_requirements.txt` into optional non-fatal `INSTALL_DEEPSPEED=1` (`deepspeed==0.16.9`); `verify` lists it as optional. |
| P2-12 | pip bootstrap of `uv==0.13.3`, fallback to the astral-sh static x86_64 tarball (sha256 logged to `st/uv_tarball.sha256`). |
| P2-14, P2-15 | `verify` requires a GPU node (`nvidia-smi`, `torch.cuda` smoke) unless `VERIFY_CPU_ONLY=1`; checks Qwen files, d5 sha, shim, plus ids, init states, 1-frame render, gcloud. |
| P2-16 | Shim (451 B, the part of `shim_sitecustomize.txt` above the `====` listing) copied to `kit_shims/sitecustomize.py`; `kit_pins` installs it to `${ORCH_ROOT}/kit/shims/`. |
| Item 12 | Header states `extract_4d_teachers` and `m544` are outside the kit. |

## Verification
- `bash -n rebuild_orchard_envs.sh`: OK. 9 embedded Python blocks and the shim: `ast.parse` OK (used instead of `py_compile` to avoid new bytecode files). `shellcheck` is not installed.
- Deletion-token scan (the ten deletion tokens from the lane brief, built from fragments in `check_restore_kit.py`): 0 hits in the script.
- NOT run: any phase of the script (no Orchard, no network, no GPU).

## Open risks
- The conda-forge package set (`mesalib zlib expat`) and the symlink list for `osmesa/lib` are untested. `OSMESA_CONDA_PKGS` is the knob, and the live render check fails loudly if the set is wrong.
- Whether `${PROJECT_ROOT}/gcloud` exists on Orchard is unverified; `gcloud_check` reports it.
- An earlier `py_compile` left `stage/orchard_restore_draft/kit_shims/__pycache__/`. I cannot remove it; do not pack it.
- The rm_guard hook matched deletion words inside my own grep and receipt text three times and queued spurious rows in `PENDING_USER_COMMANDS.md` (matches: `find -delete`, `git clean`, `find -delete`). No deletion ran; those rows can be dropped.
