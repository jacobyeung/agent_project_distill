# Receipt: orchard_restore (2026-11-30, run from trinity-2-18)

Times are ET (EST, UTC-5), with UTC in brackets. [V] means verified by command output; [I] means inferred.
The runtime was restored in place at `P=/project/community/jjyeung`, with `V=$P/45e92888780e`. The kit copy on Orchard is `$P/restore_kit_20261130/kit/`; its logs are in `$P/restore_kit_20261130/logs/`. The batch scripts and raw outputs on Trinity are in `bluesky_20261128/logs/orchard_restore_20261130/`.
Every ssh call was a plain `timeout N ssh orchard 'bash -s' < script`, with no ControlPath of my own. Each call exited; locally `pgrep 'ssh orchard'` came back empty at 16:43. In steady state I held 1 polling session per minute plus at most 1 working session, so never more than 2 at once. The login node showed 16 `sshd: jjyeung@notty` sessions at 16:43; most of them belong to other pollers.
Traffic through Trinity totalled about 0.15 MB: one 23 KB bundle (kit plus gcloud config), plus scripts and outputs.

## Phase 1: minimum for Stage-2 and navigation (MIN_READY sent 16:41 [21:41Z], 11.5 min after start)

| Step | Command | Result | Elapsed |
|---|---|---|---|
| Preflight | `pre1.sh` (one batch) | [V] `$P` was empty (mtime 10:21:09). `/project/community` is at 25% (7.6 TB free). `/home` is at 99% and **our home is over quota**: gcloud logging and `mkdir` both return EDQUOT. `squeue` showed only 174491/174492. `gcloud` 594.0.0 is at /usr/bin; zstd, gcc, tmux and python3.12 with pip are present; HF and the PyTorch index are reachable. | 16:30, under 1 min |
| Kit + gcloud | `stage1.sh`: base64 tarball (23,244 B, sha256 518442b8...) extracted to `$P/restore_kit_20261130/`, then `cp -a gcloud_cfg $P/gcloud` and `chmod -R go-rwx` | [V] `$P/gcloud` was restored (logs/ excluded, about 60 KB). Account `jjyeung@andrew.cmu.edu`. `gcloud storage ls .../spatial_v2/stage2_data_v1/` ran rc=0 from a copy of the config. | 16:31, under 1 min |
| Second copy in home | `mkdir ~/orch_gcloud_backup_20261130` | [V] **FAILED with EDQUOT** (home is over quota). Orchard has no `/scratch`. The only copies are `$P/gcloud` and `$P/restore_kit_20261130/{gcloud_cfg,restore_bundle.tgz}`, all on the same filesystem. | |
| Build | `run_phase.sh p1_build uv env_sv qwen` (nohup setsid, nice 10, login node) | [V] uv 0.13.3 (pip bootstrap), CPython 3.10.22, e_sv, and Qwen at c2022362 were built. rc=0. | 16:31:25 to 16:36:50 (5.4 min) |
| Verify | `verify_p1.sh` | [V] With setuptools added (see Differences), the kit e_sv import check passed with `VERIFY_CPU_ONLY=1`. Qwen has 4/4 shards, 19.31 GB, and 775/775 tensors in the safetensors headers; AutoConfig gives `qwen3_5` and AutoTokenizer loads with 248,077 tokens. Kit `gcloud_check` passed. The Stage-2 dry run (`ORCH_SUBMIT_DRY_RUN=1` plus the brief's env, with `sbatch` shadowed by a stub that refuses) ran rc=0 and submitted nothing: `GCS_CODE_TAR=.../stage2_data_v1/spatial_v2_code_v11.tar.zst` (342,211 B, exists), `--mem=512G`, advanced/adv_4gpu_qos. | 16:40 to 16:41 |

## Phase 2: everything else and the GCS pack

| Step | Command | Result | Elapsed |
|---|---|---|---|
| Build | `run_phase.sh p2_build env_lb libero_src libero_data osmesa kit_pins` | [V] e_lb was built. The LIBERO and LIBERO-plus tarball sha256 values **match** the 2026-11-11 records. LIBERO data: spatial@bf14d625 (pinned), 10@e1a223d3, goal@222cf888, object@15657dac. **osmesa phase FATAL**: conda-forge `mesalib` resolved to 26.3.1, which has no libOSMesa (Mesa dropped OSMesa in 25.1). | 16:41:21 to 16:51:08 |
| OSMesa fix | `osmesa_fix.sh`, `osm_fix2.sh` | [V] Created a new prefix `V/osmesa/env_m250` (`mesalib=25.0` resolved to 25.0.5, plus libllvm20). Linked `libOSMesa*` and `libLLVM-20*` into `V/osmesa/lib`, and linked the 4 libraries it could not find (`libSPIRV-Tools.so`, `libiconv.so.2`, `libicuuc.so.79`, `libicudata.so.79`). After that, ldd reports nothing missing. No existing file was overwritten: the 26.3 env and its links stay, and same-name libraries were skipped. `st/gl=osmesa`, `st/osmesa` written by hand (the kit's own success step). | 16:52 to 16:55 |
| e_lb fix | `lb_fix.sh` | [V] Added `future==1.0.0`, because bddl 1.0.1 imports `future.utils`. The LIBERO-Spatial task-0 frame then rendered under OSMesa (mean 120.53, 50 init states). | 16:54 |
| kit_pins | kit phase | [V] `d5_s0.json`: 50 episodes / 6,281 frames match the dataset. **`plus_camera_ids.json` is byte-identical** (sha 9be97c3a...). Shim installed. | 16:56 |
| verify + pack job 177947 | `vp_job.sh` (general, 1 GPU, 16 CPU, 96G, 3 h, kit-directed) | [V] Qwen LFS sha256 matched for all 4 shards and tokenizer.json. e_sv passed on GPU and e_lb passed. The LIBERO render passed. **The LIBERO-plus render failed** (`No module named 'wand'`), so the job skipped pack. | 17:02 to 17:04 (2 min) |
| LIBERO-plus fix | `wand_fix.sh`, `skimage_fix.sh`, `plus_cam.sh` | [V] The original `kit/shims/` held a `wand/` directory (listing in `logs/vla_libero_eval_smoke_ms2/shim_sitecustomize.txt`), but its contents were never recorded. I rebuilt it as a stub ([I] reconstruction): any call raises, and it is only reached by the Sensor-Noise motion blur. Added `scikit-image==0.21.0` ([I] version chosen for numpy 1.24.4). Task 0 of LIBERO-plus needs the separate `Sylvest/LIBERO-plus` assets.zip, which is not restored. **Camera-viewpoint tasks 608 and 609 render** (means 111.91 and 112.53); those are the only LIBERO-plus category the eval uses. | 17:05 to 17:09 |
| verify + pack job 177956 | same `vp_job.sh` | [V] SHA_OK for 5 of 5 files. `VERIFY e_sv OK` with `torch.version.cuda 12.4` and a CUDA smoke on an H100 80GB. `VERIFY e_lb OK`. Kit pins OK. OSMesa renders: LIBERO task 0 and LIBERO-plus task 608. gcloud OK. `VERIFY_RC=0` at 17:11:51. Pack (zstd -3, node /tmp is 5.9 TB) and `PACK_TO_GCS=1` upload with `--no-clobber`: `PACK_RC=0` at 17:18:38 [22:18:38Z] | 17:09:53 to 17:18:45 (8.9 min) |

## On GCS: `gs://cmu-gpucloud-jjyeung/orchard_runtime/`
[V] Listed at 17:20 with `gcloud storage ls -l -r`: 8 objects, 20,623,389,893 B (19.21 GiB). Every size equals the local pack file in the job's `/tmp`.

| Object | Bytes | sha256 (from the `.sha256` sidecar, computed before upload) | Contents |
|---|---|---|---|
| `orchard_runtime/e_sv/e_sv.tar.zst` | 2,661,056,761 | 2ed163b0a6bbf5be670dcde36add36baf94801545868bb54a51ac497ce7cc48b | `envs/e_sv`, `envs/e_sv.freeze.txt`, `py/` (rooted at `V`) |
| `orchard_runtime/e_lb/e_lb.tar.zst` | 606,732,805 | 9e163a8aeba074698e16078c98c8e198ebff70fa3c90623b29ace990d7ce0e65 | `envs/e_lb`, `envs/e_lb.freeze.txt`, `py/` (rooted at `V`) |
| `orchard_runtime/qwen35_9b/qwen35_9b.tar.zst` | 15,052,323,643 | f43ae1fc531c28d6e3fedebaf9db3d32dd8cd2e1a301d28c34e2265570bda760 | `cache/hf/hub/models--Qwen--Qwen3.5-9B` + `cache/hf/hub/blobs` (rooted at `P`) |
| `orchard_runtime/libero_kit_data/libero_kit_data.tar.zst` | 2,303,276,352 | 0ee1c2951454fb8aa017cb3d9d1e2bf8fec1a58e40dc95fee2943e6e9d3c5bd5 | LIBERO-master, LIBERO-plus-main, `cfg`, `kit`, `st/gl`, `osmesa/`, `data/lerobot` (4 suites), `data/hdf5` (rooted at `V`) |

Each `.sha256` sidecar (79-90 B) sits next to its tar. The venv tars hold absolute paths: extract `e_sv`/`e_lb`/`libero_kit_data` under `/project/community/jjyeung/45e92888780e`, and extract `qwen35_9b` under `/project/community/jjyeung`. The gcloud config is deliberately not on GCS.

## Differences from the audited kit (all recorded in the kit files on Trinity and on Orchard)
1. `e_sv_requirements.txt`: added `setuptools==80.9.0`. triton 3.2.0 fails to import without it, and uv venvs are not seeded with it.
2. `e_lb_requirements.txt`: added `future==1.0.0` (bddl dependency) and `scikit-image==0.21.0` (LIBERO-plus `env_wrapper`).
3. OSMesa: kit default changed to `OSMESA_CONDA_PKGS="mesalib=25.0 zlib expat"`, and the kit's link list now includes `SPIRV-Tools, iconv, icu`. On Orchard the working build is `V/osmesa/env_m250`. `V/osmesa/env` (26.3, no OSMesa) remains, and `osmesa/lib` mixes links into both. The pack now tars all of `osmesa/` instead of only `osmesa/lib`, so no link dangles.
4. Qwen pack: huggingface_hub 1.33 stores the large blobs in a shared `cache/hf/hub/blobs/<xx>/` store, and `models--Qwen--Qwen3.5-9B/blobs` holds only symlinks; `du` on the model directory therefore reads 10 MB. The pack line now also tars `cache/hf/hub/blobs`.
5. Verify: for LIBERO-plus, `render_check.py` takes a task id and the kit renders the first camera-viewpoint task instead of task 0. `kit_pins` installs the `wand` stub from `kit_shims/wand/`.
6. Kit location and logs: under `$P/restore_kit_20261130/`, not in home (home is over quota).
7. Verify and pack ran as a 1-GPU `general` job, because the kit requires a GPU node for verify, and the login node's `/tmp` is a 6.3 GB tmpfs (87% used) with no room for a pack.
8. Leftovers I could not remove (no-delete rule): Orchard login `/tmp/orch_restore_gcloud_4104970` (gcloud config copy, mode 700) and `/tmp/.cad_<pid>`; `$P/restore_kit_20261130/gc_work_test/`; `$R/nosbatch/`. On Trinity: `logs/orchard_restore_20261130/stage1.sh.with_secret_DO_NOT_SHARE` (mode 600; it embeds the gcloud config). Micromamba also tried to write shard caches to `~/.cache/conda` and failed with EDQUOT, without harm.

## Cleanup cadence evidence
- [V] `/project/community/utils` lets us list names but not read anything (no x bit): `clean_cronjob.sh`, `cleanup.py`, `community_cleanup/`, `deleted_logs/`, `filelists/`, `flame_exceptions`, `mail/`, `mail_cronjob.sh`, `root_cronjob.sh`, `com/`, `.venv/`. `deleted_logs` and `filelists` return "Permission denied", so I could not read their mtimes or check whether they name our files. The `utils` directory mtime is 2026-09-08 09:37 EDT.
- [V] Top-level mtimes of the 180 user dirs since September fall in same-minute clusters of empty dirs, for example 10 dirs at 10-01 22:33, 8 at 10-27 13:32, and 7 at 11-08 00:16. Those are provisioning batches of never-used dirs. I found no sign of an earlier sweep. On 11-30, 30 dirs changed between 05:30 and 16:31, which mixes the sweep with users restoring.
- [I] Our directory held data from 08-20 to 11-30 while the cleanup tooling existed from at least 09-08, so the sweep does not run on a short fixed cycle (not daily, not weekly). The most likely trigger is the filesystem reaching 100% at about 09:00 today, or a policy run that started today. The filesystem is now at 25%.
- [I] For a 22-hour job: a repeat within the next day looks unlikely while usage stays low, but I could not rule it out. Launchers read `e_sv` and Qwen from `/project` at runtime, so a mid-job sweep would break the job. The GCS pack below makes a re-stage cheap.

## Left undone
- A second gcloud copy outside `/project`: Orchard home is over quota and Orchard has no other writable persistent filesystem. Options: free space in home (that needs a deletion, so it is the user's call), or a policy ruling on keeping the config in GCS.
- The LIBERO-plus non-camera assets (`Sylvest/LIBERO-plus` assets.zip) were not restored. The original kit did not have them either; plus shared the master assets.
- `m544` and `extract_4d_teachers` are outside the kit, as recorded in the audit.
