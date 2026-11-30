# Receipt: Orchard H100 Habitat EGL probe fallback (job 177534 failure), 2026-11-30

**Verdict:** done. All four nav test files pass on trinity-2-28 (CPU only, torch 2.11.0+cpu, fresh tree): **56/56 in p1cpu** (transformers 5.12.1) and **56/56 in tf530** (transformers 5.3.0). `bash -n` returns rc 0 on the launcher and on the submit helper. The new code tar is live on GCS and passes `zstd -dc | tar -tf -` (rc 0/0) and a re-download `sha256sum -c` + `cmp`. No Git, Slurm, GPU or deletion was used, and nothing was submitted.

## GCS (`gcloud_orchard.sh` only, single-stream)
| object | bytes | sha256 |
|---|---|---|
| `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst` (new) | 127,794 | `b4354e31d1ea6428e984428958ea73144cd4a7f3ef848c8d1fd51dadb0ad33c8` |
| `…/nav_e2e_code_v3_fsdp2.tar.zst.prev_eglfix` (+ `.sha256.prev_eglfix`) | 122,595 | `f123fac9885fbd4109dc83d899e8f116880eea9325c59a32617a05fabe3bcdbe` |

- The new tar has the same 24 entries, in the same order and with 0/0 owners. Exactly three files changed, all in `work_nav_e2e_vla/`: `eval_nav_closed_loop.py`, `orchard_eval_nav_launch.sh` and `test_nav_eval_orchard.py`. Every other entry byte-matches the old tar.
- The tested files on 2-28 are md5-identical to the tar contents (`final/md5.txt`).
- Staging: `bluesky_20261128/stage/nav_code_eglfix/{live,new,redl,redl_prev}`. Pre-edit copies: `reports/eglfix_backup/*.prev_eglfix`.

## Changes
- **`eval_nav_closed_loop.py`**
  - `--worker-cuda-visible-devices` (default `$NAV_WORKER_CUDA_VISIBLE_DEVICES`) sets `CUDA_VISIBLE_DEVICES` only in the env of the `nav_policy_worker.py` subprocess. The Habitat process keeps its own value.
  - `--habitat-gpu-device-id` now has the alias `--gpu-id` and accepts `-1` (Magnum's default EGL device) as well as `0..N`. The default is "unset", which keeps navrun's default. Values below -1 exit 2.
  - Each shard's `w*_meta.json` now also records `worker_cuda_visible_devices`, `magnum_device` and `egl_vendor_files`. The shm buffer name carries the worker's GPU.
- **`orchard_eval_nav_launch.sh`, EGL diagnostics.** `egl_probe.log` now opens with:
  - the host's `/dev/nvidia*`, `/dev/dri`, `egl_vendor.d` and `ldconfig` libEGL entries, and nvidia-smi index/uuid/bus/driver;
  - a ctypes `libEGL.so.1` dump, run once with `CUDA_VISIBLE_DEVICES` unset and once with it set to the probe GPU. The dump lists `EGL_DEVICE_COUNT` and, for every device, `EGL_CUDA_DEVICE_NV`, `EGL_DRM_DEVICE_FILE_EXT`, render node, vendor, renderer and extensions. It is best-effort and never fails the job.
  - On trinity-2-28 the dump correctly listed 17 devices: 8 NVIDIA devices with their CUDA ids (remapped under `CUDA_VISIBLE_DEVICES=1`), 8 Mesa DRM devices and 1 Mesa software device.
- **`orchard_eval_nav_launch.sh`, probe order** (stops at the first mode that renders a real 128×128 non-zero RGB frame of the split's first MP3D scene; each probe has a 300 s `timeout`):
  1. **`index` / `cvd`:** unchanged.
  2. **`scan`:** Habitat runs with `CUDA_VISIBLE_DEVICES` unset, and the launcher tries `gpu_device_id` 0..max(8, EGL count−1). Every id that renders is kept; worker w uses `scan_ids[w % n]`.
  3. **`default`:** `gpu_device_id=-1` with each `MAGNUM_DEVICE`=0..EGL count−1, then plain `-1`.
  4. **`mesa`:** `gpu_device_id=-1` with `__EGL_VENDOR_LIBRARY_FILENAMES=<50_mesa.json>` and `LIBGL_ALWAYS_SOFTWARE=1`. The vendor file comes from `MESA_EGL_VENDOR_JSON`, the env's `share/`, `/usr/share` or `/etc`.
  - If every mode fails, the launcher exits 4 before the bundle pull.
  - Explicit `HABITAT_GPU_MODE=scan|default|mesa` is accepted. `HABITAT_GPU_IDS` gives scan ids directly and skips the scan.
- **`orchard_eval_nav_launch.sh`, shard launch.** Each shard starts as `env <Habitat env for the mode> … --habitat-gpu-device-id <id> --worker-cuda-visible-devices <GPU_LIST[w]>`, so every policy worker stays on its own GPU in every mode. The launch log prints the mode, the Habitat env and the worker GPU.

## Tests (`test_nav_eval_orchard.py`: 22 tests, 3 new; 4-file total 56)
- **Worker pinning:** with `--worker-cuda-visible-devices 3` and evaluator `CUDA_VISIBLE_DEVICES=0,1,2,3`:
  - the worker sees `3`;
  - every Habitat load sees `0,1,2,3` and `gid=-1`;
  - the shm name carries `g3`.
  - Separately, the env default works, inheritance works with no flag, `--habitat-gpu-device-id 5` reaches Habitat, and `--gpu-id -2` exits 2.
- **Scan fallback (`FAKE_EGL_MODE=physical`, ids 4,5,6,7, 4 workers):**
  - index and cvd fail first, then the scan finds `scan_ids=4 5 6 7`;
  - the shards launch with Habitat `CUDA_VISIBLE_DEVICES` unset and `gpu_device_id` 4..7, and the workers get `--worker-cuda-visible-devices` 0..3;
  - the metas confirm all of this, and the merge and upload succeed;
  - the real ctypes enumeration script runs to rc 0.
- **`-1` fallback:**
  - with no CUDA EGL match, `default` mode is picked with `MAGNUM_DEVICE` 2 and 3 and `gpu_device_id=-1`, and the workers get GPUs 0 and 1;
  - with only Mesa software rendering, `mesa` mode is picked with the vendor file and `LIBGL_ALWAYS_SOFTWARE=1`;
  - when nothing renders, the launcher exits 4 before any bundle access.

| check (trinity-2-28, `/scratch/jjyeung/nav_eglfix_tests_20261130/final/`) | result |
|---|---|
| `bash -n` launcher / submit helper | rc 0 / rc 0 |
| p1cpu (transformers 5.12.1): `test_nav_e2e.py`, `test_nav_s2_bridge.py`, `test_nav_qwen35_fsdp2.py`, `test_nav_eval_orchard.py` | **56 passed** (373 s) |
| tf530 (transformers 5.3.0): same 4 files | **56 passed** (368 s) |

## Open items
- **H100 rendering is still unverified.** `receipt_orchard_eval_nav_n0_smoke4.md` found no `libEGL_nvidia.so.0` on the Orchard image, and its 9 EGL devices fit Mesa-only enumeration (8 DRM + 1 software). If that holds, `scan` will find nothing and the job will land in `default` or `mesa`, meaning CPU llvmpipe rendering. That works, but it is slow. The policy workers still run on the 4 H100s. The new `egl_probe.log` dump will settle this on the next smoke.
- **Parallel lane on the same files.** A second lane is working at trinity-2-28:`/scratch/jjyeung/nav_mesa_tests_20261130`. It holds a superset of these three files plus `habitat_numba_stub/` and a shipped `nav_mesa_llvmpipe_26.3.1.tar.zst`. It has not yet changed `/scratch/jjyeung/repo_distill_push` or the GCS tar. I told the orchestrator by lanemsg that its upload must use its own `.prev_<tag>` backup.
- **No cross-check:** no cross-check agent was run on this fix.
