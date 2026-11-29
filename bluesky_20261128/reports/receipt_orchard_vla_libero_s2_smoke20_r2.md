# Receipt: Orchard Stage-4a LIBERO 20-step FSDP2 smoke r2 — FAILED (code tar corrupt)

**Verdict:** FAIL at code extraction, before the launcher ran. No training steps, no GPU work, no GCS export. Zero retries (per lane rule).

## Job
- Submitted once, 2026-11-29 18:10:45Z, after a clean `ORCH_SUBMIT_DRY_RUN=1`. `JOB_ID=177301` (`-J a15_vla2_sm2`, `advanced`, `--time=02:00:00`). Saved in `bluesky_20261128/logs/vla_libero_s2_smoke20_r2_submit.txt`.
- Preflight: no active `advanced`/`general` jobs. The `preempt` jobs `174491`/`174492` were left untouched (both PENDING).
- `sacct`: `177301` and `177301.batch` FAILED `2:0`, Elapsed `00:00:07`, MaxRSS `103416K` (~0.1 GiB of 512 GiB), node `orchard-community-3`. `extern` COMPLETED.
- Live-log mirror: `gs://cmu-gpucloud-jjyeung/orchard_live_logs/s4_vla2_smoke20_r2/job_177301.err` (393 B) uploaded by the EXIT-trap flush. `.out` was empty, so the mirror skipped it as designed. Local copy: `bluesky_20261128/logs/vla_libero_s2_smoke20_r2/job_177301.err`.

## Error (`job_177301.err`)
```
Copying gs://.../vla_libero/code/vla_libero_s2_code_v1.tar.zst ...
Copying gs://.../vla_libero/code/vla_libero_s2_code_v1.tar.zst.sha256 ...
tar: Skipping to next header
tar: Exiting with failure status due to previous errors
```
The SHA-256 check passed. `tar -x` then exited 2, and `set -e` in the submit payload ended the job.

## Root cause (reproduced locally on Trinity)
The checkpoint #34 command that built `vla_libero_s2_code_v1.tar.zst` merged tar's **stderr into the archive stream** (`2>&1` placed before the pipe into `zstd`). The archive therefore contains tar's own warning text where a header should be:
- The archive decompresses to 256,302 bytes, which is not a multiple of 512 (256302 % 512 = 302).
- Seven headers parse cleanly (offsets 0 to 223232): `work_vla_libero_s2/`, `test_vla_libero_s2.py`, `geo_to_base.py`, `eval_spatial_v2_libero.py`, `train_spatial_v2_libero.py`, `libero_contact_dataset.py`, `orchard_vla_libero_s2_launch.sh`.
- At offset 245760 the next "header" is ASCII text: `tar: The following options were used after any non-optional arguments in archive create or update mode... Please, rearrange them properly.` / `tar: --no-recursion has no effect`, followed by a stray header fragment.
- The `.sha256` file was computed on this corrupt archive (`fa17034e962f2113bf9e1b3f1c57b71cd6ffaca02cd8a8934d22f39ba5580504`), so it matches the bucket object. The checksum proves the upload is byte-identical to the local file, not that the archive is valid.
- Secondary bug: a `--no-recursion` option placed after the path arguments, which GNU tar ignores (hence the warning).

Probe files: `bluesky_20261128/logs/vla_libero_s2_smoke20_r2/tar_probe/{vla_libero_s2_code_v1.tar.zst,.sha256,decompressed.tar}`.

## Fix (for the Git/build owner; this lane edits no code)
1. Rebuild the tar with tar's stderr kept out of the stream, for example `tar --sort=name -cf - -C <root> <paths> 2>tar.err | zstd -19 -o X.tar.zst`. Put any `--no-recursion` before the path arguments, or drop it.
2. Gate the upload on `zstd -dc X.tar.zst | tar -t >/dev/null` (exit 0) and a 512-aligned decompressed size, then compute `.sha256` and upload under a new name (for example `vla_libero_s2_code_v2.tar.zst`). Update `VLA_TAR` or pass `GCS_CODE_TAR=`.
3. Run the same `tar -t` check on the extra tar `spatial_v2_code_s3_v11.tar.zst`. The job never reached it, so it is untested here.
4. Resubmit the same smoke command (r3). Acceptance checks 3–5 (FSDP2 FP32 verification, 20/20 steps, fail-closed export) are untested.

## Not done
- Stage-2 was not launched (`177075` rerun stays held). No writes to Orchard `/project` or `/home`, no code edits, no deletions, no Git.
