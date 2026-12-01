#!/usr/bin/env bash
# Make the filled COPY of stage/s2_v12_prep/submit_s3_v12b_cov.sh (the original is left as it is) and run its self-checking
# dry run (no stand-ins: the filled values themselves). Submits nothing.
#   bash fill_and_dry_s3_v12b.sh <s2_v12_lm consolidated_bundle URI> <its dtype_manifest weights_sha256>
# PASS only if: the copy differs from the original in exactly the two placeholder lines; the first non-warning stdout line
# of the dry run is "DRY RUN (not submitted):"; the dry-run payload is byte-identical to job 178221's payload; the sbatch
# prefix equals 178221's; squeue -u jjyeung shows no new job.
set -uo pipefail
URI="${1:?bundle uri}"; SHA="${2:?sha256}"
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
SRC="${WS}/stage/s2_v12_prep/submit_s3_v12b_cov.sh"; D="${WS}/stage/s3_v12b_launch"
DST="${D}/submit_s3_v12b_cov_filled.sh"; OUT="${D}/dry_s3_v12b_cov_filled.out"
[[ "${SHA}" =~ ^[0-9a-f]{64}$ ]] || { echo "SELFCHECK_FAIL bad sha"; exit 1; }
[[ "${URI}" == gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v12_lm/consolidated_bundle ]] || { echo "SELFCHECK_FAIL unexpected uri ${URI}"; exit 1; }
if [ -e "${DST}" ]; then
  grep -q "^S2_BUNDLE_SHA256_PLACEHOLDER=\"${SHA}\"$" "${DST}" || { echo "SELFCHECK_FAIL ${DST} exists with another hash"; exit 1; }
else
  sed -e "s#^S2_BUNDLE_URI_PLACEHOLDER=\"__S2_V12_BUNDLE_URI__\"\$#S2_BUNDLE_URI_PLACEHOLDER=\"${URI}\"#" \
      -e "s#^S2_BUNDLE_SHA256_PLACEHOLDER=\"__S2_V12_BUNDLE_SHA256__\"\$#S2_BUNDLE_SHA256_PLACEHOLDER=\"${SHA}\"#" \
      "${SRC}" > "${DST}"
fi
bash -n "${DST}" || { echo "SELFCHECK_FAIL bash -n"; exit 1; }
diff "${SRC}" "${DST}" > "${D}/filled_vs_prepared.diff"
nd=$(grep -c '^>' "${D}/filled_vs_prepared.diff" || true)
[ "${nd}" = 2 ] && grep -q "^> S2_BUNDLE_URI_PLACEHOLDER=\"${URI}\"$" "${D}/filled_vs_prepared.diff" \
  && grep -q "^> S2_BUNDLE_SHA256_PLACEHOLDER=\"${SHA}\"$" "${D}/filled_vs_prepared.diff" || { echo "SELFCHECK_FAIL diff is not exactly the two placeholders"; exit 1; }
BEFORE=$(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'squeue -u jjyeung -h -o %i | sort' 2>/dev/null)
timeout 120 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'MODE=dry bash -s' < "${DST}" > "${OUT}" 2> "${OUT}.err"
RC=$?
AFTER=$(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'squeue -u jjyeung -h -o %i | sort' 2>/dev/null)
FIRST=$(grep -v -E '^\s*$|^WARN|NumPy|tcp_upload|increasing_the_tcp' "${OUT}" | head -1)
NEW=$(comm -13 <(echo "${BEFORE}") <(echo "${AFTER}") | tr '\n' ' ')
# payload = the dry-run lines after the sbatch line
sed -n '3,$p' "${OUT}" > "${D}/payload_s3_v12b_dry.txt"
PAYOK=no; cmp -s "${D}/payload_s3_v12b_dry.txt" "${D}/payload_178221.txt" && PAYOK=yes
SB=$(sed -n '2p' "${OUT}" | sed -E 's/^ +//; s/ +/ /g; s/ --wrap <[0-9]+-byte wrap>$//')
REFSB=$(head -1 "${D}/s3_v11_178221_submitline_and_env.txt" | sed -E 's/ --wrap .*$//')
SBOK=no; [ "${SB}" = "${REFSB}" ] && SBOK=yes
echo "rc=${RC} first_line='${FIRST}' new_jobs='${NEW}' payload_identical_178221=${PAYOK} sbatch_prefix_identical_178221=${SBOK}"
grep '^WARN-INFO' "${OUT}.err"
if [ "${RC}" = 0 ] && [ "${FIRST}" = "DRY RUN (not submitted):" ] && [ -z "${NEW// /}" ] && [ "${PAYOK}" = yes ] && [ "${SBOK}" = yes ] && [ -n "${BEFORE}" ]; then
  echo SELFCHECK_PASS
else
  echo SELFCHECK_FAIL; exit 1
fi
