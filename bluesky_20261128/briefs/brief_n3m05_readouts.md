# Lane: `spatial_v2_v11/n3m05_readouts` — launch the merged checkpoint's two remaining readings, watch tonight's packs, and write every read-out by the rules already fixed

Workspace: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` (relative paths resolve here). You run on `trinity-2-18`. Record times with `TZ=America/New_York date`; write the zone as `EST` in status lines.

## Why

The gate refused the second Spatial-V2 question-answering checkpoint (N3) today over one family, direction medium (−4.29 against the matched control B1′ on the holdout). Tonight decides what is tried next. Three things land between about 20:40 and 21:50 EST on the campaign's 4-GPU block, all on the 6,782-item development set DevDir-98:

- pack `dd98_p2`, job `180144` (starts about 19:05 EST): the control B1′ primary (2 shards, about 1.54 h), v1.1 (about 1.84 h), and the merged checkpoint **n3m05** = N3 with its language model half-way to the control's (about 1.81 h);
- pack `dd98_p3`, job `180148` (after it, about 0.9 h): the quarter and three-quarter merges n3m025 and n3m075.

Two rules were fixed before any of these readings existed and you apply them, you do not change them:
- **the precondition C1** (`REPRODUCTION_RULE` in `logs/diag_dir_medium/status.txt`, 15:44:45 EST): does N3 minus the control on DevDir-98 medium reproduce the holdout's loss. The diagnosis lane's detached finisher (pid 2189611, `stage/diag_dir_medium/finisher.py`) writes `DD98_FAMILY` and `REPRODUCED` lines to that file and `logs/diag_dir_medium/readouts.md` when the control's reading lands; the 1-GPU lane's finisher (pid 1848614) writes `DD98_N3_VS_B1P` to `logs/dd98_read/status.txt`. You relay those, you do not recompute them unless one fails to appear within 20 minutes of the control's receipt (then say so and compute it with the same tools).
- **the fix rule** (`N3M05_DEV_RULING` in `logs/gate_v3/rulings.txt`; read it): precondition C1's upper bound below 0; ADVANCE iff the fix minus N3 on DevDir-98 medium ≥ +2.0 with the lower bound above 0, the fix minus the control on the direction mean ≥ −1.0 with no direction family below −2.0, and on R0-dev the paired macro against the control ≥ −0.50 with every habit band and the slot bar (drop ≥ −0.28) passing; NOT_THIS iff the medium gain's upper bound is below +2.0; otherwise INCONCLUSIVE. The tool exists and is tested: `stage/n3m05/readout_n3m05.sh` (`reports/receipt_n3m05_merge_build.md`; read all of it).

The orchestrator must choose the block's next long job at about 21:00 to 21:45 EST from your lines: a 5-hour retraining (only if C1 reproduces and the merge does not advance), or the 19-hour manipulation baseline.

## What to do

1. **Now: submit n3m05's R0-dev reading and its native slot check** on `general`, exactly as built and dry-run (`stage/n3m05/eval_v2/filled/3c1d7039b7b02621_20261203T222811Z/`: `timeout 120 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < …/r0dev_n3m05_native_submit.sh`, and `bash …/slot_n3m05_submit.sh`; re-run each one's dry mode first). Not the wrong-scene control. Count ours first (`squeue -u jjyeung -h -p general | wc -l`; at 5 wait and poll every 3 minutes). They carry `--nice=50` as built; the orchestrator holds the two older low-priority jobs (`a15_r0_dirband_gen`) so yours go first: write `SUBMITTED <name> <jobid>` at once so it can. Death watch on each; one unchanged re-run after an infrastructure failure.
2. **Watch both packs' bodies** by their output prefixes (`merged_receipt.json`), without touching the jobs (pack 2 already has a watcher, pid 2292567, writing `PACK2_BODY_DONE` to `logs/pack2/status.txt`; use its lines for pack 2 and do your own for pack 3). Fetch each merge member's predictions into `stage/n3m05_read/preds/<name>/` with the same identity, manifest and item-set checks the 1-GPU lane's finisher applies (`stage/dd98_read/dd98_lane.py`, function `finish`; read-out `stage/dir_causal/decide/readout_devdir98_v3.py`, item-set digest `stage/dir_causal/set/out/itemset_digest.json`).
3. **Write these lines, each within 10 minutes of its inputs existing:**
   - `C1 <REPRODUCED|…> <N3 − control on medium with its interval; easy; hard>` (relayed from the finisher's line, with its time);
   - `N3M05_DD98 <medium gain over N3 with interval; n3m05 − control per family and direction mean, with intervals; the DevDir-98 clauses' result>`;
   - `N3M05_R0DEV <macro, paired difference against the control with interval, every habit band>` and `N3M05_SLOT <drop with intervals against −0.28>` by the tools that produced `N3_R0DEV` and `N3_SLOT`;
   - `N3M05_RULE <ADVANCE|NOT_THIS|INCONCLUSIVE|DEFER> <every clause with its number>` from `readout_n3m05.sh`, printed again whenever a missing input arrives (the script never prints ADVANCE while a reading is unread; say which are unread);
   - `DOSE <for 0.25, 0.5, 0.75: medium gain over N3 and direction mean against the control, with intervals>` when pack 3 lands; it is a description, no rule attaches, and no member is preferred by it: say so in the line;
   - `V11_FLOOR …` is the diagnosis lane's finisher's line; relay it if it appears.
4. **A one-paragraph plain summary** in `reports/readout_n3m05_20261203.md` when the rule's line is final or at 23:30 EST, whichever comes first: what reproduced, what the merge gained and cost, what is still unread.

## Limits
- Submissions: the two 1-GPU `general` readings named in step 1 (and one unchanged re-run of each). Nothing on `advanced`, no training job. You hold, release, cancel or change no job that is not yours (`174491`, `174492`, the packs `180105`, `180144`, `180148`, the held `180024` and every other job belong to the chain or to another lane).
- **Development data only.** Nothing of any checkpoint is read on the holdout R1-dev; you open no R1-dev file; nothing under `logs/gate_v3/QUARANTINE_R1DEV_GOLD_EQUIVALENT_DO_NOT_OPEN/`; you run no gate verdict tool; no benchmark data. A merged checkpoint is not a gate candidate (`N3M05_DEV_RULING`): do not write that it "passes the gate" or "can be sealed"; the development rule's words are all you report.
- Nothing in `stage/n3m05/`, `stage/diag_dir_medium/`, `stage/dir_causal/`, `stage/dd98_read/`, `stage/qa_n3_eval/`, `stage/pack2/` or `stage/gate_v3/` is edited. New files under `stage/n3m05_read/`, `logs/n3m05_read/` and `reports/`.
- **Disk:** `/scratch` on this node has about 1.5 GB free and is falling. Small files only (predictions of a 6,782-item reading are a few MB: fine); anything above 50 MB goes under `/tmp/n3m05_read_$USER/`. If a write fails for lack of space, write `BLOCKED disk` if you can, switch your status file and outputs to `/tmp/n3m05_read_$USER/` and say so in your report.
- Orchard: plain `ssh orchard`, `ssh -o BatchMode=yes -o ConnectTimeout=45` under `timeout 90` (150 for submissions), at most 2 sessions, one poll a minute (its login node timed out twice today: three failed polls in a row are an outage, not a job failure; keep polling every 5 minutes). GCS only through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`; no weight downloads to Trinity.
- If the permission classifier refuses an `ssh orchard` command, do not try another route and do not ask anyone to run it: write `BLOCKED classifier` with the exact command and carry on.
- No Git. No deletions of any kind, by you or by scripts you run. Trinity: compute nodes only; no broad scans of `/home` or `/data*`; exact paths.
- You will be made to hand back after a stretch of waiting: every wait and every read-out is a detached process with a status file and anchored waits (`^[0-9-]+ [0-9:]+ E[SD]?T KEYWORD`); hand back once the two readings are submitted and the detached finisher is armed and tested on stand-in inputs.

## Launch and monitoring cadence
After each submission check every minute that the job exists and, once running, that it is alive (these evaluation jobs keep quiet logs: judge by state and elapsed time against the expected duration, alarm at 1.3 times it); once stably running, every 5 minutes (the detached watcher takes this over).

## Status file
`logs/n3m05_read/status.txt`, one line per event, ET time first. Keywords: `STARTED`, `SUBMITTED`, `FINISHER <pid>`, `READ_DONE <name>`, `READ_FAILED`, `C1`, `N3M05_DD98`, `N3M05_R0DEV`, `N3M05_SLOT`, `N3M05_RULE`, `DOSE`, `BLOCKED`.

## Report (at most 8 lines)
The two job ids and expected end times; the finisher's pid, what it writes and when; how it was tested; anything that failed.
