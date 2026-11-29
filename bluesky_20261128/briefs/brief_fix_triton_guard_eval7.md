# Lane: `spatial_v2_v11/fix_triton_guard_eval7` — Allow Triton JIT Compiler Subprocesses in `NoExternalCallsGuard` (`eval_7bench_qa.py`)

## Context
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_eval_qa_smoke_r2.md`.
On Orchard `JOB 177289`, all 4 shards passed preflight, bundle SHA-256, `vsti450`+`dsi` media preflight (`1,450/1,450`), and 43 GB `bf16` cold-load (`MaxRSS 200.4/512 GiB`), then failed on item #1 when Triton JIT compiled `fla.modules.fused_norm_gate` and ran `subprocess.check_output([ptxas, "--version"])` (and Triton `triton.runtime.build` also invokes `gcc`/`cc`/`ld` to build its CUDA launcher `.so`), triggering a false-positive `ZeroToolViolation` in `spatial_v2/eval_7bench_qa.py:140`.

## Exact Tasks (ZERO Orchard Jobs, ZERO Git, ZERO Deletions!)
1. **Fix `NoExternalCallsGuard._popen_block` in `spatial_v2/eval_7bench_qa.py`:**
   - Allow `subprocess.Popen` **ONLY** when BOTH:
     a. `argv[0]` (resolved basename or path) is a known Triton/CUDA/C compiler toolchain binary (`ptxas`, `cuobjdump`, `nvdisasm`, `gcc`, `g++`, `cc`, `clang`, `ld`, `ldconfig`, or any binary under `triton/backends/`), **AND**
     b. At least one ancestor frame in `traceback.extract_stack()` comes from the `triton` package (`"/triton/"` or `"\\triton\\"` in frame filename).
   - Record allowed Triton JIT calls in `self.toolchain_calls` (NOT `self.tool_calls`!) so the audit trail stays transparent, and STILL hard-raise `ZeroToolViolation` for ANY non-Triton subprocess (including direct calls to `ptxas`/`gcc`/`bash`/`python`/`curl` outside `/triton/`!).
   - Also keep `ZeroToolViolation` blocking `os.system`, `urllib`, `socket.create_connection`, etc. unchanged.
2. **Add 2 unit tests in `spatial_v2/tests/test_stage3_eval.py`:**
   - Test 1: A synthetic `subprocess.Popen` call to `ptxas`/`gcc` whose call stack includes a frame with `/triton/` in its filename is ALLOWED and logged in `guard.toolchain_calls` (`guard.tool_calls == 0`).
   - Test 2: A direct `subprocess.Popen(["ptxas", "--version"])` or `["gcc", "--version"]` or `["bash", "-c", "echo hi"]` WITHOUT a `/triton/` stack frame STILL raises `ZeroToolViolation`!
3. **Sync to `trinity-2-28.ib` & Run Dual-Env CPU Pytest:**
   - Sync `spatial_v2/eval_7bench_qa.py` and `spatial_v2/tests/test_stage3_eval.py` to `trinity-2-28.ib:/scratch/jjyeung/orch_home_distill/` (verify `md5sum`).
   - Run `spatial_v2/tests/test_stage3_eval.py` (`CUDA_VISIBLE_DEVICES=""`) on `trinity-2-28.ib` under BOTH `p1cpu` (`5.12.1`) and `tf530` (`5.3.0`).
4. **Repack & Upload `spatial_v2_code_s3_v11.tar.zst` + `.sha256` to GCS (AFTER tests pass!):**
   - Wait until at least 3 minutes have elapsed from launch (or verify `vla_libero_s2_smoke20` is already running/submitted) before overwriting `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst` so there is zero TOCTOU race with the concurrent LIBERO smoke job pulling `S3_TAR`.
   - Keep the previous local tar as `*.prev_m4`, repack preserving the exact member list (refreshing only `eval_7bench_qa.py` + `test_stage3_eval.py`), upload + `.sha256` via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, and verify remote byte count + SHA-256!
5. Write a concise 10-line receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_triton_guard_eval7.md` and report back in `<= 10` lines.

## Hard Constraints
- **DO NOT touch any file outside `spatial_v2/eval_7bench_qa.py` and `spatial_v2/tests/test_stage3_eval.py`.**
- **ZERO Orchard/Slurm submissions, ZERO GPU use on `2-28`, ZERO deletions, ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
