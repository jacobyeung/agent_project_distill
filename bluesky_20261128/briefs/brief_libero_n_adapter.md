# Lane (proposed): `spatial_v2_v11/libero_n_adapter` — serve the new checkpoint's LIBERO policy to the kit clients

Workspace: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Written 2026-12-01 by lane `libero_three_pass_protocol`; not started. Needed before the N fine-tune ends (about 05:00-06:00 ET Dec 3).

## Why
The three-pass protocol (`reports/design_libero_three_pass_protocol.md`, section 2.4) scores B0 and B1 with the kit clients (`vl_eval_3p.py`, 15 clients per GPU, per-episode scene seed). The new checkpoint N can only be loaded by the Spatial-V2 evaluation path S, which serves one client per GPU (about 4 GPU-hours per 876-episode pass, a 4-GPU `advanced` job per seed) and runs its own environment loop. A K-compatible policy server for N puts all three arms through the same environment-side code and makes N's passes as cheap as the baselines' (about 1.8 GPU-hours per pass on 1 GPU).

## What to build (staged copies only; new code tar under a new GCS name; diff kept)
1. `n_server.py`: a websocket/msgpack server that speaks the starVLA `server_policy` protocol the kit's `ModelClient` uses (`starVLA-985c2238…/examples/simBenchmarks/LIBERO/eval_files/model2libero_interface.py`, `websocket_policy_server.py`), and wraps S's own policy class from `eval_spatial_v2_libero.py` (the code `RemoteSpatialV2LiberoPolicy`/worker uses), with S's preprocessing and post-processing unchanged (view order, flips, 320²/280² resize, prompt, proprio and EEF velocity, `action_norm.json` un-normalization, gripper rule). It advertises an 8-step chunk (S executes 8 of its 16 predictions) and logs every predicted chunk's normalized range and non-finite count.
2. `vl_eval_3p.py` flag `--send_prev_eef 1`: adds the previous step's EEF position to the example sent at each query (N's velocity input); off for B0/B1, so their passes are unaffected.
3. A launcher variant of `stage/libero_3pass/code_3p/libero_env_parity/libero_parity_launch.sh` with arm `n`: pulls the N VLA bundle (sha-pinned), builds the S policy env (the job-built `e_sv` path of the Spatial-V2 launcher), starts `n_server.py` on port 6700 instead of `vl_server.py`, and runs the unchanged `eval_ckpt_parity.sh` cells.

## Acceptance (no success rates are read)
- Action agreement: for the first policy query of 40 fixed episodes (+Cam ids 608-627; Spatial tasks 0-1 × init states 0-9; seed 7), record the observation the kit client sends, feed it to `n_server.py` and to S's policy worker on the same GPU, and require agreement within 1e-3 in normalized action units (or bit for bit). Use the r5 smoke VLA bundle (`gs://…/vla_libero/spatial_v2/s4_vla2_smoke20_r5/vla_consolidated_bundle`) while N does not exist; repeat on N before its first pass. One retry after a fix; otherwise N runs through S (`stage/libero_3pass/submit_npass_s.sh`).
- A CPU-only `PARITY_SETUP_ONLY=1` probe on `preempt` and a 1-GPU smoke of 2 episodes per suite.
- Codex `gpt-6.2-astra` hostile read of the diff before any N pass.

## Limits
Same as the protocol lane: no Git, no deletions, nothing on `general`/`advanced` without the orchestrator, no writes on Orchard `/project` or `/home`, GCS only through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh` with new prefixes, `ssh -o BatchMode=yes -o ConnectTimeout=45` under `timeout 90`.
