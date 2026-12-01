# Debug: why banked `B0` scores 8 points lower on `+Cam` in the rebuilt Orchard environment

Lane `spatial_v2_v11/debug_libero_env_shift`, trinity-2-18. Started 2026-12-01 01:02 ET. Status 2026-12-01 01:38 EST: simulator side cleared (rebuilt renders and physics equal the original); 8-point gap not explained by any environment component; GPU confirmation prepared, not submitted. [V] = shown by a command or test; [I] = inference.
Files: lane code `stage/libero_env_parity/debug_env_shift/`, outputs `logs/libero_env_parity/debug_env_shift/`, GCS `gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/debug_env_shift/`.

## Question
On the 286 `+Cam` episodes both runs finished, banked `B0` (original environment) succeeded on 232 (81.12%) and the rebuilt-environment smoke run (job 178271) on 209 (73.08%); 37 episodes flipped success to failure and 14 the other way (exact McNemar p = 0.0018). What differs (pixels, physics, policy stack, or run-to-run variation), and what change restores the banked result?

## Hypotheses, written before testing (each with the observation that would refute it)
| id | hypothesis | refuting observation |
|---|---|---|
| H0 | Run-to-run variation only: both runs draw from the same per-episode success probabilities (GPU bf16 nondeterminism, chaotic divergence). | Among episodes that succeed in both runs, step-count differences are not centred on zero (rebuilt systematically slower), or a cause below reproduces the gap. Under H0 the step differences are symmetric around 0 and the flip split is a 1-in-~570 draw. |
| H1 | Renderer pixels: the rebuilt OSMesa (conda-forge `mesalib` 25.0.5, llvmpipe) renders differently from the original renderer (anti-aliasing, texture filtering, shading, gamma, or a different GL backend altogether). | Rebuilt first frames of fixed states match an original-environment reference (banked video frames, recorded render statistics, or dataset frames compared with the same metric the original kit recorded) to within the original's own agreement. |
| H2 | Simulator Python libraries changed the images or the scene: `opencv` 4.11/4.8.1 pair -> 4.8.1, `scikit-image` 0.25.2 -> 0.21.0, `future`, `cloudpickle`, the `wand` stub. | The `+Cam` code path calls none of them on observations or on the scene (code read), or swapping them in a job-local overlay leaves rendered frames bit-identical. |
| H3 | Policy preprocessing: the base `Qwen3.5-9B` folder's image processor, tokenizer or chat template differ from the arm folder the banked run used. | The arm folder's processor/tokenizer/template files (or a record of them) equal the base folder's, or server-side preprocessing of fixed inputs is identical under both. |
| H4 | Policy-stack packages: the job-built `e_svo` (11-11 freeze) differs from the `e_sv` that served the banked run (packages changed between 11-11 and the banked eval). | Records of `e_sv` at banked-eval time equal the 11-11 freeze, or e_svo's freeze diff against it is empty for packages on the inference path. |
| H5 | Scene randomness: the fixture jitter drawn at `env.reset()` differs because something consumes NumPy's global RNG differently between `env.seed(7)` and the fixture draw. | Code read shows only unchanged code runs between `env.seed(7)` and the draw, or rebuilt fixture positions per episode are invariant to the changed libraries. |
| H6 | Physics: different MuJoCo/robosuite numerics. | Same `mujoco`/`robosuite`/`numpy` versions (freeze) and no physics-affecting change found; per-step state for a fixed action sequence matches across library swaps. |
| H7 | Layout/timing: 1 GPU, one suite at a time vs 4-GPU side-by-side; a client timeout or stale-action path could act differently under load. | Client/server code has no timeout, fallback or wall-clock-dependent action path. |
| H8 | Task/asset definition: different bddl, init states, camera definitions or assets for `+Cam` tasks (for example `cfg/plus` assets path). | Source tarball sha256 equal to the 11-11 record, same config paths as the original kit, init states identical. |

## Tests and results

### T1. Files only (01:02-01:07 ET)
Script `stage/libero_env_parity/debug_env_shift/ep_analysis.py`; output `logs/libero_env_parity/debug_env_shift/ep_analysis.{txt,json}`.
- [V] Same keys, same workers and same within-worker order in both runs (0 mismatches against `pairs[w::15]`).
- [V] Episodes that succeed in both runs (195): only 22 (11%) have identical step counts. Median |difference| 3 steps; quartiles 1/3/6, 90th percentile 17. The rebuilt run is slower in 104 and faster in 69 (sign test p = 0.0095; Wilcoxon normal approx. p = 0.089; mean +0.6 steps).
- [V] Flips spread over all 15 workers (1-5 success-to-failure per worker) and show no drift along a worker's sequence (positions 0-4: 5 vs 0; 5-9: 11 vs 3; 10-14: 14 vs 9; 15+: 7 vs 2). In `+Cam` every episode is its own task, so `vl_eval.py` re-creates the env and calls `env.seed(7)` before every episode: sequence position cannot carry RNG state.
- [V] By camera variant: views with vertical parameter 15 drop from 72/97 to 58/97 (19 vs 5 flips); views with vertical parameter 0 drop from 160/189 to 151/189 (18 vs 9). Every failure in both runs is a 220-step timeout.
- [V] Mean wall time 0.513 s/step banked vs 0.540 rebuilt.
- Reading: nearly every episode diverges by a few steps. That is what either a small systematic input change or GPU nondeterminism would produce, so step counts alone cannot separate H0 from H1-H4. The skew toward slower and failing episodes is consistent with a mild systematic degradation.
- [V] No original-environment videos or frames survive on GCS (no `.mp4` under `gs://…/vla_libero/`; the B0 export holds only checkpoint and companion files). The banked videos lived under Orchard `/project/.../runs/` and were deleted with it.

### T1b. Records and code read (01:07-01:17 ET)
- [V] **The original renderer was conda-forge OSMesa pinned at `mesalib=24.0.7`.** The 11-11 kit's `cl_check.sh` (preserved, `stage/libero_env_parity/code_v3/libero_env_parity/kit/cl_check.sh`) builds it with `micromamba create -p $V/osmesa -c conda-forge mesalib=24.0.7`, tries EGL first and writes the first renderer that works to `st/gl`. The 11-11 phase log (trinity-2-28 `/scratch/jjyeung/preserved_20261128/b15_vla/work/orchard_kit/out/cl_check/phase.log`, copy in `logs/libero_env_parity/debug_env_shift/orig_ref/`) records `renderer osmesa` at 12:52Z; the design record `VLA_LIBERO_KIT_20261111.md` says "Rendering is OSMesa"; the 11-29 smokes in the original tree log `MUJOCO_GL=osmesa` from `st/gl`. [I] The banked run therefore rendered with Mesa 24.0.7 llvmpipe, unless someone replaced `V/osmesa` between 11-16 and 11-28 (no record of that).
- [V] The rebuilt runtime renders with Mesa **25.0.5** (`V/osmesa/env_m250`, libLLVM-20), with other libraries in `V/osmesa/lib` linked from the 26.3 prefix.
- [V] Original-environment pixel references that survive: (a) `render_check.py libero_spatial 0 20` (128x128 task-0 frame after 20 seeded random steps): `mean 118.6 std 51.4`, identical under OSMesa and under the login node's EGL on 11-11; (b) `parity_check.py` on 11-16 (original tree): mean correlation of the live frame with the LeRobot training frame 0 over 10 demos, agent view **0.9653**, wrist **0.9528**, state difference after 10 settle steps 0.0; (c) the 10-demo open-loop replay (physics only): steps 80, 77, 87, 107, 116 | 71, 78, 113, 149, 123, identical on 11-11 (EGL and OSMesa) and 11-16.
- [V] The active `cv2` in the original `e_lb` was **4.8.1** (11-29 probe, `logs/vla_eval_env_probe/probe_out.txt:113`), so "opencv 4.11 -> 4.8.1" is not a change in the imported version; the build flavour may differ (original: `opencv-python-headless` 4.8.1.78 installed over `opencv-python` 4.11; rebuilt: non-headless `opencv-python` 4.8.1.78, which bundles Qt).
- [V] H2 code path: LIBERO-plus `env_wrapper.py` imports `cv2`, `wand` and `skimage.filters.gaussian` at module level, but applies them only when the task name carries `_noise_` (`self.noise != 0`). `+Cam` names (`…_view_A_B_C_D_E_initstate_0`) set noise 0, so no image operation from those libraries runs on `+Cam` observations. Camera variants are deterministic pose transforms in `problems/libero_tabletop_manipulation.py:313-347` (no RNG).
- [V] H7 code path: starVLA's `ModelClient.step` blocks on `ws.recv()` with no timeout (`ping_interval=None`) and re-queries the server every 8 steps (chunk 8); no wall-clock-dependent or fallback action exists. H7 is refuted by code.
- [V] H8: the rebuilt LIBERO-plus tree has the layout the original `setup_stack.sh` produced: no `assets/` of its own, `assets -> LIBERO-master/libero/libero/assets`, `cfg/plus/config.yaml` assets = master; both tarball sha256 equal the 11-11 records (restore receipt).
- [V] H3: the banked B0 "arm folder" was `stage.sh`'s file-by-file copy of the base snapshot `c202236235762e1c…`, the revision that was restored. starVLA picks the wrapper by `"Qwen3.5" in base_vlm` (both paths match, same `QWen3_5` class), loads `AutoProcessor` from that folder, and `eval_ckpt.sh` forces `attn_implementation=sdpa` in both runs. The restored snapshot's `chat_template.jinja` (7,756 B), `preprocessor_config.json` (390), `video_preprocessor_config.json` (385), `tokenizer_config.json` (16,710) and `tokenizer.json` (12,807,982) have the sizes recorded for the original tree (trinity-2-28 `.../work/ORCHARD_KIT_SZ.txt`). The smoke `server.log` (`logs/libero_env_parity/debug_env_shift/smoke_server.log`) shows the head hook with the expected template sha256, `unnorm_key=franka`, and only the two expected config overrides.
- [V] H4: the job-built `e_svo` has the 11-11 freeze's 134 pins (`smoke/results/logs/e_svo_vs_orig.txt`: 19 entries differ only in name spelling or wheel-URL hash suffix, plus `deepspeed` dropped and `setuptools` added; starVLA imports deepspeed only in its Gemma4 wrapper). The 11-29 probe of the original `e_sv` shows the same torch 2.6.0+cu124, transformers 5.3.0, timm, av, safetensors, peft, PIL, numpy. Not covered: packages the probe did not print (for example `fla`), had they been changed in place between 11-11 and 11-28.
- [V] Timeline correction: the B0 export's `summary.jsonl` puts training job 176727 at 2026-11-29 00:07-04:25 UTC, and the banked per-episode files end 11-28 23:24 ET, so the banked eval ran two days (not three weeks) before the rebuild; the 11-29 probe of the original tree describes that environment.

### T2. Reference pixels and physics, CPU job 178323 (preempt, orchard-community-2, started 01:18:39 ET)
Code: `stage/libero_env_parity/debug_env_shift/pkg_v1/` (`dbg/job_render_parity.sh`, `render_probe.py`, `replay_physics.py`, `compare_renders.py`; kit files hash-equal to the sealed kit), GCS package `.../debug_env_shift/code/dbg_pkg_v1.tar.gz` (sha256 `39062c7d…`). Variants: **R25** = rebuilt runtime as run (`V/osmesa/lib`, Mesa 25.0.5); **R24** = the original kit recipe rebuilt job-locally (`micromamba create -c conda-forge mesalib=24.0.7` resolved to `mesalib 24.0.7 hfa94a56_0` + `libllvm18 18.1.8`); **C25/C24** = R25/R24 plus `opencv-python-headless` 4.8.1.78 shadowing the rebuilt non-headless `cv2`.
| test | original environment (reference) | rebuilt R25 | R24 | C25 | C24 |
|---|---|---|---|---|---|
| `render_check.py libero_spatial 0 20` (128x128, 20 seeded random steps) | mean 118.6 std 51.4 | 118.6 / 51.4 | 118.6 / 51.4 | 118.6 / 51.4 | 118.6 / 51.4 |
| `parity_check.py` correlation with training frame 0 (agent / wrist), state diff after 10 settle steps | 0.9653 / 0.9528, 0.0 | **0.9653 / 0.9528, 0.0** | 0.9653 / 0.9528, 0.0 | 0.9653 / 0.9528, 0.0 | - |
| open-loop replay of the 10 recorded demos (physics only), steps | 80 77 87 107 116 / 71 78 113 149 123, 10/10 | **identical, 10/10** | - | - | - |
| first policy frames, 70 `+Cam` + 20 Spatial episodes (t=0, t=10 agent; t=10 wrist) vs R25 | - | - | **bit-identical (90/90, max abs diff 0)** | **bit-identical (90/90)** | - |

Job 178323: COMPLETED 0:0 in 7:25 on orchard-community-2 (Intel Xeon Platinum 8481C). Outputs `gs://…/debug_env_shift/rpA_178323/out/`; small copies in `logs/libero_env_parity/debug_env_shift/rpA_178323/` (job log, parity JSONs, replay JSONL, render_check logs, `cmp/compare_*.json` and `cmp/strip_*.png`).
- [V] All eight parity correlations (four flips x two views) equal the 11-16 original-environment `parity.json` to four decimals in R25, R24 and C25 (none -0.2262/-0.0996, ud 0.0296/0.2863, lr 0.1675/0.0513, eval flip 0.9653/0.9528).
- [V] The probes loaded the intended renderer: R25 `llvmpipe (LLVM 20.1.8) Mesa 25.0.5`, R24 `llvmpipe (LLVM 18.1.5) Mesa 24.0.7` (`/proc/self/maps`: `/tmp/dbg_178323/osm24/lib/libOSMesa.so.8.0.0`). The non-headless `cv2` pulls the system `libGL.so.1`/`libGLX`/`libGLdispatch` and Qt5Gui into the simulator process; the headless overlay removes them; neither changes a pixel.
- [V] Across R25, R24 and C25, every episode's fixture `body_pos`/`body_quat`, camera pose and fovy, RNG state after `reset()`, and simulator state after the 10 wait steps are identical (`cmp/compare_R25_plus_vs_R24_plus.json`, `fingerprints_all_equal`).
- Note: the in-job comparison step crashed on numpy `int64` episode keys in `json.dump` (`cmp_R25_R24_plus.log`); the comparisons were re-run on Trinity from the uploaded arrays with the cast fixed (`stage/libero_env_parity/debug_env_shift/compare_renders.py`; the `pkg_v1` copy keeps the bug).
- Reading [V+I]: the rebuilt simulator reproduces the original environment's observations and physics on every reference that survives, and the renderer version and `cv2` build cannot change what the policy sees. [I] Because Mesa 24.0.7 (the original recipe) and 25.0.5 render identical `+Cam` frames, the banked `+Cam` frames equal the rebuilt ones, unless the original `V/osmesa` was replaced after 11-16 by a renderer that renders differently (no record of that; the 11-29 smokes still read `st/gl=osmesa`).
- [I] Consequence for the flips: with identical first frames the policy still produced different trajectories in 173 of 195 both-success episodes, so the banked and rebuilt policy servers returned different actions for the same inputs. The divergence enters on the policy side (GPU numerics or the policy software), not in the simulator.

- [V] PNGs of all 90 rebuilt first policy frames (agent | wrist, after the 10 wait steps): `gs://…/debug_env_shift/rpA_178323/png_R25/`; the corrected comparison JSONs and strips: `…/rpA_178323/cmp_trinity_fixed/`.
- [V] Visual check: `rpA_178323/cmp/strip_R25_plus_vs_R24_plus_t647_k0.png` (R25 | R24 | 8x|diff|; agent view over wrist view) shows a normal camera-shifted scene, and the difference panels are entirely black.

### T3. Setup probe of the prepared GPU code, CPU job 178329 (preempt, 01:32:58-01:35 ET)
`libero_parity_code_v3_dbg1.tar.zst` (sha256 `3206cbca…`, built from `stage/libero_env_parity/debug_env_shift/code_fix_v1/`) through the unchanged submit helper's `libero_parity_probe` key with `PARITY_SETUP_ONLY=1 PARITY_OSMESA_SPEC=mesalib=24.0.7`: COMPLETED 0:0 in 1:34, `PARITY_SETUP_OK` (net probe, `e_svo` build, triton/fla imports, mixture checks, companion MD5s, both renders). The optional job-local OSMesa built in 7 s (`OSMesa: job-local mesalib=24.0.7 (libllvm18 18.1.8 mesalib 24.0.7)`, `libOSMesa=/tmp/orch_178329/parity/osmesa_job/lib/libOSMesa.so.8.0.0`); render means 120.53 / 111.91, as under the rebuilt renderer. Live log: `logs/libero_env_parity/debug_env_shift/live_setupdbg1_178329.log`.

## Status of the hypotheses
| id | status | deciding evidence |
|---|---|---|
| H1 renderer | **rejected** | Mesa 24.0.7 (original recipe) and 25.0.5 give bit-identical first frames on 70 `+Cam` + 20 Spatial episodes; rebuilt renders reproduce the original `render_check` statistics and all eight parity correlations exactly |
| H2 sim libraries | **rejected** | headless `cv2` overlay bit-identical; `cv2`/`skimage`/`wand` are not called on `+Cam` observations (code); the original active `cv2` was 4.8.1 too |
| H5 scene randomness | **rejected** | fixture, camera, RNG and post-wait state fingerprints identical across variants; the env-reusing replay reproduces the original step counts exactly |
| H6 physics | **rejected** | 10/10 replay step counts identical to the original runs |
| H7 timing | **rejected** | synchronous client, no timeout or fallback path (code) |
| H8 task/assets | **rejected** | same tarballs (sha256), same `assets` symlink layout and config paths |
| H3 processor/template | **rejected** | same snapshot revision and file sizes, same wrapper class, same overrides, expected template sha256 in `server.log` |
| H4 policy packages | **mostly rejected** | same 134 pins and the same key versions on 11-29; unrecorded in-place changes to the original `e_sv` after 11-11 cannot be excluded |
| H0 / policy-side numerics | **standing** | identical inputs but different trajectories in 173 of 195 both-success episodes: the policy's actions differ between runs. Pure chance is disfavoured but not refuted: H0's pre-registered refuting observation is mixed (sign test p = 0.0095, Wilcoxon p = 0.089), and McNemar p = 0.0018 under exchangeable runs. All three statistics come from the same single pair of runs |

### Standing explanations, ranked, with what each predicts for the confirmation job
1. **A systematic policy-side difference, outside the simulator.** This is either unrecorded in-place drift of the original `e_sv`/starVLA-pilot tree between 11-11 and 11-28, or GPU-side numerics (kernel or autotune selection, driver). Ranked first because chance needs a roughly 1-in-570 draw. Predicts: both passes significantly below banked with flips skewed to success->failure, and pass 1 vs pass 2 symmetric. Practical consequence: the banked numbers cannot be reproduced from surviving software. Compare new models against B0/B1 re-run in the rebuilt environment (178265/178266).
2. **Run-to-run variation (chance).** Predicts: passes near 81-83% with roughly symmetric flips against banked, and pass 1 vs pass 2 discordance of the same order (about 15-18% of episodes). Consequence: the rebuilt environment is usable, but single-run comparisons carry a paired standard error of about 2.5 points.

## Rejected explanations
- Renderer change (OSMesa 25.0.5 vs the original 24.0.7) and the opencv/scikit-image/future/wand changes: no pixel changes (above), so they cannot change what the policy sees.
- Fixture-jitter or ordering effects: the jitter is re-seeded per `+Cam` episode, identical across variants, and the env-reusing replay matches the original exactly.
- Arm-specific model folder: the banked "arm folder" was a copy of the same pinned snapshot.
- Layout and timing (one GPU, one suite at a time, videos off): the client is synchronous and video capture is passive.

## Proposed fix
- **No simulator-side fix is needed.** The rebuilt simulator reproduces the original's observations and physics on every reference that survives.
- Optional, provenance only: pin OSMesa to the original kit recipe. The exact change is in `stage/libero_env_parity/debug_env_shift/code_fix_v1/libero_env_parity/libero_parity_launch.sh:202-217` (`PARITY_OSMESA_SPEC`, default `mesalib=24.0.7`). It builds the recipe under `/tmp` with micromamba and points `V/osmesa` at it. It is validated by setup probe 178329. It changes no pixel, so it cannot restore the banked number.
- Until the GPU confirmation reports, do not set a single new-model run in the rebuilt environment beside the banked baselines. If the gap persists, compare new models against B0/B1 re-run in the rebuilt environment (held jobs 178265/178266) rather than against the banked numbers.

## Prepared GPU confirmation command (not submitted)
`timeout 120 ssh orchard 'bash -s' < logs/libero_env_parity/debug_env_shift/submit_confirm_b0_plus_2pass.sh` (run from `bluesky_20261128/` on trinity-2-18), then `scontrol release <jobid>` behind the QA evaluation.
- Job: 1 H100 on `general`, 20 CPU, 192G, 2:30 h, `--no-requeue --hold`.
- Code: `libero_parity_code_v3_dbg1`.
- Cells: `PARITY_CELLS='plus_camera:libero_spatial,plus_camera:libero_spatial#r2'`, i.e. all 376 `+Cam` episodes twice, each pass with a fresh policy server.
- Renderer: `PARITY_OSMESA_SPEC=rebuilt`, the exact smoke configuration. To apply the optional original-recipe pin instead, set `PARITY_OSMESA_SPEC=mesalib=24.0.7`; it is pixel-identical, so the readout is unaffected.
- `TRITON_PRINT_AUTOTUNING=1` only logs each server's kernel choices.
- Output: `gs://…/eval_env_parity_20261130/debug_env_shift/confirm_b0_plus_2pass/`, live log `…/debug_env_shift/live/confirm_b0_plus_2pass/`.
- The print-only dry run (`…_DRYRUN_ONLY.sh`, `ORCH_SUBMIT_DRY_RUN=1`, no Slurm call) renders `-p general -q general_qos --gpus-per-node=1 -c 20 --mem=192G --time=02:30:00 --no-requeue --hold`.
- Expected runtime about 1 h 40 min: setup about 12 min, then about 40 min per pass from the banked 28-37 min per worker.
- Single-pass variant: one cell and `--time=01:30:00`. Equivalent unchanged alternative: `scontrol release 178265` gives one rebuilt `+Cam` pass plus Spatial 500.
- Readout: `bash logs/libero_env_parity/debug_env_shift/readout_confirm_b0_plus_2pass.sh`. It runs banked vs each pass, pass 1 vs pass 2, and smoke vs each pass. The symlink-view mechanism is tested: it reproduces the smoke receipt exactly. The decision rule is written in the script before the run.

## Jobs run
- **178323** (preempt, CPU only, orchard-community-2): COMPLETED 0:0 in 7:25, outputs `gs://…/debug_env_shift/rpA_178323/`.
- **178329** (preempt, CPU only, orchard-community-2): COMPLETED 0:0 in 1:34, outputs `gs://…/debug_env_shift/setup_probe_dbg1/`.
- No GPU jobs and nothing on `general` or `advanced`. Read-only `ssh orchard` sessions, one at a time; `srun --overlap` reads inside my own job 178323. No Git, no deletions, no writes on Orchard `/project` or `/home` (the jobs set `HOME`, the caches, `NUMBA_CACHE_DIR` and the micromamba roots under `/tmp`).

## What remains uncertain
- Whether the 8-point gap is a draw of run-to-run variation or a systematic policy-side difference. The GPU confirmation decides it.
- The original `e_sv` and starVLA tree between 11-11 and 11-28: only a partial version probe survives (11-29). In-place changes (for example `fla`) are not recorded.
- [I] The original `V/osmesa` is assumed unchanged from the 11-11 recipe through 11-28. The 11-16 parity values match, and the 11-29 smokes read `st/gl=osmesa`.
- No original-environment `+Cam` frame survives. Equality of the `+Cam` inputs is inferred from renderer equivalence and the standard-camera references.
- The banked run's GPU node and driver are not recorded. The smoke run used an H100 80GB HBM3.
- LIBERO-Spatial has not been run in the rebuilt environment.
