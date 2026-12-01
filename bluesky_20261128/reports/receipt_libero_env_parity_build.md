# Receipt: libero_env_parity_b0_b1 build (re-run banked B0/B1 LIBERO evals in the rebuilt Orchard env)

Status (2026-11-30 22:25 ET): **jobs 178215 (B0) and 178216 (B1) submitted HELD on `general` (PENDING, JobHeldUser); watchdogs running; `compare.py` tested.** [V] = verified by command output; [I] = inferred.

## Step 1 facts
**(a) Checkpoints** [V] (GCS listing, `gcloud storage ls -L`):
| Arm | Export | `pytorch_model.pt` | CRC32C |
|---|---|---|---|
| B0 | `gs://cmu-gpucloud-jjyeung/vla_libero/B0_spd5_s0_s17_k10_j176727/` | 19,155,890,921 B | `+m7Ocg==` |
| B1 | `gs://cmu-gpucloud-jjyeung/vla_libero/B1_spd5_s0_s17_k10_j176717/` | 19,155,890,921 B | `x/8aeA==` |

No sha256 was recorded for either file; the job checks the CRC32C before download and logs the sha256 to `<out>/logs/checkpoint.sha256`. Both are starVLA `QwenOFT` exports (MLP action head, horizon 8, `head_hook: vl_heads_hook:make`, proprio dim 8, seed 17). The configs differ only in the `/tmp/vll_<job>` paths and `base_vlm` (`Qwen3.5-B0` vs `Qwen3.5-B1`); copies are in `logs/libero_env_parity/gcs_meta/{b0,b1}/`.

**(b) Banked per-episode results** [V]: `zp_work/libero_eps/{B0,B1}_spd5_s0_s17_k10/eval/{step_10000/libero_spatial,step_10000_plus/plus_camera_libero_spatial}/w0..w14.jsonl`. This is a copy of Orchard `runs/` made 2026-11-29; the originals were deleted with `/project`. GCS holds no eval output. Episode key: (cell, `task_id`, `trial`).
- LIBERO-Spatial: `task_id` 0–9 × `trial` (init-state index) 0–49.
- `+Cam`: `task_id` is the LIBERO-Plus task index, which fixes the camera variant; `trial` is 0. The `task` name carries `view_<…>_initstate_0`.
- Suite: `libero_spatial`. Seeds: client 7, server 0.

**(c) Code** [V]: the banked numbers came from the sealed kit, not the Spatial-V2 code. `kit/eval_plan.sh` ran with `EVAL_IN_JOB=1` and called `kit/eval_ckpt.sh`, which runs one `vl_server.py` (starVLA `server_policy` plus the kit head hook, bf16, sdpa, `--seed 0`) and 15 `vl_eval.py` clients per cell (`VW=15`, `SEND_STATE=1`).
- **The Spatial-V2 tar `vla_libero_s2_code_v1.tar.zst` cannot load B0 or B1.** It loads only Spatial-V2 consolidated bundles with a `QwenOFTHead`.
- The kit, starVLA and the original e_sv on Orchard were all deleted. The build therefore uses these sources:
  - **Kit:** the copy preserved on `trinity-2-28:/scratch/jjyeung/preserved_20261128/b15_vla/work/orchard_kit/kit` (2026-11-11). Its `vl_eval.py` (`79f8c50e`), `vl_server.py` (`5d91e4f5`) and `vl_heads_hook.py` (`c1b07f65`) match the sealed-kit hashes in `result_orchard_testl_v3.md`. Its `eval_ckpt.sh`, `eval_plan.sh` and `vl_env.sh` equal the 11-28 recovered copies.
  - **starVLA:** `985c2238`, fetched from GitHub. Its sha256 is `23c03362…`, equal to the recorded value. The kit's `dl/overlay.diff` applies cleanly.

**(d) Randomness** [V code read]:
- Fixed in both runs: the policy is a deterministic regression head with no sampling, and the server seeds everything to 0. Each worker calls `np.random.seed(7)`, and every task env calls `env.seed(7)`. Init states come by index. The `VW=15` split fixes each worker's episode order, and the re-run keeps it.
- Not fixed in either run: GPU bf16 kernel nondeterminism (fla, flash-attn and Triton autotune). [I] The server answers each client request at batch size 1, so the interleaving of 15 clients should not change outputs.

## Exact commands (dry run first, then one submit per arm)
`timeout 120 ssh orchard 'bash -s' < logs/libero_env_parity/{dry,submit}_{b0,b1}.sh`. Each script unsets the kit knobs, exports the env below, and embeds `stage/libero_env_parity/orchard_submit_parity.sh`. That file is a copy of `spatial_v2/orchard_submit_gcs.sh` that adds only the key `libero_parity`; its code tar is `gs://…/vla_libero/eval_env_parity_20261130/code/libero_parity_code_v2.tar.zst`, sha256 `406a47b2…`, re-downloaded and verified.
```
ARM=b0 CKPT_GCS=gs://cmu-gpucloud-jjyeung/vla_libero/B0_spd5_s0_s17_k10_j176727 EXPECT_CRC32C='+m7Ocg=='
GCS_OUT_PREFIX=gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/b0 GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/libero_env_parity_b0
SBATCH_EXTRA="-J a15_lb_parity_b0 -A mt01 -p general -q general_qos --gpus-per-node=1 -c 20 --mem=192G --time=06:00:00 --no-requeue --hold"
bash -s libero_parity   # (B1: b1, B1_spd5_s0_s17_k10_j176717, 'x/8aeA==', .../b1)
```
**Dry run** [V] (`dry_{b0,b1}.out`): `-p general -q general_qos --gpus-per-node=1 -c 20 --mem=192G --time=06:00:00` came last and so took effect. `--test-only` was accepted.

**Jobs** [V] (`logs/libero_env_parity_submit.txt`): **178215 (B0)** submitted 22:21:47 ET and **178216 (B1)** submitted 22:21:56 ET, both `PENDING (JobHeldUser)`. Release with `scontrol release 178215` first, then `178216`. `general_qos` allows 1 running job and 5 submitted jobs per user. With 178011, 178017 and these two jobs, 4 of the 5 slots are taken, which leaves one for the QA eval.

## What the job does (`stage/libero_env_parity/code_v1/libero_env_parity/libero_parity_launch.sh`)
1. Refuses to run if the output prefix is not empty or lies outside `eval_env_parity_20261130/`.
2. Checks the hashes of the kit eval files.
3. Replaces `kit/shims` with the rebuilt runtime's shims, which hold the reconstructed `wand` stub.
4. Builds starVLA-pilot (`985c2238` plus `overlay.diff`).
5. Builds a symlink runtime root: the rebuilt `e_lb`, `osmesa`, `st/gl=osmesa`, `cfg` and LIBERO sources, plus a job-local policy env.
6. Builds the policy env `e_svo` from the kit's recorded e_sv freeze (11-11, 2965 B) with uv: PyPI, the cu124 index and the GitHub wheel URLs.
7. Runs the import preflight on both envs.
8. Pulls the checkpoint and checks its CRC32C.
9. Runs the unchanged `eval_ckpt.sh` for `+Cam` first (376 episodes), then LIBERO-Spatial (500). The only edit to `eval_ckpt.sh` is its `source` line.
10. Uploads each cell to `<prefix>/eval/step_10000{_plus,}/…`, and the logs to `<prefix>/logs/`: e_svo freeze and diff, `e_lb.freeze.txt`, OSMesa links, checkpoint sha256, `final_counts.txt`.

`PARITY_DRY=1` stops the job after the preflight.

**Expected runtime** [I], from the banked per-worker wall time (`+Cam` 28–37 min, Spatial 58–62 min with 15 workers), plus about 20 min of setup and two server loads: **about 2–2.5 h per job** (limit 6 h). Start: after 178017 and the QA eval. If the QA eval starts at about 01:45 ET and takes 5 h, B0 runs about 06:45–09:15 ET and B1 about 09:15–11:45 ET.

## Watchdogs [V]
`stage/libero_env_parity/watch_parity.sh`, started with `setsid nohup` on trinity-2-18:
- **B0:** pid 1815689, status file `logs/libero_env_parity_b0_watch_status.txt`.
- **B1:** pid 1815692, status file `logs/libero_env_parity_b1_watch_status.txt`.

Behaviour:
- **Polling:** one `ssh orchard` per poll (squeue and sacct). A flock shared by both watchdogs keeps it to at most one session and one poll a minute.
- **Cadence:** while PENDING, every 5 min. While RUNNING, every minute for the first 10 min, then every 5 min. While RUNNING it also reads the GCS live log.
- **Alerts:** an ALERT line after 20 min without progress.
- **Exit:** `WATCH_EXIT sacct=[State|ExitCode|Elapsed|Node] final_counts=[…]`.
- **Limits:** it never cancels anything.

## Comparison when a job ends
```
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh; L=logs/libero_env_parity; PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
$G storage cp -r gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/b0/eval $L/new_b0/
$PY -B $L/compare.py zp_work/libero_eps/B0_spd5_s0_s17_k10/eval $L/new_b0/eval --a-label banked --b-label rebuilt --list-flips --json $L/compare_b0.json
```
(B1: `b1`, `B1_spd5_s0_s17_k10`.)

**Self-test** [V] (`selftest_b0_vs_b0.txt`, `selftest_b0_vs_b1.txt`):
- B0 against itself: 0 flips on both cells.
- B0 against B1: **87.20 / 85.00** (flips 47/36, McNemar p = 0.2723) and **83.24 / 53.46** (flips 134/22, p = 8.7e-21). These match the earlier audit.

`compare.py` needs Python ≥ 3.8. It fails closed on duplicate keys, key-set differences or task-name mismatches; `--allow-partial` compares only the shared keys.

## Differences from the banked evaluation that remain
1. **Policy env:**
   - The rebuilt `e_sv` cannot serve starVLA: it lacks websockets, msgpack, flash_attn, fla, causal-conv1d, qwen-vl-utils and others, 78 of 134 pins in all. The job therefore rebuilds the original freeze in `/tmp`.
   - `deepspeed` is skipped (training only).
   - Four packages have no wheel and build from source: accumulation-tree, fvcore, iopath, pyudorandom (`uv pip compile` check).
   - **This step needs internet from the compute node, which I could not test** (the GPU was busy). If PyPI or GitHub is unreachable, the job fails in setup within minutes.
2. **`base_vlm`:** both arms use the restored base snapshot `Qwen3.5-9B@c2022362`. The banked runs used `/tmp/vll_*/models/Qwen3.5-B{0,1}`. All weights come from the strictly loaded checkpoint. [I] B1's m544 directory had the same config and tokenizer as the base.
3. **Videos:** off. The banked run saved 1 in 20 episodes, and the rebuilt `e_lb` has no imageio-ffmpeg. Frames are collected passively, so actions are unaffected.
4. **Scheduling:** the two cells run one after the other on 1 GPU with 20 CPUs. The banked cells ran at the same time as other units in a 4-GPU, 64-CPU job. [I] This affects timing only.
5. **Kit identity:** the preserved kit's `SHA256SUMS` digest is `af431489`, not the sealed `e6bccd3d`. `vl_train.py` differs, and `ext_v2/vla_heads` was not checked against the sealed copy. The eval-path files listed above match.
6. **Environment under test:**
   - `e_lb` changes: opencv-python 4.11.0.86 → 4.8.1.78 (the headless build is gone), scikit-image 0.25.2 → 0.21.0, future 0.18.2 → 1.0.0, cloudpickle 2.1.0 → 3.1.3. wand 0.6.13 was removed, but a shim shadowed it in both runs. hydra, tyro, imageio-ffmpeg and others were also removed.
   - Other changes: OSMesa from mesalib 25.0.5 (the original version is unknown) and the reconstructed `wand` stub.

## Could not establish
- Whether Orchard compute nodes reach PyPI, `download.pytorch.org` and GitHub.
- The original OSMesa or mesalib version.
- The sha256 of the banked checkpoints at banking time (only the GCS CRC32C exists).
- Whether the `vla_heads` tree equals the sealed kit's.

Things a reviewer should check: `libero_parity_launch.sh` steps 4–6 (env build, preflight, `eval_ckpt` sed), the symlink root V against `kit/vl_env.sh`, and the `+Cam` worker split.

## Files
- **Workspace** (`stage/libero_env_parity/`): `code_v1/`, `libero_parity_code_v{1,2}.tar.zst` (v1 is superseded), `orchard_submit_parity.sh`, `watch_parity.sh`, `kit_preserved/`, `src_dl/`.
- **Logs** (`logs/libero_env_parity/`): probes, dry runs, submit scripts, `compare.py`, self-tests and freeze diffs.
- **Orchard:** no writes to `/project` or `/home`. No Git and no deletions.
