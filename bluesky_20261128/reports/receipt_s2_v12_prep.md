# Receipt: `s2_v12_lm` Stage-2 redo, prepared and submitted HELD (lane `spatial_v2_v11/s2_v12_prep`, trinity-2-18)

Written 2026-12-01 ~06:46 ET. Orchard job **178405** (`a15_s2_v12`) sits in the queue PENDING with reason `JobHeldUser`, submitted 06:39:08 ET. The orchestrator releases it (`scontrol release 178405`). This lane never holds or releases anything.

## 1. What changes, from the code
Code tar `spatial_v2_code_v11.tar.zst` (sha256 `f22c174e…7b6`, fetched from GCS and verified). The tar's `orchard_stage2_launch.sh`, `stage2_data.py`, `train_stage2.py`, `stage2_model.py`, `data_k1_local.py`, `config.py` and `manifests/dev_twins_30_scenes.txt` are byte-identical to `/scratch/jjyeung/repo_distill_push/spatial_v2/`. The repo's `orchard_submit_gcs.sh` differs from the tar's copy only by an added `eval_nav` case. It is the copy 177941 was piped from (modified 2026-11-29 22:06 ET, before 177941), and the job payload it generates is byte-identical to the payload decoded from 177941's `sacct` SubmitLine.
- **Rows file.** `GCS_E05_URI` names the QA rows file. The launcher copies it to the fixed local name `…/data/e05_v2_all_verified.jsonl`. Neither the launcher nor the trainer has an expected hash or an expected row count for it, so no setting follows from the new file. The start-up check is the trainer's `[Stage-2 Join Receipt]` line.
- **Excluded scenes.** `load_clean_e05_traces` runs `Stage2RoomExclusionGuard.assert_room_allowed_for_train` on every row, and any hit raises. That guard covers the lab blocklists, not dev_twins. Stage-2 has no dev_twins option, so the exclusion lives in the file.
- **Fields.** `verify_e05_v2_capture_join` requires `canonical_scene`/`canonical_room`/`dataset`, `exclusion_sha256` (= `a86f177c…`), `contact_frames_1idx`, `prompt` and `gt_solver.canonical_answer`, and refuses top-level `instance_id`. `__getitem__` then encodes only `format_frame_index_prompt(prompt)` + `<answer>{canonical_answer}</answer>` (`encode_e05_student_qa`). No teacher-trace field is read, which confirms the data lane's claim from the code.
- **Settings.** The redo differs from 177941 only in `RUN_ID`, `GCS_E05_URI`, `GCS_OUT_URI`, `GCS_LIVE_LOG_URI`, the job name, `--time=08:00:00`, and the brief-ordered `--hold --no-requeue`. The full table is in `logs/s2_v12_lm_submit.txt`.

## 2. CPU proof: job 178404 (preempt, 16 CPU, no GPU, COMPLETED 0:0 in 1 min 14 s)
The probe used the launcher's own fetch commands and the Stage-2 loader's own classes, with no model.
- **Inputs.** The code tar hash matched both its sidecar and the pinned `f22c174e`. The rows file hash matched `42678fed…4792` (7,289 lines). The K1 bundle hash matched its sidecar `069d04a0…`, and the Stage-1B masks were staged as the launcher stages them.
- **Dataset.** `Stage2SpatialDataset` was built with the run's settings (16 views, 20×20, SEQ_LEN 512, seed 17, random subsample, masks on).
- **Join and guard.** Join: `total 7289, matched 7289, rejected 0, matched_captures 202, geometry_only 31`. The guard ran on all 7,289 rows with 0 hits (digest `a86f177c…`).
- **dev_twins.** All 30 scenes are in the split. With the same-room sibling `arkitscenes/47331878`, 31 captures are covered, and **0 rows** sit on them.
- **All rows.** For all 7,289 rows the contact frames are selectable (valid pose and depth): 0 failures. With the sampled frame line every row encodes at SEQ_LEN 512 with no truncation and 0 failures (longest 166 tokens).
- **Built examples.** `__getitem__` built 4 rows from each of the 15 families into full training examples: 60/60. The supervised tokens decode to the row's own `<answer>…</answer>`, and RGB and depth are finite.
- Decisive line: **`S2V12_DATA_OK rows=7289`**. Full log: `logs/s2_v12_prep/probe_job_178404.log`.
- **Expected start-up line:** `k1_captures=233 e05_matched_rows=7289 e05_matched_captures=202 qmg_mask_k1_matched_captures=208 qmg_mask_k1_matched_rows=6437` (177941 read 233 / 5476 / 213 / 208 / 6437).

**What stays unproven until start-up.**
- The Habitat and Dyn4D streams (inputs unchanged from 177941), model load, FSDP and the GPUs.
- The trainer's own print of the join receipt.
- **The job does not verify the rows file's hash.** It stages whatever object sits at the URI when it starts. The object's generation at submit is `1796124577131419` (md5 `RTW4FrDJ2YzT1BiiZHw5Sw==`). Overwriting it before release would go unnoticed except through the row count.

## 3. Submission (self-checked dry run first)
- **Script:** `stage/s2_v12_prep/submit_s2_v12_lm.sh`. It unsets every variable the helper and the launcher read, exports the settings, and carries the helper inline. In dry mode it shadows `sbatch`.
- **Dry-run check:** `selfcheck_dry_s2_v12_lm.sh` printed `SELFCHECK_PASS`. Its first stdout line was `DRY RUN (not submitted):` and no new job appeared.
- **sbatch line:** `sbatch --parsable --job-name=a15_cot_aps2v2 --partition=advanced --qos=adv_4gpu_qos --nodes=1 --ntasks=1 --mem=512G --gpus-per-node=4 --cpus-per-task=32 --time=18:00:00 --output=… --error=… --export=ALL -J a15_s2_v12 --time=08:00:00 --hold --no-requeue --wrap <3586-byte wrap>`. The later `-J` and `--time` win, as they did in 177941.
- **`scontrol show job 178405`:** PENDING/JobHeldUser, Priority 0, Requeue 0, TimeLimit 08:00:00, advanced/adv_4gpu_qos, account mt01, ReqTRES `cpu=32,mem=512G,node=1,billing=164,gres/gpu=4`. This equals 177941's ReqTRES.

## 4. Watchdog
- **Process:** `watch/s2_v12_lm_watch.sh loop`, pid **2254199** (`setsid nohup`), status file `logs/s2_v12_lm_watch_status.txt`. The first line arrived at 06:40:24 ET: `job=PENDING/PENDING|JobHeldUser`.
- **Cadence:** every 5 min while held or pending, every 1 min for the first 30 min of RUNNING, then every 5 min, and every 1 min while an ALARM is active.
- **Each line:** state, node, step/1000, rate, `lm` loss, process memory (rank-0 host+child RSS), cgroup accounting (reported only, and labelled as including file cache), peak VRAM, and the start-up QA row count against 7,289.
- **Alarms:** process memory above 64 GiB, QA rows ≠ 7,289, a staged rows URI other than the expected one, an error signature, no first step within 40 min of RUNNING, no new step for 15 min, two ssh failures in a row, or missing `/project` files. The cgroup figure's rise at each save never alarms.
- **Ending:** it ends with `WATCH_EXIT … sacct_state=…` and never acts on the job. Its parsing was tested against 177941's live log, which read 229 GiB cgroup with no alarm and gave the right start-up line.

## 5. Stage-3 on the new parent (written, not submitted)
- **Script:** `stage/s2_v12_prep/submit_s3_v12b_cov.sh`, with placeholders `__S2_V12_BUNDLE_URI__` and `__S2_V12_BUNDLE_SHA256__`.
- **Settings:** as 178221 (`WARMUP_STEPS=30 FREEZE_QWEN_VISION=1 EXCLUDE_DEV_TWINS=1`, launcher defaults otherwise, job name `a15_s3_final`), except `RUN_ID=s3_v12b_cov`, `STEPS=1000`, `GCS_E05_URI=…/e05_v3n_r2_all_verified.jsonl` (GCS sidecar `fdeba519…656a`), `EXPECT_E05_ROWS=7289`, the bundle URI and hash, `GCS_OUT_URI=gs://…/spatial_v2/s3_v12b_cov` and live logs `…/orchard_live_logs/s3_v12b_cov` (both empty), and `--time=06:00:00`.
- **Submit guards:** submit mode refuses unfilled placeholders, stand-ins, the `s2_v11_final` URI and the `5529a5a3…` hash. Both refusals were tested.
- **Dry run:** `selfcheck_dry_s3_v12b_cov.sh` used the `s2_v11_final` bundle and `5529a5a3…` as stand-ins and printed **`SELFCHECK_PASS`** (sbatch `… -J a15_s3_final --time=06:00:00`, 4 GPU, 512G, advanced/adv_4gpu_qos, no new job).
- **Hash source:** fill the hash from the new parent's `consolidated_bundle/dtype_manifest.json` `weights_sha256`, which must equal the `.sha256` sidecar.

## 6. Did not match the design or the brief
- 177941 had neither `--hold` nor `--no-requeue`. Both are added because the lane brief orders them. No training setting differs.
- `matched_captures` is 202, not 213. The 31 dev_twins and sibling captures now train geometry only (31 geometry-only captures against 20 before).
- The design's `EXPECT_E05_ROWS` concept has no Stage-2 counterpart. The count is checked only by the watchdog and by eye at start-up.

## Files
- `stage/s2_v12_prep/`: `submit_s2_v12_lm.sh`, `selfcheck_dry_s2_v12_lm.sh`, `dry_s2_v12_lm.out`, `payload_177941.txt`, `payload_s2_v12_dry.txt`, `s2_v11_177941_submitline_and_env.txt`, `submit_s3_v12b_cov.sh`, `selfcheck_dry_s3_v12b_cov.sh`, `dry_s3_v12b_cov.out`, `probe/` (probe body, Python and submit script), the extracted code tars.
- `logs/s2_v12_lm_submit.txt`, `logs/s2_v12_prep/probe_job_178404.log`, `logs/s2_v12_lm_watch_status.txt`, `watch/s2_v12_lm_watch.sh`.
