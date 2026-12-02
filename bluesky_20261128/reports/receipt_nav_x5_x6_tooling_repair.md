# Receipt: X5 trace and probe submission repaired; X6 tooling audited

Lane `spatial_v2_v11/nav_x3_readout_x5_repair`, trinity-2-18, 2026-12-02 06:10 to 06:20 ET. Paths are relative to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`.

## The bug
`stage/nav_x5/submit_queue_x5.sh` and `stage/nav_x5/probe_queue_x5.sh` waited with `grep -q ' TRAIN_COMPLETE x5'` on `logs/nav_explore/x5_status.txt`. The 03:35 ET `PROBES_ARMED` line contains that phrase ("gated on TRAIN_COMPLETE x5"), so both waits passed at once. The probe queue then read X5's `run_summary.json` before the run had written it and gave X5 up at 04:57 ET. The trace submitter called `go_x5.sh` before the run's marker existed, the gate refused twice, and it exited `BLOCKED` at 05:43 ET.

## X5 (job `179072`: COMPLETED 0:0, 00:58:07; marker and `run_summary.json` present at 06:11 ET, `bundle_sha256` `e12f4cfd...2a02`)
| pid | script (new) | waits for | status file |
|---|---|---|---|
| 3988078 | `stage/nav_x5/submit_queue_x5_v2.sh` | an event line `^<date> <time> E[SD]?T TRAIN_COMPLETE x5`, then the GCS marker, then a `general` count under 5 before each `go_x5.sh` | `logs/nav_x5/submit_queue_x5_v2_status.txt`; `TRACES_SUBMITTED x5 ...` in `logs/nav_explore/x5_status.txt` |
| 3988568 | `stage/nav_x5/watch_x5_trace.sh x5` (unchanged, started by 3988078) | all three traces terminal | `logs/nav_v5_trace/x5_trace_watch_status.txt` (ends `all three terminal; all COMPLETED=<0/1>`, `WATCH_EXIT`) |
| 3988080 | `stage/nav_x5/probe_queue_x5_v2.sh` (x5 only) | the same event line, then the marker plus a valid `run_summary.json` (6 h cap), then a probe slot (`go_probe.sh` allows 2 queued probes) | `logs/nav_x5/probe_queue_x5_v2_status.txt` |
| 3988079 | `stage/nav_x5/finish_probes_x5_v2.sh` | `WATCH_EXIT` in `logs/nav_x4/probe_watch_x5.txt` and X2's `PROBE_RESULT x2` line | `logs/nav_x5/finish_probes_x5_v2.log`; `PROBE_RESULT x5 ...` (vs s1250, t300, x2) in `logs/nav_x4/status.txt`; read-out `logs/nav_x5/probe_readout_x2_x3_x5.{txt,json}` |

State at 06:16 ET: trace p0 `179137` submitted 06:13:36 (gate passed); p1 and p2 wait for a `general` slot (5 of ours there). Probe job `logs/nav_x4/probe_x5/` built (`make_probe_job` rc 0); `go_probe` refuses while two probes are queued (x2 running, x3 pending). The old finisher `stage/nav_x5/finish_probes_x5.sh` (pid 3778874) marked x5 skipped at 04:59 ET and stays alive to write the x2 and x3 lines.

Trace resubmission after a node's full `/tmp`: not automated. By hand, once: `bash stage/nav_x5/go_x5.sh nav_x5t_p<k>_gen submit`, then restart the watch.

## X6 (job `179078`, held)
`logs/nav_x6/status.txt` held four lines and no completion, failure or watch-exit phrase, so nothing had misfired. The submitter and probe queue use the same unanchored `grep`, so any later sentence naming the completion event would trigger them as it did for X5, and the probe queue gives up after three `run_summary.json` reads in 6 min.
- Trace submitter pid 3810611: stopped with `kill`, replaced by `stage/nav_x6/submit_queue_x6_v2.sh` pid 3990405 (status `logs/nav_x6/submit_queue_x6_v2_status.txt`).
- Probe queue pid 3810610: stopped with `kill`, replaced by `stage/nav_x6/probe_queue_x6_v2.sh` pid 3990406. It appends to the old status file `logs/nav_x6/probe_queue_status.txt`, so the finisher still sees `GIVEUP x6:` there.
- Finisher pid 3810612: kept. It waits only for `WATCH_EXIT` in `logs/nav_x4/probe_watch_x6.txt` (written only by `watch_probe.sh`) or `GIVEUP x6:` in the queue status file. Neither can match a sentence.
- Death watch pid 3807168: kept. It writes the events and reads no status file.

The X6 watch writes the zone as `ET`; the new pattern `E[SD]?T` matches it. The stops are recorded in `logs/nav_x6/status.txt`, in the old queues' status files and in `/data3/jjyeung/orch_n13_20261026/STOP_NOTICES.md`. X7's tooling (`stage/nav_x7/`) was not touched.
