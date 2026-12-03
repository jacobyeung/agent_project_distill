# Receipt: lane spatial_v2_v11/nav_noise_launch (trinity-2-18, 2026-12-03 from 04:24 EST)

Workspace `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Events: `logs/nav_noise_launch/status.txt`; per-poll notes: `logs/nav_noise_launch/watch.txt`.

## Jobs submitted
| job | what | state at submission |
|---|---|---|
| 179926 | `a15_navx_bA_v6op_s19`: X2's recipe with SEED=19, advanced, 4 GPUs, 64 CPUs, 512G, `--time=02:20:00`, `--no-requeue` | PENDING JobHeldUser, Priority 0 |
| 179927 | `a15_navx_bA_v6op_s20`: the same with SEED=20 | PENDING JobHeldUser, Priority 0 |

- Both went in once, from the generated `logs/nav_explore/bA_v6op_s{19,20}/submit.sh`, after `dry_x2_seed.sh` re-ran and passed. The hashes match the redesign lane's dry runs.
- This lane never releases either job.
- No trace job had been submitted when this receipt was written. The feeder submits them.

## Detached processes (trinity-2-18)
- **Feeder + death watch, pid 3636299** (`stage/nav_noise_launch/feeder.sh`):
  - Polls every 180 s. Submits one trace per poll through `stage/nav_noise/go_noise_trace.sh <name> submit`, used as built.
  - Submits only when our general count is 2 or less and this lane's count is 1 or less. Submits nothing while `logs/nav_noise_launch/PAUSE` exists.
  - Order: x2s250 p0-2, x2bs250 p0-2, soup p0-2, then x2s19 p0-2 and x2s20 p0-2. Each seed's traces start only after that seed's SEED_DONE.
  - Writes TRACE_SUBMITTED, TRACE_RUNNING, TRACE_DONE, TRACE_FAILED and TRACE_STALL.
  - Writes SEED_RUNNING, SEED_DONE (the gate on TRAIN_COMPLETE passes), SEED_FAILED and SEED_STALL.
  - Gives up after 96 h.
- **Finishers** (`stage/nav_noise_launch/finisher.sh <stage>`; local reads only, 300 s polls):
  - pids: within_run 3756842, soup 3756841, s19 3756843, s20 3756844, reference 3756845.
  - Each finisher fetches its arm's results with `fetch_noise_traces.sh`, runs `read_noise_series.py` to `logs/nav_noise_launch/readout_<stage>.{txt,json}`, and writes one line: WITHIN_RUN, SOUP, SEED_READOUT, or REFERENCE_4RUNS.
  - The line is formatted by `compose_line.py`. It copies the reader's labels and decisions and decides nothing itself.
  - A finisher stops without reading on any TRACE_FAILED, TRACE_SKIPPED or BLOCKED of its traces, or on SEED_FAILED of its seed.
- **Dry tests:** `logs/nav_noise_launch/tests/` holds the reader with stand-in traces, the composer on every stage, and the finisher's stop, wait and NOT_READ paths.

## Trace pack (built, not submitted)
- **Command:** `bash /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_noise_launch/trace_pack.sh submit e3`.
- **Job:** one HELD job on advanced (4 GPUs, 64 CPUs, 512G, `--time=01:10:00`) running nav_x2s250t_p0/p1/p2 and nav_x2bs250t_p0.
- **Expected run time:** about 35 min. A single trace runs 24-30 min.
- **Dry PASS at 04:34 EST** (`stage/nav_noise_launch/packs/e3/dry_check.txt`):
  - Each body runs its single job's env.sh byte for byte, plus the sha-pinned helper payload.
  - A simulated environment for each body differs from its single job's only in CUDA_VISIBLE_DEVICES, PACK_BODY, SHM_DIR and WORK_ROOT.
  - The parity settings and the GCS outputs are unchanged.
  - The CPU slices do not overlap. All 4 bundle gates passed.
  - `sbatch --test-only` succeeded and created no job.
- **Submit mode:** it re-runs every check and refuses any name the feeder has already submitted. It marks the four names skip for the feeder, then starts `watch_pack.sh`, which writes the same TRACE_DONE and TRACE_FAILED lines as the single-GPU jobs.
- **Other names:** `trace_pack.sh build <tag> <four names>`, then `trace_pack.sh dry <tag>`.

## Plumbing and rules
- **Unchanged:** no recipe, no reading rule, and no existing workspace file was edited.
- **Output written by the redesign lane's scripts as built:** `go_noise_trace.sh` writes new files in `logs/nav_noise/traces/<name>/` and appends to `jobs_noise.txt`. `fetch_noise_traces.sh` writes `logs/nav_noise/traces/results/`. `dry_x2_seed.sh` rewrites its dry files in the two seed directories.
- **No `--nice`:** SBATCH_EXTRA sits in env.sh, which is checked byte-equal to X2's, and env.sh unsets any outer value. `go_noise_trace.sh` therefore cannot pass `--nice` without changing the job's body, so the feeder relies on the count rule.
- **Queued rm_guard row:** rm_guard flagged a read-only grep whose pattern contained the word `rm`, and queued it as a row in `/home/jjyeung/agent_project/agent/PENDING_USER_COMMANDS.md` (the row starting with `cd /scratch/jjyeung/orch_home_distill/bluesky_20261128; R=stage/nav_noise_launch/ref_orchard_eval_nav_launch.sh`). It deletes nothing; ignore it.
- **No Git, no deletions.**

## Update 13:36 EST
- **Packs:** the orchestrator submitted both packs from this lane's builder, and both are held. Neither has run: no live logs and no outputs on GCS.
  - e3 = 179944: x2s250 p0-2 and x2bs250 p0.
  - e4 = 179946: x2bs250 p1-2 and soup p0-1.
  - The feeder skips these 8 names. It has submitted no single-GPU trace: our general count stayed above 2, and `PAUSE` has existed since the morning. The next single trace is soup p2, then s19 p0-2 and s20 p0-2.
- **Seeds:** s19 179926 has been RUNNING since 12:26 EST (released by the chain). s20 179927 was pending on QOSMaxGRESPerUser at 13:19.
- **False alarms, retracted:** between 13:27 and 13:29, `watch_pack.sh` wrote three false TRACE_FAILED lines (x2bs250 p1 and p2 on 179946, x2s250 p0 on 179944).
  - Bug: under pipefail, grep's exit 1 hid ssh's 255, so an unreachable squeue read as "the job left the queue".
  - Fix (plumbing only): both watchers were killed. The three lines are retracted in status.txt and listed in `logs/nav_noise_launch/retracted.txt`.
  - `watch_pack_v2.sh` reads ssh's own exit code. `finisher_v2.sh` ignores retracted pairs. All five finishers were restarted on v2 (pids within_run 1875724, soup 1875725, s19 1875728, s20 1875726, reference 1875727). `trace_pack.sh submit` now starts v2.
- **Orchard ssh down from 13:22 EST:** the error is "Connection timed out during banner exchange". The feeder wrote BLOCKED after 3 polls and stopped. One manual check at 13:35 also failed. No retry loop runs.
- **Resume once ssh answers** (the feeder state in `logs/nav_noise_launch/feeder/` carries over):
  - `cd /scratch/jjyeung/orch_home_distill/bluesky_20261128 && setsid nohup bash stage/nav_noise_launch/feeder.sh >>logs/nav_noise_launch/feeder.out 2>&1 </dev/null &`
  - `setsid nohup bash stage/nav_noise_launch/watch_pack_v2.sh 179944 nav_x2s250t_p0_gen nav_x2s250t_p1_gen nav_x2s250t_p2_gen nav_x2bs250t_p0_gen </dev/null >/dev/null 2>&1 &`
  - `setsid nohup bash stage/nav_noise_launch/watch_pack_v2.sh 179946 nav_x2bs250t_p1_gen nav_x2bs250t_p2_gen nav_soupt_p0_gen nav_soupt_p1_gen </dev/null >/dev/null 2>&1 &`
