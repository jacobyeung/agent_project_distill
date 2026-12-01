# Diff read: v2 to v3 of the in-job staging wrapper for the `m544` baseline weights (read-only)

You are an independent reviewer from a different model family than the builder. You have Read, Grep and Glob only. Review one diff and the launch brief that uses it. Do not praise, do not suggest style changes, do not re-open decisions listed as accepted.

## Why this exists

A navigation baseline run, `N1_v4`, fine-tunes a backbone called `m544` under a signed-off training recipe on a Slurm cluster (4 GPUs, 2,500 steps). The cluster path that held the `m544` weights was wiped, so a wrapper around the submit helper stages the weights from GCS inside the job and points the signed-off launcher at them. Two hostile reads found defects; the orchestrator ruled which to fix, and v3 implements those rulings. The run it protects is compared against sealed baseline results, so the worst outcome is a run that silently uses other weights, another model configuration, or another recipe. The second worst is a queue slot wasted: one 4-GPU job at a time is all this account gets, so a job that refuses to start, or a healthy job that a monitoring agent stops, costs hours.

## Read exactly these (paths relative to your working directory)

- `stage/n1_v4_m544_from_gcs/orchard_submit_gcs_m544_v3_vs_v2.diff` : the change under review (about 390 lines)
- `stage/n1_v4_m544_from_gcs/orchard_submit_gcs_m544_v3.sh` : the result
- `reports/receipt_n1_v4_m544_from_gcs_fix2.md` : the builder's account (claims, not facts)
- `reports/reaudit_n1_v4_m544_wrapper_v2_astra.md` : the read that the rulings answer
- `briefs/brief_orchard_nav_n1_v4_full2500_gcs_m544.md` : the launch brief
- `stage/n1_v4_m544_from_gcs/code/work_nav_e2e_vla/orchard_train_nav_vla.sh`, `train_nav_vla.py`, `nav_policy.py` : the signed-off launcher and trainer (never changed)
- `stage/n1_v4_m544_from_gcs/selftest_v3/` : tests and recorded output

## The rulings v3 must implement

A. Pin by sha256 the non-weight base-model files the launcher copies into the init checkpoint, copy them into the job-private directory, verify, and hand that copy to the launcher as the base directory.
B. One deadline, counted from payload entry, for everything before the launcher starts; bounded final log flush.
G. A preflight mode that runs every pre-download check on the login node without downloading weights or submitting; in-job probes of the launcher's own disk check and imports before the 21.6 GB download; the launcher's skip of weight shards applied before any dangling-link rejection.
H. Arm N1 cannot queue with a code tar other than the signed one.
C (brief only). The launch command clears inherited training overrides before exporting its own values; the step-30 check compares effective recipe values with the sibling run N0_v4.
Accepted and out of scope: arm disagreement through sbatch export options; a same-user rename of the job-private directory; no hash of the final checkpoint directory; 0555 modes on job scratch.

## Questions

1. For each of A, B, G, H: does the diff implement it correctly? Give file and line.
2. Ruling A in depth. List what the launcher copies from the base directory for arm N1 and what the trainer, tokenizer and any image or video processor later load from the init checkpoint. Is every file they need either pinned and copied, or provably not needed? Name any file that is neither (for example a processor or chat-template file), and say what happens then: a crash at start, or a silent default that changes behaviour. Are the "optional" files handled so that an absent optional file cannot differ between this run and the sealed baseline without notice?
3. Can v3 refuse a legitimate first run on a freshly rebuilt cluster environment (Hugging Face cache layout with symlinks into a shared blob store, empty job-private scratch)? Trace the documented command in the brief from submit to launcher start.
4. The `unset` list in the brief's command: does it clear anything the launcher or the wrapper needs, or anything the same command then relies on? Is the order unset-then-export, on the side of the ssh where it matters?
5. The deadline: what exactly is killed when it fires, can it fire during a healthy 21.6 GB download at a slow but plausible rate, and do the exit code and the refusal line still reach the log?
6. Any place where the diff changes behaviour for other arms or job types.

## Output (at most 45 lines)

First line: `VERDICT: PASS`, `VERDICT: PASS-WITH-FIXES` or `VERDICT: FAIL`. Use FAIL only for a path to wrong weights, a wrong model configuration, a changed recipe, or a wasted multi-hour slot that follows from the documented command.
Then one line each for A, B, G, H, C. Then findings, most severe first, each with file and line, the concrete sequence of events, the cost, the smallest fix, and `CONFIRMED` or `PLAUSIBLE`. End with what you checked and found sound.
