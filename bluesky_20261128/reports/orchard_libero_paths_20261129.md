# Orchard LIBERO paths (read-only lookup, 2026-11-29)
P=/project/community/jjyeung/45e92888780e (Orchard /project)
- Subset JSONs: $P/kit/subsets/{d1_s0,d5_s0,d50_s0}.json and libero_{10,goal,object}_d*_s0.json; unprefixed d5_s0.json (spatial) is SUBSET_JSON.
- Job 176727 (B0, d5_s0, 10k steps, seed 17) trained on /tmp/vll_176727/data/lerobot/libero_spatial_d5_s0_lerobot (50 ep, 6281 frames); the subset is built from the full LeRobot set by kit/build_subset.py. /tmp is gone, so the d5_s0 LeRobot dir needs rebuilding.
- Full LeRobot data: $P/data/lerobot/libero_spatial_no_noops_1.0.0_lerobot (also 10/goal/object). Full HDF5: $P/data/hdf5/libero_spatial/*_demo.hdf5.
- Cached d5_s0 tar: $P/dl/where_cache_d5_s0.tar.gz (a where-cache, not the dataset).
- LIBERO_MASTER_ROOT=$P/src/LIBERO-master; LIBERO_PLUS_ROOT=$P/src/LIBERO-plus-main (tarballs in $P/dl/LIBERO.tar.gz, LIBERO-plus.tar.gz); starVLA at $P/src/starVLA-985c.../ and starVLA-pilot.
- LIBERO config (datasets, assets, bddl, init_states): $P/cfg/libero/config.yaml and $P/cfg/plus/config.yaml.
- Envs: $P/envs/e_sv (training, starVLA), $P/envs/e_lb (LIBERO MuJoCo closed-loop; inferred from the freeze files, vl_env.sh not read), $P/envs/e_tool. osmesa at $P/osmesa.
- Eval scripts: $P/kit/eval_plan.sh RUN_DIR OUT_DIR STEPS (sources kit/vl_env.sh), kit/eval_ckpt.sh, kit/vl_server.py, kit/vl_eval.py, kit/plus_camera_ids.json. Training script: $P/bind/train_b0_gcs.sh.
- GCS gs://cmu-gpucloud-jjyeung/vla_libero/ holds only B0/B1 run dirs (B0_spd5_s0_s17_k10_j176727 has pytorch_model.pt ~19 GB) and code/. NO libero_spatial dataset tar in GCS.
- Writes made: none on Orchard; 3 batched read-only SSH calls (task said 1).
