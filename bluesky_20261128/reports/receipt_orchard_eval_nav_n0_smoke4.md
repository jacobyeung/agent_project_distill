# Receipt: Orchard 4-episode Habitat eval smoke on N0 (job 177534) — FAILED at EGL probe

Status: **FAILED 4:0** after 23 s. Zero retries were run. Stage-2 was not launched. Jobs 174491/174492 were not touched.

## Submission
- Preflight: `TRAIN_COMPLETE` and `final_bundle/policy_weights.safetensors` (18.84 GB) exist. `squeue` showed only preempt jobs 174491/174492 (PENDING).
- Dry run: `GCS_CODE_TAR` resolved to the `NAV_TAR` default `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst`. GCS `.sha256` = `f123fac9885fbd41...bcdbe`.
- Submitted once at 2026-11-30 04:19:53Z: `JOB_ID 177534` (`logs/evalhab_smoke_n0_submit.txt`).

## sacct
`177534 a15_nav_evsm FAILED 4:0 Elapsed 00:00:23 MaxRSS 4,246,012 KiB (4.05 GiB of 512 GiB) Node orchard-community-1` (job pended 04:19:53 to 04:23:23Z).

## What passed
- The code tar sha256 verified in the job, and so did `r2rce_val_unseen_eval_assets.tar.zst` (`f9790a17...`) and `nav_habitat024_env.tar.zst` (`c3986b89...`).
- The node shows 4× H100 80GB. `/tmp` is 5.8 TB free, and `nav_habitat024` relocated onto `/tmp`.
- `PREFLIGHT_OK habitat_sim 0.2.4` printed.

## What failed: EGL render probe (launcher `exit 4`)
```
[egl_probe] CUDA_VISIBLE_DEVICES=1 gpu_device_id=1
Platform::WindowlessEglApplication::tryCreateContext(): unable to find CUDA device 1 among 9 EGL devices in total
[egl_probe] CUDA_VISIBLE_DEVICES=1 gpu_device_id=0
Platform::WindowlessEglApplication::tryCreateContext(): unable to find CUDA device 0 among 9 EGL devices in total
FATAL: Habitat EGL render probe failed
```
Neither index mode nor cvd mode rendered, so `HABITAT_GPU_MODE` was never chosen. No `EGL_PROBE_OK`, worker loads, bundle pull, episodes, metrics or `GCS_UPLOAD_DONE` occurred. The fail-closed path wrote `failed_logs_j177534/logs/egl_probe.log` to GCS. Nothing was written to `/project` or `/home`: logs and work stayed in node `/tmp`, and the job only *read* `/project/community/jjyeung/gcloud`.

## Root cause (high confidence from evidence; not yet confirmed on a compute node)
Magnum's EGL loader asks every EGL device for its CUDA device (`EGL_CUDA_DEVICE_NV`). None of the 9 devices answered, even for device 0 under `CUDA_VISIBLE_DEVICES=1`. That means no NVIDIA EGL vendor driver was loaded, and only Mesa's EGL devices were listed (8 DRM nodes + 1 software renderer = 9).
- Orchard login node (same image family): `/usr/share/glvnd/egl_vendor.d/` holds only `50_mesa.json`, `ldconfig` lists `libEGL_mesa.so.0` and glvnd `libEGL.so.1`, and **no `libEGL_nvidia.so.0`** is installed. The node has libcuda but no NVIDIA GL/EGL userspace, i.e. a compute-only driver install.
- The job log has no `[egl] using generated vendor file` line. The launcher prints that line only when it finds `libEGL_nvidia.so.0`, so the compute node also lacks it (or has a 10_nvidia.json, which the login image does not).
- The env tar (`logs/evalhab_smoke_n0/nav_habitat024_env_tarlist.txt`) ships no libEGL in `lib/`. Only `hostlibs_glvnd/` (libEGL/libOpenGL/libGLdispatch) is shipped, and the job used it only if host libs were missing. The env's own libs therefore did not override the host's.
- Launcher gap: when `libEGL_nvidia.so.0` is absent, `orchard_eval_nav_launch.sh:314-321` continues silently and the failure surfaces only at the probe.

## Fix options (none applied; each needs owner approval + a new code/env tar)
1. Ship the NVIDIA EGL userspace that exactly matches the compute node's kernel driver version (`libEGL_nvidia.so.<ver>`, `libnvidia-eglcore`, `libnvidia-glsi`, `libnvidia-glcore`/`gpucomp` as the version requires), and point `__EGL_VENDOR_LIBRARY_FILENAMES` at a generated `10_nvidia.json`. First get the driver version from `nvidia-smi` on orchard-community-1, using a ≤1-min diagnostic job that also runs `ls /usr/share/glvnd/egl_vendor.d` and `ldconfig -p | grep -i egl`.
2. Ask the Orchard admins to install `libnvidia-gl-<ver>` on the GPU nodes.
3. Run Habitat inside a container image that carries the NVIDIA GL/EGL libs (when Orchard's Slurm supports containers).

## Artifacts (`/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/evalhab_smoke_n0/`)
`live_logs/job_177534.{out,err}`, `failed_logs_j177534/egl_probe.log`, `sacct_177534.txt`, `poll_177534.log`, `nav_habitat024_env_tarlist.txt`.
