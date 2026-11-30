# Receipt — Neon Audit #6 fixes (`work_nav_e2e_vla`, Mesa EGL)

**Verdict:** I fixed both P0s and all four P1s. All four nav test files pass on trinity-2-28 (CPU only, `CUDA_VISIBLE_DEVICES=""`, torch 2.11.0+cpu): **65/65 in p1cpu** (transformers 5.12.1) and **65/65 in tf530** (transformers 5.3.0). `bash -n` returns rc 0 on the launcher and on the submit helper. Run against the pre-fix code, all 8 new or changed tests fail, each on the bug it targets. The new code tar is live on GCS, and its re-download matches the work tree byte for byte. I ran no Git, Slurm or GPU job and deleted nothing.

## Fixes (line numbers are in the current files)

| # | file:line | fix |
|---|---|---|
| P0-1 | `orchard_eval_nav_launch.sh:638-645` | Explicit `HABITAT_GPU_MODE=mesa` now runs `probe_mesa` (`egl_probe.py`). If the probe fails, the launcher prints `FATAL ... Mesa EGL render probe failed`, shows the tail of `egl_probe.log` and exits 4. This happens before the bundle listing or pull and before any policy worker or shard starts. |
| P0-1 | `orchard_eval_nav_launch.sh:598-605` | `probe_mesa` runs with the same env as the workers: `PROBE_PP_PREFIX=${NUMBA_STUB_DIR}`, `__EGL_VENDOR_LIBRARY_FILENAMES=${MESA_JSON}`, `LIBGL_ALWAYS_SOFTWARE=1`, `LP_NUM_THREADS=${LP_NUM_THREADS}`. |
| P0-2 | `eval_nav_closed_loop.py:424-445, 637, 687-690, 734-740` | Blank-frame guard. A reset frame with `max == 0` raises `RuntimeError: Blank RGB frame rendered at episode reset (step 0)` at once, for every episode including the first one after each scene reload. Three consecutive all-black step frames (`BLANK_STREAK_LIMIT = 3`) raise `... for 3 consecutive steps`. The streak resets on any non-blank frame. 1–2 dark frames pass and are counted in `blank_frames_seen`. No meta, summary or `EVAL_COMPLETE` file is written on failure. |
| P1-1 | `eval_nav_closed_loop.py:447-456, 835` | `renderer_provenance()` writes `habitat_gpu_mode`, `libgl_always_software`, `egl_vendor_files`, `habitat_numba`, `lp_num_threads` and `blank_frames_seen` into `w{i}_meta.json` and the single-worker `eval_summary.json`. |
| P1-1 | `eval_nav_closed_loop.py:1002-1012, 1033, 1048` | The merge writes the same keys at the top level of `summary.json`, `eval_summary.json` and `eval_meta.json`. `blank_frames_seen` is the sum over shards. `lp_num_threads` is one value, or a per-worker list if the shards differ. |
| P1-1 | `eval_nav_closed_loop.py:885-897` | `MERGE_EQUAL_META_KEYS` gains `habitat_gpu_mode`, `libgl_always_software`, `egl_vendor_files` and `habitat_numba`, so `--merge-only` fails closed on shards rendered with different backends. |
| P1-1 | `eval_nav_closed_loop.py:1118-1124`; `orchard_eval_nav_launch.sh:860` | New flag `--habitat-gpu-mode` (default `$HABITAT_GPU_MODE`). The launcher passes the resolved mode to every shard. |
| P1-2 | `orchard_eval_nav_launch.sh:587-597, 843, 650` | If `LP_NUM_THREADS` is unset, mesa mode sets it to `${SLURM_CPUS_PER_TASK:-nproc}` / `EVAL_WORKERS`, clamped to [1, 8]. Orchard (32 CPUs, 4 workers) gets 8. An explicit value is used as given; a non-positive value exits 2 (`:108-112`). The probe and every mesa worker get the value, and it appears on the `[egl]` and `[launch]` lines. |
| P1-3 | `orchard_eval_nav_launch.sh:98-107, 548-551` | `MESA_EGL_VENDOR_JSON` and `MESA_LLVMPIPE_DIR` are resolved with `abs_path` before the `cd`. The launcher exits 4 if either path is missing, or if the dir lacks `lib/libEGL_mesa.so.0`. This check runs before any gcloud call. An explicit vendor file is now the only one `find_mesa_json` considers; it never falls back to the host file. |
| P1-4 | `orchard_eval_nav_launch.sh:528-563` | `stage_shipped_mesa` captures the output and rc of `gcloud storage ls`. rc 0: it runs `fetch_verified`, then `extract_zst_tar ... \|\| exit 4`. rc ≠ 0 with an error matching `matched no objects\|not found\|does not exist\|404` (case-insensitive): it logs the fallback to host Mesa. Any other error: it prints gcloud's stderr and exits 4. Every other step is guarded too (`pwd -P`, `mkdir`, vendor-file write), so `if auto && probe_mesa` can no longer skip a failure. |

## Tests (`test_nav_eval_orchard.py`: 31 tests, 6 new, 2 updated)
- **Test fakes:** `FAKE_SIM_BLANK="<ep>:<step>,..."` injects black frames, and the fake worker accepts them. The sim log records `lp=`. `FAKE_GCLOUD_LS_FAIL_MATCH` injects a 503 error into `ls` for one URI. The sandbox pins `SLURM_CPUS_PER_TASK=32` and removes any inherited `LP_NUM_THREADS`, `HABITAT_GPU_MODE` or `MESA_*`.
- **`test_blank_frame_guard_...` (new):**
  - A black reset frame on ep 101 (the first episode after the reload to sceneB) raises, both single-process and sharded, and writes no meta.
  - Black frames on steps 1..3 raise.
  - Black frames `101:1,101:2,101:4,100:3` pass. `blank_frames_seen` is 4 in `eval_summary.json`; in sharded mode it splits across `w0` and `w1` and sums to 4 in `summary.json`, `eval_summary.json` and `eval_meta.json`.
- **`test_renderer_provenance_...` (new):**
  - All six keys appear in single-worker `eval_summary.json`, the env default (`$HABITAT_GPU_MODE`) included.
  - They also appear in the merged `summary.json`, `eval_summary.json`, `eval_meta.json` and `w{0,1}_meta.json`.
  - Real mixed shards fail the merge: a different `habitat_gpu_mode`, a shard without `LIBGL_ALWAYS_SOFTWARE`, and an NVIDIA vendor file each fail it. A tampered `habitat_numba` fails it too.
- **`test_launcher_explicit_mesa_...` (new):**
  - Probe failure: exit 4, no bundle access, no `[launch]` line, no worker start. The probe log shows the full worker env with `LP_NUM_THREADS=8`.
  - Probe success: the probe and both shards load the sim with `gid=-1 cvd=<unset> vendor=<json> sw=1 lp=8`. Provenance is correct in `summary.json`, `eval_meta.json` and `w{0,1}_meta.json` (`habitat_numba=0.0.0+mesa_cpu_stub`).
- **`test_launcher_mesa_lp_num_threads_...` (new):** 6 CPUs / 2 workers → 3. 1 CPU → 1. Explicit 12 is used as given. The nproc fallback lands in [1, 8], and `0` exits 2. In each run, the probe and both workers get the same value.
- **`test_launcher_mesa_relative_paths_...` (new):**
  - A relative vendor JSON and a relative `MESA_LLVMPIPE_DIR` both work after the `cd`.
  - Each bad path exits 4 with zero gcloud calls and no worker start: a vendor-JSON typo (in mesa and in auto mode), a missing dir, and a dir without the lib.
- **`test_launcher_shipped_mesa_..._fail_closed` (new):**
  - A 503 from `ls` exits 4 in both auto and explicit mesa mode, with no fallback to host Mesa and no bundle access.
  - A truncated tar with a matching sha exits 4 in both modes. `libEGL_mesa.so.0` was already extracted, which is the dangerous state.
  - The 404 fallback is still covered by the existing shipped-Mesa test.
- **Updated:** the two existing Mesa tests now expect `LP_NUM_THREADS=8` on the launch line.

| check (trinity-2-28, `/scratch/jjyeung/nav_audit6_tests_20261130/iter2/`) | result |
|---|---|
| `bash -n` launcher / submit helper | rc 0 / rc 0 |
| p1cpu, transformers 5.12.1: `test_nav_e2e.py`, `test_nav_s2_bridge.py`, `test_nav_qwen35_fsdp2.py`, `test_nav_eval_orchard.py` | **65 passed**, 0 skipped (597 s) |
| tf530, transformers 5.3.0: same 4 files | **65 passed**, 0 skipped (588 s) |
| mutation: new test file vs pre-fix eval + launcher (`.../mut/`) | **8/8 targeted tests fail**, 0 orphaned processes |

`iter2/md5.txt` shows the tested files are md5-identical to the trinity-2-18 work tree. In the mutation run, old explicit mesa launched workers and died with rc 7. Old auto mode took the 503 for a missing object, and a partial extract, and still finished rc 0. Old relative and typo paths ran rc 0. The pre-fix files are in `stage/nav_code_audit6/pre_fix/`, and the diffs are `stage/nav_code_audit6/{launcher,eval,test}.diff`.

## Code tar
- **Local build:** `stage/nav_code_audit6/nav_e2e_code_v3_fsdp2.tar.zst`
  - 134,262 B, sha256 `65c68ca60769977f4329cdfc795aaa4df7fe2460ff72af88ecb0a115d88554a4`.
  - 27 entries, the same members in the same order as `c0d74bcf` (`cmp` against `members_mesa.txt`). All entries are 0/0 owner, with no `__pycache__`, `.pyc` or backup files.
  - Only `eval_nav_closed_loop.py`, `orchard_eval_nav_launch.sh` and `test_nav_eval_orchard.py` differ from `c0d74bcf`.
- **Backup:** `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst.prev_audit6` (130,037 B, md5 `41d8da09…` = local `c0d74bcf` build) and `.sha256.prev_audit6` (`c0d74bcf…`). Both were copied with `--no-clobber`.
- **Upload:** I uploaded `…/nav_e2e_code_v3_fsdp2.tar.zst` (134,262 B) and its `.sha256` single-stream (`CLOUDSDK_STORAGE_PARALLEL_COMPOSITE_UPLOAD_ENABLED=False`), using only `gcloud_orchard.sh`.
- **Re-download** to `/tmp/verify_nav_audit6_code/`:
  - `sha256sum -c` OK; `cmp` against the local build OK.
  - `zstd -dc | tar -tf -` lists 27 entries.
  - All 23 extracted files byte-match `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/` (0 mismatches).

## Open items
- **NotFound regex:** the `not found` alternative also matches gcloud auth messages such as "credentials were not found". Such an error falls back to host Mesa, and the render probe still gates the run. The brief asked for this regex, so I did not narrow it to `matched no objects`.
- **EGL on Orchard H100 / Ubuntu 24.04 is unverified.** The first Orchard smoke is the real test. That launch now fails closed at the probe or on the first blank frame.
- **No cross-check:** no cross-check agent has read this fix yet.
