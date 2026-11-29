# Receipt: Orchard Spatial-V2 v1.1 Stage-2 20-step smoke (r3) — PASS

- Job `177068` (`a15_cot_aps2sm3`), partition `advanced`, 4x H100 80GB, node `orchard-community-0`; started 13:52:41Z, finished COMPLETED exit 0:0 after 13m03s (2026-11-29).
- Launch script: `/project/community/jjyeung/spatial_v2_launch/orchard_stage2_launch.sh`, SHA-256 `6a373bc8956320a7b86c2b78af792d7014e67aa9bfa16a08fc43ac952fe9b74d` (matches local `/scratch/jjyeung/orch_home_distill/spatial_v2/orchard_stage2_launch.sh`).
- Code: `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst`. The previous smoke sm2 (`177048`) failed at step 1 with `TypeError: create_causal_mask() missing 1 required positional argument: 'cache_position'`; this run does not hit that error.
- Submit fix: `sbatch --gres=gpu:4` fails with `--gpus-per-node and --gres=gpu are mutually exclusive`, because the script already sets `#SBATCH --gpus-per-node=4`. I submitted without `--gres`.
- Logs: `/project/community/jjyeung/spatial_v2_launch/logs/a15_cot_aps2sm3_177068.{out,err}`. Local copies of the small receipts: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/watch/sm3_artifacts/`.

## Admission criteria

| Criterion | Result |
|---|---|
| 20 optimizer steps, finite `loss/l_lm/l_geo/l_zhi/l_qmg/l_sf2` | PASS: 20/20 steps, all finite. Loss went from 9.609 at step 1 to 6.352 at step 20; `l_lm` from 2.088 to 0.300; at step 20 geo=3.168, qmg=4.680, sf2=0.454, zhi=0.303 |
| `trained_subsystems` nonzero | PASS: `{lm: true, geometry: true, slots: true, vla: false}`, `optimizer_steps=20` (bundle `model_config.json`) |
| `e05_matched_scenes > 0`, all 5 streams joined | PASS: e05_matched_scenes=213 (5476/5476 rows, 0 rejected); K1 233 captures; QMG masklets 208 captures / 2610 frames / 6437 rows; Habitat 120 clips; Dyn4D 400 clips (400 with tracks). Epoch stream mix: k1 151, hab 47, dyn4d 35 |
| `base_vision_trainable_params == 0`; step-0 `vision_lora_b_max_abs == 0.0` | PASS: 0; 0.0 |
| `base_vision_sha256` bit-identical at end | PASS: `f8f79e0e…c64987ed` at step 0 and at the end, match=True; LoRA-B max at end 7.74e-6 (training reached the vision LoRA) |
| Peak alloc and reserved < 72 GiB/rank | PASS on rank 0: peak allocated 54.05 GiB, peak reserved 70.75 GiB (weights 10.08, activations 38.91). The logs report rank 0 only; FSDP2 shards evenly. The reserved figure has only 1.25 GiB of margin under 72 |
| sec/step and 1,000-step ETA | Steady-state 13.95 s/step (0.0717 step/s, 2423 tok/s); step 1 took 37.4 s. 1,000 steps ≈ 3.87 h of training, plus ~6 min staging and ~5 min export/upload, ≈ 4.1 h wall time |
| Consolidated bundle export (no deadlock) | PASS: 2238 tensors, 72 FP32 GatedDeltaNet tensors, tokenizer saved, weights SHA-256 `fef99b597e2e28fadf24d1a937512c78afc0217ca7f693e7a37e72ad0688f9b9` |
| Isolated offline cold-reload parity | PASS under the script's gate: z_final max diff 0.0; logits max diff 0.125, inside the bf16 AMP tolerance of 0.15 and equal to one bf16 ULP at this logit scale. Logits parity is **not** exactly 0.0 |
| GCS upload verified | PASS: `gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_smoke20/` contains run_summary, config_summary, train_log, cold_reload_receipt and `consolidated_bundle/` (safetensors 43,278,447,980 B, size check verified, plus .sha256, dtype_manifest, model_config, tokenizer/) |

## Notes
- The analytical 4xH100 projection in `run_summary.json` gives 74.11 GiB/GPU; the measured value is lower (reserved 70.75 GiB).
- The last line of the cold-reload receipt is cut at 300 characters in the monitor output; the full JSON is in `sm3_artifacts/cold_reload_receipt.json`.

## Follow-on
- Full run submitted at once: job `177075` (`a15_cot_aps2v2`), STEPS=1000, RUN_TAG=s2_v11_full1000, GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final, USE_GAUGE_TWINS=0, SAVE_EVERY=0, SKIP_FINAL_SAVE=1.
- Full run healthy start: job 177075 started 14:08:42Z on orchard-community-0 and logged step 3/1000 at 14:13Z (loss 8.434, finite, peak allocated 54.05 GiB/rank, ~13.6 s/step at 0.074 step/s). Same joins as the smoke (e05_matched_scenes=213). ETA ≈ 18:15Z (13:15 ET, 10:15 PT) including export and upload. Logs: `/project/community/jjyeung/spatial_v2_launch/logs/a15_cot_aps2v2_177075.{out,err}`.
