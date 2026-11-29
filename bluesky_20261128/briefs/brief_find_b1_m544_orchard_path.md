# Lane: `spatial_v2_v11/find_b1_m544_orchard_path` — Read-Only Orchard Path Lookup for `B1` (`m544`) Pre-VLA HF Checkpoint

## Exact Task (1 Read-Only Batched Orchard SSH, ZERO Writes)
Run ONE batched read-only SSH to `orchard` checking `/project/community/jjyeung/45e92888780e/bind/` (and `B1` launch script for `JOB 176717`) to find the exact read-only path on Orchard (or GCS) to the pre-VLA `B1` (`m544`, naive spatial-QA SFT) HuggingFace checkpoint (`config.json`, `tokenizer.json`, `model*.safetensors`), and verify whether `config.json` + `preprocessor_config.json` + `chat_template.jinja` are present so `orchard_eval_qa_launch.sh` (`HF_BASELINE_DIR=...`) can evaluate `B1` cleanly!
Write a crisp 10-line report to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/orchard_b1_m544_path_20261129.md` and report back in `<= 8` lines.

## Hard Constraints
- **ZERO writes on Orchard, ZERO code edits, ZERO deletions, ZERO Git, ZERO Slurm submissions.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
