# Second hostile read: v2 of the in-job staging of the `m544` baseline weights (read-only)

You are an independent reviewer from a different model family than the builder. You have Read, Grep and Glob only. A first hostile read of v1 returned FAIL with nine findings. The builder says v2 closes all nine. Your job: decide for each finding whether v2 really closes it, and find any new defect that v2 introduced. v2 is 2.5 times the size of v1, so new surface is the main risk. Do not praise, do not suggest style changes.

## Why this exists

A navigation baseline run, `N1_v4`, fine-tunes a backbone called `m544` under a signed-off training recipe on a Slurm cluster (4 GPUs, 2,500 steps). The persistent cluster path that held the `m544` weights was wiped, so the job now stages them from four tar parts in a GCS bucket and points the signed-off launcher at them through environment overrides. The launcher lives inside a signed-off code tar that must not change. The sealed baseline results this run is compared against used the weights certified by an artifact file whose sha256 is `1d6eeb28f51688c414cfe069d3d9da2f9308a4d8cc7b80261b14a5973c5f15ef`. The worst outcome is a run that silently loads other weights. The second worst is a job that holds four GPUs and then dies, or a healthy run that a monitoring agent stops because the launch brief told it to check the wrong thing.

## Read exactly these (paths relative to your working directory)

- `reports/audit_n1_v4_m544_wrapper_astra.md` : the nine findings from the first read
- `reports/receipt_n1_v4_m544_from_gcs_fix1.md` : the builder's closure table (claims, not facts)
- `stage/n1_v4_m544_from_gcs/orchard_submit_gcs_m544_v2.sh` : the v2 wrapper
- the diff files beside it (v2 against the original helper, v2 against v1) and `stage/n1_v4_m544_from_gcs/v2_parts/`
- `stage/n1_v4_m544_from_gcs/selftest_v2/` : the v2 tests and their recorded output
- `stage/n1_v4_m544_from_gcs/code/` : contents of the signed-off code tar (launcher `work_nav_e2e_vla/orchard_train_nav_vla.sh`, trainer `train_nav_vla.py`, `nav_policy.py`)
- `stage/n1_v4_m544_from_gcs/index/` and `small_members/` : the tar index and small members of the surviving archive
- `briefs/brief_orchard_nav_n1_v4_full2500_gcs_m544.md` : the launch brief for this run
- `briefs/brief_orchard_nav_n0_v4_full2500.md`, `briefs/brief_orchard_nav_s2_full2500.md`, `briefs/brief_orchard_nav_n1_v4_full2500.md` : three sibling briefs whose step-250 monitoring check was edited

Do not read other directories.

## What to decide

1. For each of the nine findings: CLOSED, PARTLY CLOSED or OPEN in v2, with the file and line that shows it. Trace the code; do not rely on the receipt.
2. New defects in v2. In particular:
   - the embedded interpreter step that compares the manifest map against measured bytes: which interpreter runs, can it be missing or different in the job, what happens on a parse error, and is the comparison exact in both directions (no missing file, no extra file);
   - the refusals added for work roots, base-model directory contents, overlays and code-directory variables: can any of them refuse a legitimate first run of this job on a freshly rebuilt cluster environment, wasting a queue slot;
   - the time caps (30 minutes for download, 60 minutes for staging): what is killed when a cap fires, and do exit code and log line still appear;
   - permission changes on the staged tar and its directory: can they break the launcher's own extraction or the job's cleanup;
   - quoting, heredocs and variable expansion between the submit side and the job side (a value expanded at submit time that should expand in the job, or the reverse);
   - anything that now behaves differently for other arms or job types despite the claim of byte-identical dry runs.
3. The step-250 monitoring check in the four briefs: after the edit, does each brief tell the monitoring agent to check something that the trainer really produces at step 250 (verify in `train_nav_vla.py` and the launcher), with the right path pattern? Is the dry-run command in the new brief truly unable to submit a job?
4. Residual risks the builder lists (the launcher never hashes the final checkpoint directory; the launcher re-reads the base model directory after the wrapper's check; an unhashed code download in the launcher): for each, say how likely it is to produce wrong weights in practice on a job-private scratch directory, and whether a cheap wrapper-side mitigation exists that v2 does not use.

## Output (at most 60 lines)

First line: `VERDICT: PASS`, `VERDICT: PASS-WITH-FIXES` or `VERDICT: FAIL`. Use FAIL only if a path to wrong weights or to a wasted multi-hour GPU job remains that the builder can fix outside the signed-off tar.
Then the nine-finding closure list, one line each. Then new findings, most severe first, each with file and line, the concrete sequence of events, the cost, the smallest fix, and `CONFIRMED` or `PLAUSIBLE`. End with the checks that found nothing.
