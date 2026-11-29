# Receipt: Orchard Stage-4a LIBERO VLA 20-step FSDP2 smoke r5 (JOB 177320)

**Verdict: PASS.** The single-forward `[clean; aug]` fix clears the torch 2.6 FSDP2 + gradient-checkpointing DTensor backward bug. The job trained 20 steps on 4x H100 and exported the bundle.

Local copies: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_s2_smoke20_r5/` (`run_summary.json`, `train_log.jsonl`, `action_norm.json`, `proprio_norm.json`, `job_177320.{out,err}`, `sacct.txt`, `monitor.log`, `bundle_meta/`).

## 1. Slurm
- `sacct`: `COMPLETED 0:0`, elapsed `00:08:58` (14:13:00 to 14:21:58 local), node `orchard-community-3`, partition `advanced`.
- `MaxRSS` (batch step): 217,780,032 K = **207.7 GiB of 512 GiB** (41%).
- Trainer `elapsed_s` = 412.2 s.

## 2. Live-log mirror
- `gs://cmu-gpucloud-jjyeung/orchard_live_logs/s4_vla2_smoke20_r5/job_177320.out` (3,433 B) and `job_177320.err` (8,743 B) are present and final (19:21:56Z / 19:21:57Z).
- The `.err` log has no Traceback, Error or OOM lines. It holds only gcloud copy lines, Python 3.10 notices and OmegaConf deprecation warnings.

## 3. Preflight and FP32 checks
- PyAV decode PASS: `episode_000006.mp4: (124, 256, 256, 3)`. All 50 `d5_s0` episodes are present. Preflight imports pass with torch 2.6.0+cu124 and transformers 5.3.0.
- Both code tars passed their SHA-256 checks: `vla_libero_s2_code_v1` and `spatial_v2_code_v11` (the explicit extra tar).
- FSDP2 FP32 checks PASS:
  - `deltanet_fp32_count = 72 / 72 expected`; `verified_fp32_count = 72`.
  - The FP32-protected groups are `canonical_contact.fusion_gate_mlp`, `canonical_contact` and `geo_to_base`, all `torch.float32`, with 26 and 20 FP32 params respectively.
  - Group counts: 222 bf16 groups and 58 fp32 groups.
- `da3_metric_exported`: the run emits no explicit flag. The exported safetensors header has 2,317 tensors and **0 `metric` tensors**: the DA3 keys are `frontend.trunk.da3.backbone.*` only. Metric-depth weights were therefore not exported, which is equivalent to False.

## 4. Training (20 steps, world_size 4, `geo_to_base_mode=learned_se3`, `canonical_contact=True`)
| step | total | l_action | l_contact | l_pair_cons | pair_act_l1 | tgt_err_cm | gnorm | sec |
|---|---|---|---|---|---|---|---|---|
| 1 | 1.634 | 0.1996 | 0.7683 | 0.1591 | 0.0605 | 129.7 | 41.05 | 24.57 |
| 10 | 0.708 | 0.1160 | 0.4978 | 0.0927 | 0.0245 | 79.6 | 4.10 | 8.56 |
| 20 | 0.549 | 0.1083 | 0.3406 | 0.1200 | 0.0166 | 53.3 | 4.24 | 8.01 |
- Total loss falls 3.0x, from 1.634 to 0.549. `l_action` and `l_contact` fall steadily. `l_pair_cons` dips and then rises slightly (0.159, 0.093, 0.120).
- Finiteness: the trainer logs only steps 1, 10 and 20. All three are finite, `status = OK`, and the job finished all 20 steps. Steps 2–9 and 11–19 were not logged, so 20/20 finite is inferred, not observed per step.
- Steady state is about **8.0–8.6 s/step**. ETA for 10,000 steps is **22.2–23.8 h** before eval, so the default `--time=18:00:00` is too short.
- Peak GPU VRAM is **not recorded**: the run emits no CUDA memory metric. The job did not OOM at `BATCH_SIZE=4` (2B = 8).
- Anomaly: `run_summary.optimizer_steps = 30` while `steps = 20`. Check before the long run whether this counts extra optimizer calls (for example, per param group, or warmup accounting).

## 5. Fail-closed GCS export
- `gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_smoke20_r5/vla_consolidated_bundle/` has 7 objects plus the tokenizer, 40.35 GiB in total.
- `model_consolidated.safetensors` is 43,326,076,308 B, sha256 `8a6f9fe7…a28f`, with 2,317 tensors and 72 GatedDeltaNet FP32 tensors.
- `geo_to_base_aligner.safetensors` (`learned_geo_to_base_se3_v1`, 186,651 params, sha256 `3b7844fc…cc4f`), `dtype_manifest.json`, `geo_to_base_config.json`, `model_config.json`, `action_norm.json`, `proprio_norm.json` and the tokenizer (3 files) are all present.
- The top-level `run_summary.json`, `train_log.jsonl`, `action_norm.json` and `proprio_norm.json` are present.

## Constraints honored
- I submitted once, after one dry run, and made no retries.
- I did not touch `174491` or `174492` and did not launch Stage-2.
- I made no writes to Orchard `/project` or `/home`, no code edits, no deletions and no Git.
- All gcloud calls went through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
