# Lane: `spatial_v2_v11/devdir98_readings_launch` — read five checkpoints on the new direction set and write out the three differences that decide the next step

Workspace: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` (relative paths resolve here). You run on `trinity-2-18`. Record times with `TZ=America/New_York date`; write the zone as `EST` in status lines.

## Why

The Spatial-V2 question-answering checkpoint could not be sealed because it loses relative-direction questions to the matched control (the plain backbone trained on the same rows, B1′). A retraining on the native input layout finished this morning (Stage 2 = N2, Stage 3 = N3, weights `e58af63c…`). Whether it repaired the loss cannot be read on the development set R0-dev, whose 576 direction items give a paired difference a standard error of about 2 points. A design lane therefore built and froze **DevDir-98**: 6,782 direction items from the development rooms, standard error about 0.7 (`reports/design_direction_causal_test.md`; read all of it, sections on the set, the readings and the decision rule twice; set declaration `stage/dir_causal/set/DECLARATION.md`; read-out `stage/dir_causal/decide/readout_devdir98_v3.py`; reading scripts `stage/dir_causal/read/scripts/`). No model has been read on it yet. Three differences on it decide what happens next:

1. **N3 against B1′ primary**: the orchestrator ruled at 12:46 EST, before any N3 reading existed, that N3 goes to the frozen holdout gate once for the weak claim only if, among other conditions, its DevDir-98 direction mean is no more than 1.0 below B1′ primary and no direction family is more than 2.0 below (`logs/gate_v3/rulings.txt`, `N3_WEAK_CLAIM_SCREEN_RULING`). A seal is what the manipulation and navigation fine-tunes wait for.
2. **G0-nat**: N2 against B1′ after phase 1 (its step-matched control): does the native recipe have a Stage-2 direction gap at all. Only a PASS justifies about 5 block-hours per causal arm.
3. **G0-raw**: the raw-trained Stage-2 parent against B1′ after phase 1.

Your job: launch the five readings, watch them, and write those three read-outs by the rules already fixed. You change no rule and no threshold.

## What to do

1. **Readings**, each once, in this order, all on `general`:
   - `dd98` reading of N3 (the filled script the design lane left; confirm it names bundle sha `e58af63c1efccd3ec880a541c1e109102a2cfb368a2401cbc31406c42b35c428` and the native switches the bundle declares);
   - B1′ primary;
   - N2;
   - B1′ after phase 1;
   - the raw-trained Stage-2 parent read natively.
   The built scripts may ask for two GPUs for the B1′ readings: **`general` gives us one GPU per job**, so make one-GPU, one-shard variants where needed (a diff beside each; the self-checking dry run must pass on the variant; the reading must still match the set's answer-free item-set digest). Use the per-job time limits the measured rates need on one GPU, with margin. The held 4-GPU read pack (`stage/dir_causal/read/read_pack.sh`) is **not** used: it shares output prefixes with these readings, and the 4-GPU block is committed.
2. **Priority.** The first two readings (N3, B1′ primary) carry no `--nice`. The other three carry `--nice=50`: they must yield to the holdout gate's own jobs if the orchestrator starts a gate attempt tonight. N3's slot check (`a15_nat_slot_s3nn`) and wrong-scene control (`a15_r0_s3nnws_gen`) are already queued by another lane and go first; you do not touch them.
3. **Read-outs** by a detached finisher, each as soon as its two readings exist:
   - `DD98_N3_VS_B1P <direction-mean difference with its room-clustered 95% interval; the three family differences with intervals; n items; WEAK_SCREEN_B MET|NOT_MET>` where MET means exactly: mean difference ≥ −1.0 and no family difference below −2.0 (point estimates), as the ruling words it. Use the read-out's `gap` statistic for the numbers; the MET line is this ruling's arithmetic on them and nothing else.
   - `G0_NAT <PASS|FAIL> <D, interval>` and `G0_RAW <PASS|FAIL> <D, interval>` exactly as `readout_devdir98_v3.py gap` prints them (a FAIL means the gap did not meet the trigger, not that it is closed; say so in the line).
   Also, as context lines without any rule: N3 against N2, N3 against `v12b_native` if a `v12b_native` reading on the set exists (do not add one), N2 against the raw parent.
4. A job that fails for an infrastructure reason is re-run once unchanged under a new label; a second failure is reported, not worked around.

## Queue rules
- **Every job of this lane goes on `general`** (`-p general -q general_qos`, 1 GPU): it runs ONE job of ours at a time and holds FIVE submitted. **Nothing of this lane is submitted to `advanced`.** A detached feeder with a status file submits one job at a time: only when `squeue -u jjyeung -h -p general | wc -l` is 3 or less, at most 2 of this lane's jobs there at once, one poll every 3 minutes at most.
- While a file named `logs/dd98_read/PAUSE` exists the feeder submits nothing.
- You hold, release, cancel or change no job that is not yours (`174491` and `174492` are never touched; `a15_nat_slot_s3nn`, `a15_r0_s3nnws_gen`, `a15_r0_dirband_gen`, every `advanced` job and anything else in the queue belongs to another lane or to the chain).

## Limits
- DevDir-98 and the existing development readings only. No file of the holdout R1-dev of any kind; nothing under `logs/gate_v3/QUARANTINE_R1DEV_GOLD_EQUIVALENT_DO_NOT_OPEN/`; no benchmark data; no training job. The set's ground truth and per-item predictions stay under `stage/dir_causal/`, `stage/dd98_read/`, `logs/dir_causal/` and `logs/dd98_read/`; none reaches a training-data lane or the repository.
- Each reading once. Nothing in `stage/dir_causal/`, `stage/gate_v3/` or `stage/qa_n3_eval/` is edited (copy what you need under `stage/dd98_read/`). The set, its manifest and the read-out's rules are frozen.
- **Disk:** `/scratch` on `trinity-2-18` has about 5 GB free. Write nothing large there: fetched predictions are small and fine; any intermediate above 200 MB goes under `/tmp/dd98_read_$USER/` and is not needed afterwards. If a write fails for lack of space, stop and report `BLOCKED disk`.
- Orchard: plain `ssh orchard`, `ssh -o BatchMode=yes -o ConnectTimeout=45` under `timeout 90` (150 for submissions), at most 2 sessions at a time, one poll a minute per watcher. GCS only through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, new prefixes only; no weight downloads to Trinity.
- If the permission classifier refuses an `ssh orchard` command, do not try another route and do not ask anyone to run it: write `BLOCKED classifier` with the exact command and carry on with what remains.
- Trinity: compute nodes only; no broad scans of `/home` or `/data*`; exact paths; if a session or copy dies or hangs, stop without retry loops and report.
- No Git. No deletions of any kind, by you or by scripts you run. Write any file whose text contains deletion command words with the Write tool, not a shell heredoc. New files under `stage/dd98_read/`, `logs/dd98_read/` and `reports/`; nothing under `/scratch/jjyeung/repo_distill_push`.
- You will be made to hand back after a stretch of waiting: the feeder, every watch and every read-out are detached processes with a status file, anchored waits (`^[0-9-]+ [0-9:]+ E[SD]?T KEYWORD` plus the job id) and a death watch on each job (`READ_FAILED <name> <jobid> <state>`).

## Launch and monitoring cadence
After each submission check every minute that the job exists and, once it runs, that it is alive; these evaluation jobs keep a quiet live log, so judge progress by the job's state and elapsed time against its expected duration, not by log growth, and alarm only when a job runs 30% past its expected time. Once a job is stably running, every 5 minutes (the detached watcher takes this over).

## Status file
`logs/dd98_read/status.txt`, one line per event, ET time first. Keywords: `STARTED`, `VARIANT_READY`, `FEEDER <pid and rule>`, `SUBMITTED <name> <jobid>`, `READ_DONE <name>`, `READ_FAILED`, `DD98_N3_VS_B1P`, `G0_NAT`, `G0_RAW`, `CONTEXT <one line>`, `BLOCKED`.

## Report (at most 10 lines)
The five readings with their job ids, GPU counts and expected end times at the measured rates; what differs between each built script and its variant; the feeder's and finisher's pids and what each still has to do; anything that failed. Receipt: `reports/receipt_devdir98_readings_launch.md`.
