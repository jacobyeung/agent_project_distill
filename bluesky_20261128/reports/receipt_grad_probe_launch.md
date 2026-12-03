# Receipt: lane `spatial_v2_v11/grad_probe_launch` (trinity-2-18, 2026-12-03 from 05:14 EST)

Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Events: `logs/grad_probe_launch/status.txt`; per-check watch lines: `logs/grad_probe_launch/watch.log`.

## What this lane did
- **Dry run re-run, PASS** for smoke and full on `general` (`logs/grad_probe_launch/selfcheck_{smoke,full}_general.log`). The built selfcheck writes its dry outputs into `stage/grad_probe/job/out/`, overwriting the build lane's files. The lane ran an unchanged copy whose four output paths point to `stage/grad_probe_launch/dry/` (`stage/grad_probe_launch/selfcheck_dry_redirected.sh`; the diff touches only those output paths).
- **Smoke submitted**: job 179939 on `general` (1 GPU, 1 h limit, run_id `gp_s2v12lm_smoke_v1`). The wrapper staged probe tar v4 (`3e33d923…`) to `gs://cmu-gpucloud-jjyeung/spatial_v2/grad_probe_20261203/code/` with `--no-clobber` and read the sidecar back. Our general count before the submission was 3 of 5.
- **Detached pipeline** `stage/grad_probe_launch/gp_pipeline.sh` (pid in `logs/grad_probe_launch/pipeline.pid`) runs every remaining step:
  1. **Watch.** It runs `squeue` every 60 s and fetches the live log from `gs://cmu-gpucloud-jjyeung/orchard_live_logs/grad_probe/<run_id>/`. It moves to 300 s after 3 consecutive advancing checks and back to 60 s on a check without advance. Two empty checks write an `ALARM` line.
  2. **Death watch.** A job that leaves the queue without `GRAD_PROBE_UPLOADED` and `decision.json` gets `PROBE_FAILED <mode> <jobid> <state>`.
  3. **Smoke judgment.** The pipeline runs `stage/grad_probe_launch/gp_launch_eval.py smoke-eval`. PASS requires all three gates to hold:
     - S step 1 `replay_ok` with `replay_kind` exact;
     - `DECOMP` true in `stats_S.json`;
     - `offset_ok_all` true.

     The full job's fit is projected from the smoke's own log timings. It requires all three:
     - projected time ≤ 90% of 4 h;
     - GPU peak allocated ≤ 74 GiB;
     - host MaxRSS ≤ 218 GiB.

     These margins are launch plumbing, not probe rules.
  4. **Full submission.** The pipeline waits for fewer than 5 of our jobs on `general`, polling every 3 min. It then submits the full job with `QUEUE=general` and watches it.
  5. **Read-out.** The pipeline fetches the outputs and recomputes the decision with `stage/grad_probe/probe/gp_decide.py`. It checks the result against the job's own `GRAD_PROBE_DECISION` line and writes the status line.
  6. **One re-run** (`_v2`), only for an infrastructure failure.

## Results
At hand-back (05:27 EST):
- **Smoke 179939** has been RUNNING on orchard-community-4 since about 05:27 EST and ends by 06:27 at the latest.
- **Not yet measured:** smoke memory, smoke time, the gates and the projection.
- **Full job:** not submitted yet. The detached pipeline (pid 1284606) submits it only on a smoke PASS that fits the full job's limits.
- **Expected full end:** about 3 h after its start if it gets the next `general` place.
- **What to watch:** later results land in `logs/grad_probe_launch/status.txt` as `SMOKE`, `FULL_SUBMITTED`, `PROBE_FAILED`, `GRAD_PROBE_DECISION` or `BLOCKED`. Anchor waits on `^[0-9-]+ [0-9:]+ E[SD]?T KEYWORD` plus the job id.
