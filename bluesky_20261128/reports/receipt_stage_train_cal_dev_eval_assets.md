# Receipt: r2rce_train_cal_dev_eval_assets.tar.zst (2026-11-30)
- GCS: gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval_assets/r2rce_train_cal_dev_eval_assets.tar.zst (+ .sha256)
- Bytes: 437,475,309 (local = remote). sha256: cb47340c14156791dcba8487df1811b2b2f0913b5ae8c4d34cf96131ebe375c8
- Entries: 55. Packed on trinity-2-28 with --numeric-owner --owner=0 --group=0, zstd -3 -T4; no __pycache__/.pyc.
- Contents: navrun/{navrun,configs,pyproject.toml,README.md}, navrun/out/lists/train_10pct_s0.json (source of the 84 ids), navrun_inputs/refs/r2r_vlnce/R2R_VLNCE_v1-3/train/train.json.gz, navrun_inputs/scenes/mp3d/ for exactly 1LXtFkjw3qL 5q7pvUzZiYa 7y3sRwLe3Va VFuaQ6m2Qom VLzqgDo317F (.glb + .navmesh). No val_unseen scenes, no other training scenes.
- train_cal_dev = train_10pct_s0 ids in those 5 scenes (17+15+20+15+17 = 84).
- Local check (2-28, extracted to /tmp/verify_train_cal_dev_local, nav_habitat024 python): load_split("train") = 10819 eps; 84/84 resolve to existing .glb. zstd|tar rc 0/0.
- GCS check: single-stream upload via gcloud_orchard.sh (pv -L 7m, 2-18); remote bytes match; re-download sha256sum -c OK; zstd -dc | tar -tf rc 0/0.
- train_gt.json.gz not included (load_split("train") does not need it). Nothing existing on GCS touched.
- Scripts/logs: bluesky_20261128/stage/eval_assets_caldev/{build_caldev_on_2_28.sh,upload_caldev.sh,upload.log}
