#!/usr/bin/env bash
# Self-checking dry run of the fallback rerun submit_s3_v12b_cov_r2.sh. Submits nothing (sbatch is shadowed in dry mode and
# the helper exits before sbatch under ORCH_SUBMIT_DRY_RUN=1). ONE ssh session: squeue before, dry run, squeue after.
#   bash dry_selfcheck_r2.sh            # plain variant
#   R2_AFTERNOTOK=178629 bash dry_selfcheck_r2.sh   # variant pre-queued behind 178629 (afternotok dependency)
# PASS only if: rc=0; the first non-warning stdout line is "DRY RUN (not submitted):"; squeue -u jjyeung shows no new job;
# the payload is byte-identical to job 178629's dry-run payload; the sbatch prefix equals 178629's with only
# "-J a15_s3_final --time=06:00:00" replaced by "-J a15_s3_r2 --time=08:00:00" (+ the dependency in the afternotok variant);
# the parent bundle and hash are the s2_v12_lm ones.
set -uo pipefail
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
D="${WS}/stage/s3_v12b_timelimit"; F="${D}/submit_s3_v12b_cov_r2.sh"
L="${WS}/stage/s3_v12b_launch"
TAG="${R2_AFTERNOTOK:+_afternotok}"
OUT="${D}/dry_r2${TAG}.out"; ERR="${D}/dry_r2${TAG}.err"
bash -n "$F" || { echo "SELFCHECK_FAIL bash -n"; exit 1; }
{
  echo 'B=$(squeue -u jjyeung -h -o %i | sort | tr "\n" " "); echo "SQRC_BEFORE=$?" >&2'
  echo "MODE=dry R2_AFTERNOTOK='${R2_AFTERNOTOK:-}' bash -s <<'R2_SCRIPT_END'"
  cat "$F"
  echo 'R2_SCRIPT_END'
  echo 'echo "DRY_RC=$?" >&2'
  echo 'A=$(squeue -u jjyeung -h -o %i | sort | tr "\n" " ")'
  echo 'echo "SQ_BEFORE=$B" >&2; echo "SQ_AFTER=$A" >&2'
} | timeout 150 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' > "$OUT" 2> "$ERR"
SRC=$?
RC=$(grep -oE '^DRY_RC=[0-9]+' "$ERR" | cut -d= -f2)
BEFORE=$(grep '^SQ_BEFORE=' "$ERR" | cut -d= -f2-); AFTER=$(grep '^SQ_AFTER=' "$ERR" | cut -d= -f2-)
NEW=$(comm -13 <(tr ' ' '\n' <<<"$BEFORE" | sed '/^$/d' | sort) <(tr ' ' '\n' <<<"$AFTER" | sed '/^$/d' | sort) | tr '\n' ' ')
FIRST=$(grep -v -E '^\s*$|^WARN|NumPy|tcp_upload|increasing_the_tcp' "$OUT" | head -1)
sed -n '3,$p' "$OUT" > "${D}/payload_r2${TAG}.txt"
PAYOK=no; cmp -s "${D}/payload_r2${TAG}.txt" "${L}/payload_s3_v12b_dry.txt" && PAYOK=yes
SB=$(sed -n '2p' "$OUT" | sed -E 's/^ +//; s/ +/ /g; s/ --wrap <[0-9]+-byte wrap>$//')
REF=$(sed -n '2p' "${L}/dry_s3_v12b_cov_filled.out" | sed -E 's/^ +//; s/ +/ /g; s/ --wrap <[0-9]+-byte wrap>$//')
WANT=$(sed -e 's/-J a15_s3_final --time=06:00:00/-J a15_s3_r2 --time=08:00:00/' <<<"$REF")
[ -n "${R2_AFTERNOTOK:-}" ] && WANT=$(sed -e "s/--time=08:00:00/--time=08:00:00 --dependency=afternotok:${R2_AFTERNOTOK}/" <<<"$WANT")
SBOK=no; [ "$SB" = "$WANT" ] && SBOK=yes
INFO=$(grep '^WARN-INFO' "$ERR")
PAROK=no; grep -q 's2_bundle=gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v12_lm/consolidated_bundle s2_sha=4311adb481b5d8b7a870ac8a79cd708b638565901e537c7fe4ff79234cf5c17e' <<<"$INFO" && PAROK=yes
echo "$(TZ=America/New_York date '+%F %T %Z') ssh_rc=${SRC} dry_rc=${RC:-?} first_line='${FIRST}' new_jobs='${NEW}' squeue_before='${BEFORE}'"
echo "payload_identical_178629=${PAYOK} sbatch_prefix_as_expected=${SBOK} parent_ok=${PAROK}"
echo "sbatch: ${SB}"
echo "${INFO}"
if [ "${SRC}" = 0 ] && [ "${RC:-1}" = 0 ] && [ "$FIRST" = "DRY RUN (not submitted):" ] && [ -z "${NEW// /}" ] && [ -n "${BEFORE// /}" ] \
   && [ "$PAYOK" = yes ] && [ "$SBOK" = yes ] && [ "$PAROK" = yes ]; then
  echo SELFCHECK_PASS
else
  echo SELFCHECK_FAIL; exit 1
fi
