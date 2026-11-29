# Lane: `spatial_v2_v11/inspect_orchard_libero_paths` — Read-Only Orchard Path Lookup for Stage-4a LIBERO Smoke

## Exact Task (1 Read-Only Batched Orchard SSH, ZERO Writes)
Run ONE batched read-only SSH to Orchard (`ossh.sh` / shared `orchard` alias) and inspect `/project/community/jjyeung/45e92888780e/` (`ls -la` at depth 1-2, plus read the exact `B0` launch script / `eval_plan.sh` / dataset paths used by job `176727`) to find:
1. Exact path to the LIBERO-Spatial `d5_s0` dataset (`LIBERO_DATA_DIR` / `GCS_LIBERO_TAR` / LeRobot or HDF5 or NPZ format) and `d5_s0` subset JSON (`SUBSET_JSON`).
2. Exact paths to `LIBERO-master` (`LIBERO_MASTER_ROOT`), `LIBERO-plus` (`LIBERO_PLUS_ROOT`), and the Python environment(s) used for training (`e_sv`) vs LIBERO MuJoCo closed-loop evaluation!
3. Check `gcloud storage ls gs://cmu-gpucloud-jjyeung/vla_libero/` (using `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh` locally on `2-18`) to see if `libero_spatial` dataset tar already sits in GCS.
4. Write a concise 15-line lookup report to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/orchard_libero_paths_20261129.md` and report back in `<= 10` lines.

## Hard Constraints
- **ZERO writes on Orchard, ZERO code edits, ZERO deletions, ZERO Git, ZERO Slurm submissions.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
