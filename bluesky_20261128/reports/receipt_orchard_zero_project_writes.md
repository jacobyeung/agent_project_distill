# Receipt: zero /project and /home writes for all 6 Orchard launchers (2026-11-29)

**Verdict: DONE.** No Slurm job submitted, no deletions, no Git, no Python logic edits, no GPU use.

## Orchard disk (one SSH, `df -B1`, login-001, ~15:50Z)
| Mount | Size | Used | Free |
|---|---|---|---|
| /project/community | 10,995,116,277,760 | 10,805,607,137,280 | **189,509,140,480 B (177 GiB, 99%)** |
| /home | 5,453,049,233,408 | 5,116,260,253,696 | **61,894,295,552 B (58 GiB, 99%)** |
`quota -s` printed nothing and `lfs` is absent, so per-user quota is unknown. /project is no longer at 0 B free, but it is still 99% full.

## Launcher changes (same inserted block in all 6; `.sh` only)
Files: `spatial_v2/orchard_{stage2,stage3,eval_qa}_launch.sh`, `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh`, `work_nav_e2e_vla/orchard_{nav_s2_launch,train_nav_vla}.sh`.
- `#SBATCH --output/--error` stay on `/tmp`; `#SBATCH --mem=512G` on all 6 (was 256G for VLA and 480G for both nav launchers).
- `CLOUDSDK_CONFIG=${WORK_ROOT}/gcloud_cfg`, a `cp -r` copy of `/project/community/jjyeung/gcloud` (read-only use). A `/tmp` config already staged by the submit helper is reused. A failed copy is fatal.
- `XDG_CONFIG_HOME`, `MPLCONFIGDIR` added under `${WORK_ROOT}`; `XDG_CACHE_HOME`, `HF_HOME`, `TORCH_HOME`, `TRITON_CACHE_DIR`, `TMPDIR` were already there. B0 snapshot and `e_sv` stay read-only on `/project`.
- `MALLOC_ARENA_MAX=2` and `PYTHONUNBUFFERED=1` exported in all 6.
- Live-log mirror: when `GCS_LIVE_LOG_URI` is set (`ORCH_LOG_MIRROR=0` opts out), uploads `/tmp/<jobname>_<jobid>.{out,err}` (override with `ORCH_LOG_OUT/ERR`) to `${GCS_LIVE_LOG_URI}/job_${SLURM_JOB_ID}.{out,err}` every 60 s. An EXIT trap, plus TERM/INT, kills the loop and flushes once more, preserving the exit code.
- Checked: `bash -n` on all 6. A fake-gcloud run of the block copied the config, mirrored `.out` and `.err` and kept exit code 3.

## Submit helper `spatial_v2/orchard_submit_gcs.sh`
`<stage2|stage3|eval_qa|vla_libero_s2|nav_s2|train_nav> [args]`, run on the Orchard login node. `sbatch --wrap` with `--output=/tmp/<name>_%j.out`; the base64 payload copies gcloud config to `/tmp`, starts the 60 s mirror, downloads and sha256-verifies `GCS_CODE_TAR` (nav_s2 also pulls the stage-2 code tar), extracts, and `exec`s the launcher (which takes over the mirror). `ORCH_SUBMIT_DRY_RUN=1` prints the command without submitting. `bash -n` passes on the helper and on the decoded payload. Never run against real Orchard.

## Trinity-2-28 sync and tests (CPU, p1cpu)
Launchers and helper copied over `.ib`; md5 matches, and all `.py` files were already identical. Pytest: `test_spatial_v2_v1` 32, `test_stage3_core` 20, `test_stage3_eval` 55, `test_nav_qwen35_fsdp2` 4, `test_vla_libero_s2` 7 = **118/118 pass**. The nav test needs `work_nav_e2e_vla` on `PYTHONPATH`.

## GCS tarballs (`gcloud_orchard.sh storage ls -l`; local sha256 and byte counts match)
| Object | Bytes | sha256 |
|---|---|---|
| spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst | 339,982 | 9b265c8a17a2c3ee5a5aa53703f20d1dc724d988c835dbc3818fa3b79c22e0ca |
| spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst | 397,676 | 9be97bc31cd30068537e1d406e336573444e7343cca4be3d77862f197d66888c |
| nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst | 92,016 | 0549ff83299a83ff15e9f3fa5c4ef67f0ca8e91fc1aeb875d6ae2022efffa354 |
| vla_libero/code/vla_libero_s2_code_v1.tar.zst | 50,514 | 9b4c03bc56705fddfa7bbbb7e99aad74d1dd5c92647ab46dd5d84d0eac3c1c7f |
Each has a `.sha256` beside it. Both spatial tars now include `spatial_v2/manifests/` and `orchard_submit_gcs.sh`. Local copies and the `*.prev_zp` previous versions are in `bluesky_20261128/logs/`.
