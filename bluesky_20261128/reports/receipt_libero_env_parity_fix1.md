# Receipt: libero_env_parity_fix1 (fix the audited defects, prove setup on a throwaway job, resubmit held)

Status (2026-11-30 23:25 ET): **all seven findings confirmed in code; 1, 2, 3, 4, 6, 7 fixed; 5 answered, no change. One further defect (8) was found by the setup probe and fixed. A setup-only probe on `preempt` printed `PARITY_SETUP_OK`. 178215 and 178216 were cancelled. 178265 (B0) and 178266 (B1) are PENDING (JobHeldUser) with code_v3r2. Watchdogs are running.** [V] = verified by command output; [I] = inferred.

## Code and tar
- New code: `stage/libero_env_parity/code_v3/libero_env_parity/` (`code_v1` untouched). Diff: `stage/libero_env_parity/code_v3_vs_v1.diff` (launcher, MANIFEST, submit helper, watchdog, compare.py).
- Submit helper `stage/libero_env_parity/orchard_submit_parity_v3.sh`: the default tar is now v3r2, and a new key `libero_parity_probe` submits CPU-only to `preempt` (16 CPU, 64G, 45 min). Watchdog `stage/libero_env_parity/watch_parity_v3.sh` = `watch_parity.sh` plus an optional status-file suffix argument.
- **Tar in use: `gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/code/libero_parity_code_v3r2.tar.zst`, sha256 `6669e87e4ebb56809f74cb69191c952001aeeb162ae9e87b6524bb9468ff0d05`** [V] (re-downloaded, `sha256sum -c` OK). `libero_parity_code_v3.tar.zst` (`f89db7c1…`) sits beside it; it is superseded because it lacks fix 8. v2 was not touched. Upload used `--no-clobber`.
- Static checks [V]: `bash -n` passes for the launcher, the helper, the watchdog and all submit scripts. All 6 heredoc Python blocks and 3 inline `python3 -c` blocks parse (`ast.parse`). A mock test on Trinity showed three things: the background `timeout` owns its process group, so a group kill reaches a grandchild server and a client; `timeout` returns 124; and the TERM trap fires during `sleep & wait`. No processes were left over.

## Findings (v1 = `code_v1/libero_env_parity/libero_parity_launch.sh`, v3 = the code_v3 copy)
1. **setuptools: confirmed; fixed.** At v1:122-128, `uv venv` is unseeded and the freeze (`e_sv_orig_20261111.freeze.txt`) has no setuptools. The rebuilt `e_sv` has `setuptools 80.9.0` [V, Orchard], and `receipt_orchard_restore_20261130.md:43` records the same fix. Fix at v3:237-238: the launcher appends `setuptools==80.9.0` to the job requirements and the preflight imports `setuptools` and `triton` explicitly (v3:286). In GPU mode, a Triton JIT kernel smoke test runs before the checkpoint download (v3:310-325). Probe [V]: `setuptools 80.9.0`, `triton 3.2.0`, `fla 0.3.2`, `flash_attn 2.7.4.post1` and `causal_conv1d` all import from the job env.
2. **overlay_extra.py: confirmed; fixed.**
   - Cause: v1:99-100 applies only `overlay.diff`, which registers `pilot_*` names only. Both arms' `config.yaml:3` name `vll_libero_spatial_d5_s0`. `kit/setup_stack.sh:80-84` (`p_overlay2`) appends `kit/overlay_extra.py`. `policy_norm_processor.py:71-76` raises `KeyError` for an unregistered mix.
   - Fix (v3:169, 181-185): pin the sha256 of `overlay_extra.py` and append it exactly as `p_overlay2` does (`grep -q _VLL_SUITES || cat >>`).
   - Checks before any download: the preflight resolves the pinned mix through the server's own `_resolve_robot_type` (v3:293-299). After the six small companion files download, and before the 19 GB weights, the real `config.yaml` is resolved the same way (v3:365-375).
   - Probe [V]: `MIX_REGISTERED vll_libero_spatial_d5_s0 [('libero_spatial_d5_s0_lerobot', 1.0, 'libero_franka')]` and `CONFIG_MIX_OK … robot_type libero_franka`.
3. **Hangs: confirmed; fixed at launcher level.** The sealed files are unchanged, and the hash checks plus the 2-line `eval_ckpt` sed guard are kept.
   - Cause: `eval_ckpt.sh:17` falls through after 240×5 s, and `eval_ckpt.sh:35` waits without a bound. v1:232 ran the cell in the foreground with no timeout, and v1:50 trapped only EXIT. Bash also defers traps while a foreground child runs.
   - Fix (v3:410-460):
     - Each cell now runs in the background under `timeout -k 60`: +Cam 100 min (banked 28-37), Spatial 150 min (banked 58-62). The timeout is capped at the job end minus 15 min (`SLURM_JOB_END_TIME`, or else launcher start + 6 h), so setup (about 2 min on the probe, plus the download), 100 and 150 fit in 6 h.
     - A 30 s monitor fails the cell if port 6700 does not answer within 22 min (eval_ckpt's 20-min window plus 2 min). It also fails the cell if no new episode line appears for 20 min once the server answers. On failure it kills the whole process group (TERM, then KILL after 60 s) and prints `PARITY_CELL_FAIL cell=… reason=…`.
     - `trap on_term TERM INT` (v3:92-106) kills the cell, uploads partial results and logs, flushes the live log and exits 143.
   - Never exercised on a GPU node (see Unverified).
4. **No-internet hang: confirmed; fixed.**
   - Cause: v1:128-137 had a bulk install with no timeout and a 133-line fallback that swallowed errors (`|| echo`).
   - Fix (v3:206-256):
     - Before installing, `net_probe` checks PyPI, files.pythonhosted.org, download.pytorch.org/cu124 and both GitHub wheel URLs, with `curl --max-time 10` (urllib fallback if curl is missing). It exits `PARITY_FATAL no internet …` if any URL fails to answer.
     - `UV_HTTP_TIMEOUT=60`. The bulk install is capped at 45 min and each fallback line at 10 min. The fallback stops after 3 consecutive failures.
   - Probe [V]: **the Orchard compute nodes reach the internet** (community-1 and community-3: all 5 URLs answered, 200 or 404). The env built in 12-31 s: 134 packages, the 4 sdists built.
5. **Seed mismatch: confirmed; not changed (ruling).** Answer below.
6. **compare.py --allow-partial: confirmed; fixed.**
   - Cause: `logs/libero_env_parity/compare.py` lines 110-121 (v1) let `--allow-partial` override duplicates and name mismatches.
   - Fix: duplicates and task-name mismatches now always fail closed (exit 2). Only differing key sets are partial-able. The original is kept as `compare_v1_20261130.py`.
   - Self-tests [V] (`logs/libero_env_parity/fix1/selftest_v3_*.txt`):

     | Test | Result |
     |---|---|
     | B0 vs B0 | 0 flips on both cells |
     | Banked B0 vs B1, LIBERO-Spatial | 87.20 / 85.00, p = 0.2723 |
     | Banked B0 vs B1, +Cam | 83.24 / 53.46, p = 8.707e-21 |
     | Duplicate fixture with `--allow-partial` | rc 2 |
     | Name-mismatch fixture with `--allow-partial` | rc 2 |
     | Missing-key fixture with `--allow-partial` | rc 0, PARTIAL |

7. **Companion files: confirmed; fixed.**
   - Cause: v1:194-196 downloaded the six files with no check.
   - Fix (v3:353-363): pin the GCS MD5 of all six files per arm and check each download. A mismatch is `PARITY_FATAL` before the weights download.
   - The pins come from `gcloud storage ls -L`, saved in `logs/libero_env_parity/fix1/gcs_meta_ls/{b0,b1}.txt`. They equal the MD5 of the builder's copies in `gcs_meta/` [V]. That directory held file copies, not metadata, and had no `dataset_statistics.json`.
   - The launcher also ties `ARM` to its `CKPT_GCS` and its CRC32C.
   - Probe [V]: all six MD5s matched for b0. The b1 pins were checked on Trinity only.
8. **New: sim preflight crash (VLA_LOG_DIR), found by probe 1; fixed.**
   - Cause: the rebuilt `kit/shims/sitecustomize.py:7` redirects robosuite's `/tmp/robosuite.log` to `$VLA_LOG_DIR`. Without it, the fallback is the Trinity path `/scratch/jjyeung/vla_env/logs`. `eval_ckpt.sh` exports `VLA_LOG_DIR` per unit, but the launcher's sim preflight did not.
   - Effect: v1:173-174 would have died at `import robosuite` (`FileNotFoundError`).
   - Fix: v3:308 exports a job-local `VLA_LOG_DIR` for the preflight and the renders.

## Setup-only mode and probe
- `PARITY_SETUP_ONLY=1` runs these steps, then prints `PARITY_SETUP_OK` and exits 0. It needs no GPU.
  - net probe
  - e_svo build
  - policy-stack imports (incl. triton, fla), mixture check
  - sim imports for both trees, one 256×256 OSMesa frame per tree (`VR/kit/render_check.py`: libero task 0, plus task 608)
  - weights CRC32C (metadata only), companion MD5s, `config.yaml` mixture check

  It downloads no checkpoint and runs no rollouts.
- **Probe 1: 178255** (preempt, CPU-only, orchard-community-1). FAILED after 66 s with `PARITY_FATAL sim env preflight (plus) failed` (finding 8). Steps 1, 2 and 4 already passed there.
- **Probe 2: 178256** (preempt, CPU-only, orchard-community-3). Code v3r2. COMPLETED 0:0 in 2:12. Decisive line: `PARITY_SETUP_ONLY=1: net probe, e_svo build, policy imports (triton, fla), mixture registration, sim imports, renders and companion checks passed in 123 s` and `PARITY_SETUP_OK`. Logs are in `gs://…/eval_env_parity_20261130/setup_probe/try2/logs/` and `logs/libero_env_parity/fix1/probe2_live.out`.

## Swap
- Dry run of both arms with v3r2 [V] (`logs/libero_env_parity/fix1/dry_arms_v3r2.out`): the general flags took effect, `--test-only` was accepted and nothing was submitted. Both output prefixes `…/b0/` and `…/b1/` were confirmed empty.
- `scancel 178215 178216` ran at 23:18 ET; sacct shows both `CANCELLED`. The stop notice is appended to `/data3/jjyeung/orch_n13_20261026/STOP_NOTICES.md`.
- **178265 (B0) and 178266 (B1)** were submitted at 23:19 ET with the same partition, QOS, resources and output prefixes as before, and with `--hold`. squeue shows both `PENDING (JobHeldUser)`. This lane has 2 jobs queued on `general`; with 178017 running, the user has 3 of 5 submit slots. Release order is unchanged: `scontrol release 178265` first, then `178266`. The job ids are appended to `logs/libero_env_parity_submit.txt`. Scripts: `logs/libero_env_parity/fix1/swap_v3r2.sh`, `submit_{b0,b1}_v3.sh`.
- Watchdogs: B0 pid **1857998** → `logs/libero_env_parity_b0_v3_watch_status.txt`; B1 pid **1857997** → `logs/libero_env_parity_b1_v3_watch_status.txt` (`setsid nohup`, trinity-2-18, shared ssh flock). The new watchdogs' first lines show `PENDING reason=JobHeldUser` (23:20 and 23:21 ET). The old watchdogs 1815689/1815692 wrote `WATCH_EXIT sacct=[CANCELLED …]` at 23:22 and 23:23 ET and exited.

## Finding 5 answer (read only: `/scratch/jjyeung/repo_distill_push/work_vla_libero_s2/`)
- **There is no separate evaluation seed.** In `orchard_vla_libero_s2_launch.sh`, one `SEED` (`:71`, default 17) feeds both the training `--seed` (`:462`) and the eval `--seed` (`:533`).
- **It can be set to 7 by environment variable with no code change, in eval-only mode.** With `EVAL_ONLY=1`, `SEED` reaches only the eval args; `RUN_ID` uses `SEED` only in train mode (`:109-113`). In a combined train+eval job, `SEED=7` would also change the training seed.
- **What consumes the seed:** `eval_spatial_v2_libero.py:1458` calls `env.seed(seed)` on each env creation, that is, at every task change. In both LIBERO trees on Orchard, `env_wrapper.seed` → `bddl_base_domain.py:162-163` is `np.random.seed(seed)` [V]. So the missing `np.random.seed` makes no difference: both codes seed NumPy's global RNG at every env creation, and `vl_eval.py:144` does the same.
- **Where the global RNG is used:** `env.reset()` → `_reset_internal` (`bddl_base_domain.py:731-777`) samples joint, object and **fixture** placements with `np.random.uniform`. `set_init_state` restores only the MuJoCo state (time, qpos, qvel). That overwrites the movable-object, joint and robot-noise draws, but **not fixture `body_pos`/`body_quat`**, which are model fields.
- **So the seed can change an episode:** a few-cm fixture jitter (libero_spatial regions are 2 cm wide [V, one bddl]) persists through the episode, and it depends on the seed plus the number of resets since that worker's env was created. [I] Matching seed 7 alone therefore does not reproduce the baselines' fixture draws. The episode order within each worker must also match: the kit uses VW=15 with `pairs[w::15]`, while Spatial-V2 uses `EVAL_WORKERS=4`.
- The LIBERO-Plus wrapper's other `np.random` calls are image-corruption perturbations. [I] They are unused by Camera Viewpoints.

## Unverified
- The GPU path has not run on Orchard: the Triton JIT smoke test, the weights download, server load, rollouts, and the cell monitor, timeout and TERM handling under Slurm. Only the Trinity mock covers the monitor and trap logic. Whether `SLURM_JOB_END_TIME` is set is unknown; the fallback is launcher start + 6 h.
- The b1 companion MD5s were checked only on Trinity against GCS. The probe ran arm b0.
- Items still open from the build receipt: the original OSMesa version, the banked checkpoints' sha256, and the `vla_heads` tree against the sealed kit.
- No cross-family review of the v3 diff yet. The setup probe is the end-to-end evidence for steps 1-6.
