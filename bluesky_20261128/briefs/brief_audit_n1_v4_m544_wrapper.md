# Hostile read: in-job staging of the `m544` baseline weights from GCS (read-only)

You are an independent reviewer from a different model family than the builder. You have Read, Grep and Glob only. Your job is to find ways this build can go wrong. Do not praise, do not suggest style changes.

## Why this exists

A navigation baseline run, `N1_v4`, fine-tunes a backbone called `m544` under a signed-off training recipe on a Slurm cluster (4 GPUs, 2,500 steps). Its launcher used to read the `m544` weights from a persistent cluster path. That path was wiped and may be wiped again. A copy of the same export survives in a GCS bucket as four tar parts (4 x 5,395,758,080 B). The build under review stages those parts inside the job and points the launcher at them through environment overrides. The launcher lives inside a signed-off code tar that must not change. The sealed baseline results that this run is compared against used the weights certified by an artifact file whose sha256 is `1d6eeb28f51688c414cfe069d3d9da2f9308a4d8cc7b80261b14a5973c5f15ef`. If this run silently loads any other weights, the baseline comparison is invalid; that is the worst outcome. The second worst is a job that burns GPU hours and then fails.

## Read exactly these (paths relative to your working directory)

- `stage/n1_v4_m544_from_gcs/orchard_submit_gcs_m544.sh` : the wrapper (the original submit helper plus insertions)
- `stage/n1_v4_m544_from_gcs/orchard_submit_gcs_m544.diff` : wrapper versus the original helper
- `stage/n1_v4_m544_from_gcs/scripts/` : staging function sources and helpers
- `stage/n1_v4_m544_from_gcs/code/` : contents of the signed-off code tar; the launcher is `work_nav_e2e_vla/orchard_train_nav_vla.sh` (the `m544` block is near lines 350-385)
- `stage/n1_v4_m544_from_gcs/index/` and `stage/n1_v4_m544_from_gcs/small_members/` : tar member index and the small members fetched from the surviving tar
- `stage/n1_v4_m544_from_gcs/selftest/` : the builder's tests
- `reports/receipt_n1_v4_m544_from_gcs.md` : the builder's own account (treat as claims, not facts)
- `briefs/brief_orchard_nav_n1_v4_full2500_gcs_m544.md` : the new launch brief; `briefs/brief_orchard_nav_n1_v4_full2500.md` is the one it replaces

Do not read other directories.

## Questions to attack

1. **Wrong weights.** Can staging report success while the launcher ends up loading weights other than those certified by artifact `1d6eeb28...`? Check the hash chain link by link (artifact file, the manifest it names, each weight shard, the index file). Is every shard hashed with sha256 inside the job, from the bytes the launcher will read? Is there a window between verification and the launcher's own `tar xf` in which a different file could be read? Can a `heads.pt` reach the init checkpoint? Is the member-list check exact (extra members, duplicate member names where a later one overrides an earlier one, path traversal, links)?
2. **Assembly.** Four parts are written in parallel into one file. Are the offsets right? Are short reads, partial writes, a failed background download, or a download that exits zero with too few bytes all detected? Does the re-read hash cover exactly each part's region? Any dependence on `dd` / `tar` / `stat` flags that may be missing on an older cluster image?
3. **Shell control flow.** `set -e`, `pipefail`, background jobs and `wait`: can a failed child be ignored? Do exit codes propagate so the job stops before the launcher starts? Does the insertion disturb the helper's existing traps or log mirroring?
4. **Arm detection and skips.** Staging runs only for the `N1` arm and only when `M544_GCS_PREFIX` is set. Can an `N1` run skip staging by accident (variable unset, arm passed in a third way, case differences)? If it does skip, does the launcher then fail closed, or can it start training from other weights?
5. **Other arms.** With the wrapper in place of the original helper, is behaviour for every other arm and job type byte-for-byte the same as before? Verify from the diff that no original line changed.
6. **Overrides.** Do `M544_TAR`, `M544_PRE`, `M544_ART` and `M544_ART_SHA` reach the launcher process with the intended values (export scope, quoting, `sbatch --export` behaviour, a job script that re-sources defaults)?
7. **Disk and time.** Is the free-space check correct for where the tar and the extraction land? What happens on a resubmitted or requeued job that finds an already-staged tar?
8. **Launch brief.** Does the new brief's command match the wrapper's interface? Does it differ from the old brief anywhere besides the `m544` source? Could following it launch a different arm, recipe or step count?
9. **Tests.** Which of the builder's claims are covered by the self-tests, and which rest only on reading? Name the most important untested path.

## Output (at most 70 lines)

First line: `VERDICT: PASS`, `VERDICT: PASS-WITH-FIXES` or `VERDICT: FAIL`.
Then findings, most severe first. For each: file and line, the concrete sequence of events that goes wrong, what it would cost, and the smallest fix. Mark each finding `CONFIRMED` (you traced it in the code) or `PLAUSIBLE` (depends on cluster behaviour you cannot see). End with the checks you performed that found nothing.
