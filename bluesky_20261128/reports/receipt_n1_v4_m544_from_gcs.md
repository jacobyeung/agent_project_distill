# Receipt: N1_v4 takes m544 from GCS (lane n1_v4_m544_from_gcs, 2026-11-30, trinity-2-18)

Tags: [V] verified this session by a direct read or run; [I] inferred.
Work dir: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/n1_v4_m544_from_gcs/` (99 MB). GCS read by this lane: under 1 MB. Nothing touched Orchard.

## Answer
- [V] The signed-off launcher reads this tar through environment overrides alone: `M544_TAR=<job-local concatenation>`, `M544_PRE=m544`, `M544_ART=m544/artifact.json`, `M544_ART_SHA=1d6eeb28...` (unchanged). The launcher's own `tar xf` names only `m544/full_weights` and `m544/artifact.json`, so `m544/heads.pt` stays in the archive, and its heads.pt guard checks the right path (`m544/heads.pt`).
- [V] The launcher cannot run a staging step, and the submit helper's payload `exec`s the launcher directly. Something must therefore download the parts inside the job before the launcher starts. That is the only wrapper: `orchard_submit_gcs_m544.sh`, the brief's helper with two insertions (a header comment and the staging function plus one call `m544_stage_from_gcs "$@"`, placed just before the payload's `trap - EXIT; exec bash <launcher>`). It deletes and alters no lines (`orchard_submit_gcs_m544.diff`: `28a29,32` and `112a117,266`, zero `<` lines). The signed-off code tar is not touched: the job still downloads it by sha256 `cc1aefc0...`, and this lane re-verified that sha.

## 1. Tar index (range reads only, 13 header reads, 6,656 B)
[V] `gs://cmu-gpucloud-jjyeung/q8/8865619b/469ddece_mstop.tar.part00..03-of-04` read as one stream: GNU tar (`ustar ` magic), 11 members, end-of-archive at 21,583,025,152; the remaining 7,168 B are record padding. Full TSV: `stage/n1_v4_m544_from_gcs/index/mstop_index.tsv`. Indexer: `scripts/index_tar_gcs.py`.

| member | size (B) | data offset | sha256 (source) |
|---|---|---|---|
| m544/ | dir | 512 | |
| m544/artifact.json | 11,474 | 1,024 | 1d6eeb28f51688c414cfe069d3d9da2f9308a4d8cc7b80261b14a5973c5f15ef (measured) |
| m544/full_weights/ | dir | 13,312 | |
| m544/full_weights/model-00004-of-00005.safetensors | 4,290,296,144 | 13,824 | dcb1b4d7bf4bdaabbe21b0a806ec77a30a1424f6a77321083aaf1fcd0aace60d (full_weights.json) |
| m544/full_weights/full_weights.json | 1,794 | 4,290,310,656 | 211ae87b0bb03bb0c3d43c1c1412e0f346591ab4ddc75b4d754de2740da0a302 (measured) |
| m544/full_weights/model-00001-of-00005.safetensors | 4,203,292,568 | 4,290,313,216 | 370aeee56b0c963d7e45d94949c9b7da141127605f8a79b6fba2ef4d475e387e (full_weights.json) |
| m544/full_weights/model-00002-of-00005.safetensors | 4,266,317,352 | 8,493,606,400 | 1874bffecaa0b43461cf2a1065a55b452eeba14a5bfce8739f8c4a45333669ed (full_weights.json) |
| m544/full_weights/model.safetensors.index.json | 67,691 | 12,759,924,736 | 0b9c264667c8a50283feffb73508c82b6e10b82e852ea4c98bf8adae78903b70 (measured = full_weights.json) |
| m544/full_weights/model-00003-of-00005.safetensors | 4,265,727,264 | 12,759,993,344 | 2e7dd63b1ff6f8e2b67269878500298234934d3cebf36c48e9374d7cfbbc1a98 (full_weights.json) |
| m544/full_weights/model-00005-of-00005.safetensors | 1,794,087,688 | 17,025,721,344 | e873690fd91e4c059a10b4453cc0d44322ecec1ea9ff2c6bcf0e248c4734fb36 (full_weights.json) |
| m544/heads.pt | 2,763,214,343 | 18,819,809,792 | 8bb5e151... (artifact.json record; not fetched) |

- [V] There is no config.json and no tokenizer in the tar, and m.tar had none either. The launcher copies them from `BASE_HF_DIR` (Qwen3.5-9B c2022362), as it did for the sealed N1 v3 run.
- [V] Safetensors headers were range-read for all 5 shards (`index/safetensors_headers.json`, script `scripts/safetensors_headers_gcs.py`). They hold 760 tensors, all BF16. Every name maps to its shard in the index, the name set equals the index's weight_map, and 8 + header + data = member size for every shard. The 2026-11-16 header check of m.tar recorded the same structure: 760 tensors with 48 F32->BF16 differences from base.
- [V] Part metadata (`gcloud storage ls -L`): every part is 5,395,758,080 B. MD5 (base64): `Xi20/vGu9vdj15wMHN+O6g==`, `SC1jCb+r3+hOIxmdQf/RJw==`, `pee0rwP+yLJnYro5Y5c1OA==`, `2zzgIpB5yO/jWVnCfIHnDw==`. CRC32C: `0+WnTw==`, `ptnNeQ==`, `PvZ96A==`, `mHnBdg==`. Created 2026-11-14T14:04Z.
- Small members saved under `small_members/`: `artifact.json`, `full_weights.json`, `model.safetensors.index.json`.

## 2. Decision and the tie to the sealed baseline
- [V] `artifact.json` in this tar has sha256 `1d6eeb28...`, the launcher's pinned `M544_ART_SHA`, so the launcher's own check passes unchanged.
- [V] Hash chain inside the artifact:
  - `artifact.full_weights.sha256 = 211ae87b...` equals the measured sha256 of `full_weights.json`.
  - `full_weights.json` lists sha256, bytes and tensor count for all 5 shards plus the index sha. The listed bytes equal the tar member sizes, and the listed index sha equals the measured index sha. Totals: 18,819,721,016 B and 760 tensors.
  - `artifact.source_seal.archive.sha256 = 845b1789...` equals the sha256 of `/data3/jjyeung/distill_src_archive/t_b01ce449beffe35b.tar` (792 entries, no weights or artifact inside).
- [V] The sealed N1 v3 run (`nav_e2e_N1_10pct_s17_k2500`, job 177539) reached `TRAIN_COMPLETE` through this same launcher block, so it passed the `1d6eeb28` artifact check. Its `run_summary.json` does not record shard hashes.
- Strength of the tie:
  - [V] After a successful in-job staging, the shards fed to N1_v4 are byte-for-byte the shards that artifact `1d6eeb28` certifies.
  - [I] Whether m.tar's shards (used by sealed B1/N1 v3) also matched those hashes is not provable now. The launcher never hashed shards, and m.tar is gone. It is very likely: m.tar was a repack of the same export, its header check gives the same 760-tensor/BF16 structure, and the record (RECOVERY_MAP_2_18_OUTAGE_20261115.md:33, OFFICIAL_VSI_DIRECT_STEP544_20261115.md) treats this GCS export as step 544.
- The staging step makes the tie stronger than the old path: the old launcher checked only artifact.json, while staging also hashes every shard and the index.

## 3. Staging step
- `scripts/stage_m544_from_gcs.sh` (sha256 `a76499d5...`) defines `m544_stage_from_gcs`. It is inlined byte-identical into `orchard_submit_gcs_m544.sh` (sha256 `688d689b40680e26d5a6c4396819f2485b29e880e19dd02de7420b098e06cf41`), built by `scripts/build_submit_helper.py` from `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh` (sha256 `fd431f55...`, the helper the current brief uses).
- It runs only when `M544_GCS_PREFIX` is set and the arm is N1 (positional `$1`, else `ARM`). Otherwise the helper behaves exactly like the original.
- Steps:
  1. Refuse unless `/tmp` has room for the tar (21 GiB) plus the launcher's 250 GiB, i.e. 271 GiB free.
  2. Check `ls -L` Content-Length and MD5 of each part against pinned values.
  3. Stream the 4 parts in parallel (`gcloud storage cat | dd oflag=seek_bytes seek=i*PART conv=notrunc`) into one file, `/tmp/orch_<job>/m544/mstop.tar`, so no separate concatenation copy is needed. Check the total size.
  4. Re-read each part's byte range from disk and compare its MD5 with the pin.
  5. Check that `tar -tf` equals the pinned 11-member list. This catches a heads.pt or any extra member anywhere.
  6. Make one `tar --to-command` sha256 pass over `artifact.json` and `full_weights/*`, and compare the results with the pinned shas.
  7. Check with grep that artifact.json names the full_weights.json sha and that full_weights.json names each shard sha and the index sha.
  8. Export the 4 overrides and print `M544_STAGE_OK` plus every hash to the job log (and `M544_STAGE_RECEIPT.txt`).
- Any failure prints `M544_STAGE_REFUSED: ...` and exits 5 before the launcher starts. The payload's EXIT trap still flushes the live log.
- [V] Every pinned value equals what this lane read from GCS: member list = index, member shas = artifact chain, MD5s = `ls -L`.

## 4. Self-test (trinity-2-18)
[V] `bash -n` passes on the staging lib, the new helper, the dry-run payload and the test scripts.

Fixtures (`selftest/make_fixture.sh`) are tiny GNU-format tars with the real 11-member order, split into 4 equal parts, served by a fake `gcloud` (`selftest/fakebin/gcloud`; it supports `ls -L`, `cat` and `cp`, and can flip a byte in transit). The launcher's N1 block (lines 354-392 of the signed-off `orchard_train_nav_vla.sh`) was copied out verbatim to `selftest/launcher_block_N1.sh` (diff-verified). Runner: `selftest/run_all.sh`; output: `selftest/run_all_latest.txt`, logs in `selftest/runs_20261130T211652Z/`.
```
PASS t1_pass_env_arm (rc=0)            staging OK -> launcher block OK; INIT_CKPT = base config/tokenizer + 5 shards + m544 index + full_weights.json + student_artifact.json
PASS t1b_pass_positional (rc=0)        ARM=N0 env but positional N1 -> stages, as the launcher would read it
PASS t1c_heads_not_extracted           no heads.pt in m544_extract or INIT_CKPT
PASS t1d_weights_equal_src             every INIT_CKPT shard/json byte-equal to the source; student_artifact.json byte-equal
PASS t2_arm_n0_skips (rc=0)            ARM=N0: "nothing to stage", no overrides exported
PASS t3_replaced_objects_md5 (rc=5)    GCS objects replaced (artifact differs), pins unchanged -> refused at GCS MD5
PASS t3b_artifact_sha_wrong (rc=5)     part pins updated to the replaced objects -> refused at member sha256 (artifact)
PASS t3c_launcher_wrong_sha (rc=4)     launcher block alone, artifact sha != M544_ART_SHA -> "REFUSED: m544 artifact sha"
PASS t4_heads_in_fw_staging (rc=5)     tar with m544/full_weights/heads.pt -> refused at member list
PASS t4a_heads_in_fw_listpin_swapped (rc=5)  same tar, member-list pin swapped too -> refused at member sha256
PASS t4b_heads_in_fw_launcher_alone (rc=0)   launcher block alone copies full_weights/heads.pt into INIT_CKPT (gap the staging closes)
PASS t4c_launcher_heads_guard (rc=4)   launcher block alone with M544_ART=m544/heads.pt -> "REFUSED: heads.pt extracted"
PASS t5_corrupt_in_transit (rc=5)      one byte flipped in part02 during cat -> refused at on-disk MD5
PASS t6_free_space_default (rc=5)      default 250 GiB margin on this node's 32 GB /scratch -> refused
PASS t7_existing_tar_refused (rc=5)    pre-existing staged tar -> refused
FAILED_CASES=0
```
- [V] Dry run of the new helper, piped exactly as the brief pipes it (`ORCH_SUBMIT_DRY_RUN=1 ... bash -s train_nav < orchard_submit_gcs_m544.sh`): rc 0, with the same sbatch flags as the original. The payload passes `bash -n`, the staging block is embedded byte-identical, and the call sits right before `trap - EXIT; exec`.
- [V] End-to-end payload test copy (`selftest/e2e_payload/payload_testcopy.sh`). Only three things are substituted: `W`, the `/project` gcloud-config copy, and the final `exec`, which becomes `exec env`. The real code tar was fetched through the fake gcloud and passed its sha256 check. Staging reported `M544_STAGE_OK`, and `M544_TAR`/`M544_PRE`/`M544_ART`/`M544_ART_SHA` are present in the environment of the exec'd process. With ARM=N0, staging skips.

## 5. Cost
- Disk: [V] +21,583,032,320 B (21.6 GB) on job-local `/tmp` for the staged tar, plus a few KB of receipts. Peak m544 footprint: 21.6 (tar) + 18.8 (launcher extract) + 18.8 (INIT_CKPT copy) = 59.2 GB, against 37.6 GB when m.tar sat on /project. The staging refuses unless `/tmp` has 271 GiB free at job start.
- Time: [I] 2-7 min extra at job start.
  - Download: 21.6 GB in 4 parallel streams. GCS->Orchard throughput is unmeasured; at 100-400 MB/s aggregate this takes 1-4 min.
  - MD5 read-back: 4 x 5.4 GB in parallel; md5sum runs at 0.66 GiB/s per core on trinity-2-18, so about 10 s.
  - sha256 pass: 18.8 GB sequential at 1.42 GiB/s, about 15 s plus tar read.
  - `tar -tf` and meta extraction: seconds.
  - The launcher's own extraction now reads local disk instead of /project, which may save some of this time.

## 6. Open risks / not checkable without Orchard
- [I] Content hashes of the 5 GCS shards are not yet measured. That needs the full 21.6 GB, beyond this lane's 500 MB cap, so the job does it in step 6. The headers, sizes, part MD5 metadata and the artifact chain are verified.
- [I] Orchard node specifics are unchecked:
  - `/tmp` free space (must be at least 271 GiB).
  - GCS throughput.
  - coreutils `dd` supporting `oflag=seek_bytes` / `iflag=skip_bytes,count_bytes` (coreutils 8.16 or later; RHEL8 ships 8.30).
  - GNU tar `--to-command` / `--occurrence` (present in tar 1.30 here; the m.tar path already relied on GNU tar).
- [I] The launcher still defaults to other `/project` paths that the wipe may also have hit: `ENV_BIN=/project/community/jjyeung/45e92888780e/envs/e_sv/bin`, `BASE_HF_DIR=/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c2022362...` (config/tokenizer source), and the gcloud config `/project/community/jjyeung/gcloud` that the submit helper copies. If any of them is gone, the job fails before or after staging. Check them in the preflight `ssh orchard` when the author clears Orchard.
- [V] The launcher's heads.pt guard checks only `$M544_PRE/heads.pt` (t4b). The staging's exact member list closes this gap for this tar.
- [I] The new helper and this work dir live on `/scratch`, where the 7-day cleaner can remove untouched files. If the launch slips past about 2026-12-07, copy `orchard_submit_gcs_m544.sh` (and `scripts/`) to `/data2` with a throttled copy first, and check its sha256 `688d689b...` before submitting.
- Stray test file: [V] 1.8 MB under trinity-2-18 local `/tmp/orch_999001/m544/`, written by the first e2e run before the stage dir followed `W`. Left in place (no deletions).
- Audit needed: a hostile read (different model family) of `scripts/stage_m544_from_gcs.sh` and `orchard_submit_gcs_m544.diff`. The diff is two insertions, and the payload is otherwise identical to the helper the brief already uses.

## Files
- New brief: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/briefs/brief_orchard_nav_n1_v4_full2500_gcs_m544.md`. It differs from the old brief only in the m544 source: the title tag, the context sentence, the helper path and sha check, the `M544_GCS_PREFIX` export, and a pre-step-1 `M544_STAGE_OK` log check.
- Helper: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/n1_v4_m544_from_gcs/orchard_submit_gcs_m544.sh`; diff: `.../orchard_submit_gcs_m544.diff`.
- Staging lib, indexer, header reader, builder: `.../stage/n1_v4_m544_from_gcs/scripts/`.
- Index and small members: `.../stage/n1_v4_m544_from_gcs/index/`, `.../small_members/`. Sealed N1 v3 summary: `.../sealed_n1v3/`.
