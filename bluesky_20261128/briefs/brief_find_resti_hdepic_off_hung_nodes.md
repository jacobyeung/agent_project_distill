# Lane: `spatial_v2_v11/find_resti_hdepic_off_hung_nodes` — Read-Only Check for ReSTI Questions & HD-EPIC Gold/Media Off `0-13` / `3-30`

## Goal
Without SSHing to `trinity-0-13` or `trinity-3-30` (both timed out earlier; do NOT retry) and without broad NFS scans, check whether copies of:
1. **ReSTI regenerated question text** (1,782 or the registered 600-question ReSTI set — check `gs://cmu-gpucloud-jjyeung/` top-level prefixes via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage ls`, `/data2/jjyeung/agent_project_data/external_benchmarks/` depth 1-2, `/data3/jjyeung/orch_n13_20261026/` depth 1-2, and `/home/jjyeung/agent_project/agent/agentic_information_5.0/SCORE_INDEX.md` exact bank paths for ReSTI!),
2. **HD-EPIC 152 gold key** (`3d_perception_fixture_location.json` — check `/data3/jjyeung/orch_n13_20261026/orch_home_52_1127/CERTIFIED_HDEPIC_OPEN.md`, `trinity-2-28.ib:/scratch/jjyeung/lv_me_1122/data/src/hd_UPLOADS.json`, and any GCS or `/data2`/`/data3` backup named in those docs!) AND the 12 HD-EPIC videos (`6.69 GiB`),
3. **`R0-dev` (100 questions)** JSONL/JSON (check `gs://cmu-gpucloud-jjyeung/` prefixes and `/data2/jjyeung/agent_project_data/distill_design/` exact files),
exist anywhere reachable OFF `trinity-0-13` and `trinity-3-30`.

Write a crisp 15-line report to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/report_resti_hdepic_r0dev_lookup.md` and reply in `<= 10` lines.

## Hard Constraints
- **DO NOT SSH to `trinity-0-13` or `trinity-3-30`.**
- **NO broad NFS scans** (`find`, `du`, `ls -R`, `grep -r`, bare `rg` on `/home` or `/data*`). Use ONLY exact file reads or `ls` at depth 1-2 on named subdirs.
- **ZERO code edits, ZERO deletions, ZERO Git, ZERO Orchard/Slurm submissions.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
