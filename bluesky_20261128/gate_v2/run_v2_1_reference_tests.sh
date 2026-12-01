#!/usr/bin/env bash
# Reference tests of the v2.1 gate tooling on v1.1, the old Stage-2 parent and B0 (no candidate reading is used).
#   bash run_v2_1_reference_tests.sh            -> logs/gate_v2/v2_1_tests/<UTC>/ (one file per test + SUMMARY.md)
# Each test states the result it must produce; SUMMARY.md ends ALL_TESTS_PASS or SOME_TESTS_FAIL (exit 1).
# Inputs (all reference readings): R0-dev predictions downloaded by the v2 procedure test
# (logs/gate_v2/verdict_s2parent_5529a5a3/20261201T132859Z/{v11,parent,b0}), v2 geometry/slot outputs (logs/gate_v2/refs/),
# and the v2.1 geometry re-runs gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/{v11_9d0dbf45,s2parent_5529a5a3}/geom_v2_1/
# (downloaded here; tests that need one are SKIPPED when it is absent). Synthetic fixtures are labelled SYNTHETIC.
set -uo pipefail
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
GV="${WS}/stage/gate_v2"; L="${WS}/logs/gate_v2"
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
B=gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2
T="${L}/v2_1_tests/$(date -u +%Y%m%dT%H%M%SZ)"; mkdir -p "${T}"
R0="${L}/verdict_s2parent_5529a5a3/20261201T132859Z"
V11SHA=9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad
PARSHA=5529a5a3cf663e956210cb0927dbcc86b27595812e64df3537e83b9716f07385
B0SHA=017d6fcd99c21be1711b2e8a2136e2d9def97fd935553ec346660f7977ed7aa4
SUM="${T}/SUMMARY.md"
NFAIL=0
echo "# v2.1 reference tests ($(TZ=America/New_York date '+%F %T %Z'); host $(hostname -s))" > "${SUM}"
echo >> "${SUM}"
run() {  # <name> <expected extended regex> <description> <command...>: saves output to <name>.md, checks the expectation
  local n="$1" want="$2" desc="$3"; shift 3
  "$@" > "${T}/${n}.md" 2>&1; local rc=$?
  local res ok
  res=$(grep -E '^(T4\(iii\) v2\.1:|T4\(iv\):|T4\(ii\) v2\.1:|OUTCOME:|SYNTHETIC fixture|RUN_TO_RUN|UNIT_TESTS|Traceback|[A-Za-z]*Error)' "${T}/${n}.md" | sed 's/^/    /')
  if [ -z "${want}" ] || grep -q -E "${want}" "${T}/${n}.md"; then ok="as expected"; else ok="**UNEXPECTED** (wanted /${want}/)"; NFAIL=$((NFAIL + 1)); fi
  printf -- '- **%s** (rc %s, %s): %s\n%s\n' "${n}" "${rc}" "${ok}" "${desc}" "${res}" >> "${SUM}"
}
# v2.1 geometry re-runs (jobs 178441, 178443)
for lab in v11_9d0dbf45 s2parent_5529a5a3; do
  mkdir -p "${T}/geom_v2_1_${lab}"
  for f in geom_summary.json geom_k1_heldout.json geom_hab90.json geom_hab90_per_episode.json; do
    "${G}" storage cp "${B}/${lab}/geom_v2_1/${f}" "${T}/geom_v2_1_${lab}/${f}" >/dev/null 2>&1 || true
  done
done
V2V="${L}/refs/v11_9d0dbf45/geom"; V2P="${L}/refs/s2parent_5529a5a3/geom"
V21V="${T}/geom_v2_1_v11_9d0dbf45"; V21P="${T}/geom_v2_1_s2parent_5529a5a3"
hv=0; [ -s "${V21V}/geom_summary.json" ] && hv=1    # v1.1 re-run 178441 present
hp=0; [ -s "${V21P}/geom_summary.json" ] && hp=1    # parent re-run 178443 present
GC=("${PY}" -B -I "${GV}/geom_compare_v2_1.py")
# --- geometry (A1) ---
run G1_parent_v2run_vs_v11_rerun '^T4\(iii\) v2\.1: INVALID .*per-unit values missing' \
  "parent (v2 run 178400, no Hab90 per-episode values) vs v1.1 re-run 178441: INVALID, no fallback (A1.3-A1.4); K1 rows still shown" \
  "${GC[@]}" --candidate-dir "${V2P}" --v11-dir "${V21V}" --parent-dir "${V2P}" --out "${T}/G1_geom_verdict.json"
GPAR="${T}/G1_geom_verdict.json"; GV11=""
if [ "${hv}" = 1 ] && [ "${hp}" = 1 ]; then
  run G2_parent_vs_v11_v2_1_reruns '^T4\(iii\) v2\.1: PASS' \
    "parent vs v1.1 on the v2.1 re-runs 178443/178441 (all five metrics with per-unit SE)" \
    "${GC[@]}" --candidate-dir "${V21P}" --v11-dir "${V21V}" --parent-dir "${V21P}" --out "${T}/G2_geom_verdict.json"
  GPAR="${T}/G2_geom_verdict.json"
else
  echo "- G2: SKIPPED (parent v2.1 re-run 178443 not on GCS)" >> "${SUM}"
fi
if [ "${hv}" = 1 ]; then
  run G3b_v11_rerun_vs_itself '^T4\(iii\) v2\.1: PASS' "v1.1 re-run as candidate vs itself (identity)" \
    "${GC[@]}" --candidate-dir "${V21V}" --v11-dir "${V21V}" --out "${T}/G3b_geom_verdict.json"
  GV11="${T}/G3b_geom_verdict.json"
  run S0_fixture '^SYNTHETIC fixture' "SYNTHETIC: the parent's K1 per-clip values (v2 run) with v1.1's Hab90 rows, unshifted" \
    "${PY}" -B -I "${GV}/make_geom_fixtures_v2_1.py" "${V2P}" "${T}/fixture_S0" 0 "hab_from:${V21V}"
  run S0_vs_v11 '^T4\(iii\) v2\.1: PASS' \
    "SYNTHETIC S0 vs the v1.1 re-run: the parent's K1 delta1 deficit +0.00522 passes on its 0.0064 allowance (A1.1)" \
    "${GC[@]}" --candidate-dir "${T}/fixture_S0" --v11-dir "${V21V}" --out "${T}/S0_geom_verdict.json"
  for spec in "S1|${V21V}|0.006||^T4\(iii\) v2\.1: FAIL .*k1_delta1 regressed by 0\.006000 > allowance 0\.005000" \
              "S2|${V2P}|0.0015|hab_from:${V21V}|^T4\(iii\) v2\.1: FAIL .*k1_delta1 regressed by 0\.0067" \
              "S3|${V2P}|0.005|hab_from:${V21V}|^T4\(iii\) v2\.1: FAIL .*k1_delta1 regressed by 0\.0102" \
              "S4|${V21V}|0|rename_first_clip|^T4\(iii\) v2\.1: INVALID .*unit ids differ" \
              "S5|${V21V}|0.012|scatter:0.06|^T4\(iii\) v2\.1: FAIL .*k1_delta1 regressed by 0\.010868 > allowance 0\.010000" \
              "S6|${V21V}|0|nan_clips:0|^T4\(iii\) v2\.1: FAIL .*COVERAGE_LOSS" \
              "S7|${V21V}|0|frac_episode_id|^T4\(iii\) v2\.1: INVALID .*non-integer episode_id" \
              "S9|${V21V}|0|nan_clips:all|^T4\(iii\) v2\.1: FAIL .*COVERAGE_LOSS: candidate has no finite delta1 on 53 units"; do
    IFS='|' read -r sn src sh opt want <<<"${spec}"
    run "${sn}_fixture" '^SYNTHETIC fixture' "SYNTHETIC fixture from $(basename "$(dirname "${src}")")/$(basename "${src}"): K1 delta1 lowered by ${sh} on every clip ${opt}" \
      "${PY}" -B -I "${GV}/make_geom_fixtures_v2_1.py" "${src}" "${T}/fixture_${sn}" "${sh}" ${opt}
    run "${sn}_vs_v11" "${want}" "SYNTHETIC: fixture ${sn} as candidate vs the v1.1 re-run" \
      "${GC[@]}" --candidate-dir "${T}/fixture_${sn}" --v11-dir "${V21V}" --out "${T}/${sn}_geom_verdict.json"
  done
  run S8_fixtures '^SYNTHETIC fixture' "SYNTHETIC: a v1.1 copy with NaN on clip 1 and a candidate with NaN on clip 0 (loses one unit, gains one)" \
    bash -c "'${PY}' -B -I '${GV}/make_geom_fixtures_v2_1.py' '${V21V}' '${T}/fixture_S8_v11' 0 nan_clips:1 && '${PY}' -B -I '${GV}/make_geom_fixtures_v2_1.py' '${V21V}' '${T}/fixture_S8_cand' 0 nan_clips:0"
  run S8_vs_v11 '^T4\(iii\) v2\.1: FAIL .*COVERAGE_LOSS' "SYNTHETIC S8: losing one finite unit while gaining another is still a coverage FAIL" \
    "${GC[@]}" --candidate-dir "${T}/fixture_S8_cand" --v11-dir "${T}/fixture_S8_v11" --out "${T}/S8_geom_verdict.json"
  run G4_run_to_run 'RUN_TO_RUN v1\.1 178395 vs 178441: rot_med_deg max\|diff\| 0 over 53 clips \(identical: 53\); absrel max\|diff\| 0 over 53 clips \(identical: 53\); delta1 max\|diff\| 0 over 53 clips \(identical: 53\)' \
    "run-to-run: v2 job vs v2.1 job on the same weights (K1 per clip, Hab90 reported values)" \
    "${PY}" -B -I - "${V2V}" "${V21V}" "${V2P}" "${V21P}" <<'PYRR'
import json, math, sys
from pathlib import Path
def k1(d):
    return {r["capture_id"]: r for r in json.loads((Path(d) / "geom_k1_heldout.json").read_text())["native_k1_heldout"]["per_clip"]}
for name, a, b in (("v1.1 178395 vs 178441", sys.argv[1], sys.argv[2]), ("parent 178400 vs 178443", sys.argv[3], sys.argv[4])):
    if not (Path(b) / "geom_summary.json").is_file():
        print(f"RUN_TO_RUN {name}: v2.1 re-run not available")
        continue
    A, B = k1(a), k1(b)
    assert set(A) == set(B), "clip ids differ"
    out = []
    for f in ("rot_med_deg", "absrel", "delta1"):
        dif = [abs(float(A[c][f]) - float(B[c][f])) for c in A if math.isfinite(float(A[c][f])) and math.isfinite(float(B[c][f]))]
        out.append(f"{f} max|diff| {max(dif):.3g} over {len(dif)} clips (identical: {sum(1 for x in dif if x == 0.0)})")
    ha = json.loads((Path(a) / "geom_summary.json").read_text())["current"]
    hb = json.loads((Path(b) / "geom_summary.json").read_text())["current"]
    hab = {k: (ha[k], hb[k]) for k in ("hab90_fovfix_absrel", "hab90_fovfix_delta1")}
    print(f"RUN_TO_RUN {name}: " + "; ".join(out) + f"; Hab90 reported (v2 job, v2.1 job) {hab}")
PYRR
else
  echo "- G3b, G4, S0-S9: SKIPPED (v1.1 v2.1 re-run 178441 not on GCS)" >> "${SUM}"
fi
# --- slot (unchanged rule; verdict files for the read-out) ---
run SL1_parent_vs_v11 '^T4\(iv\): PASS' "slot: parent vs v1.1 (slot_compare.py unchanged)" \
  "${PY}" -B -I "${GV}/slot_compare.py" --candidate "${L}/refs/s2parent_5529a5a3/slot/slot_summary.json" \
  --v11 "${L}/refs/v11_9d0dbf45/slot/slot_summary.json" --out "${T}/SL1_slot_verdict.json"
run SL2_v11_vs_v11 '^T4\(iv\): PASS' "slot: v1.1 vs itself" \
  "${PY}" -B -I "${GV}/slot_compare.py" --candidate "${L}/refs/v11_9d0dbf45/slot/slot_summary.json" \
  --v11 "${L}/refs/v11_9d0dbf45/slot/slot_summary.json" --out "${T}/SL2_slot_verdict.json"
# --- rules no reference reading exercises (A2.2 cap, A3 outcomes 1/2/PENDING/INVALID, A4.6 boundary) ---
run U1_unit_tests '^UNIT_TESTS_PASS' "unit tests: A3 outcome mapping, A2.2 allowance, A4.6 boundary (57 pass, 58 fail)" \
  "${PY}" -B -I "${GV}/test_v2_1_units.py"
# --- R0-dev read-out (A2, A3, A4.6) ---
RO=("${PY}" -B -I "${GV}/gate_readout_v2_1.py" --reference-test)
run Q1_v11_as_candidate '^OUTCOME: REFERENCE TEST \(not a gate verdict\): 3 DO NOT SEAL: habit or score' \
  "read-out: v1.1 as the candidate (must still fail the habit checks)" \
  "${RO[@]}" --candidate "${R0}/v11/x/out/merged_preds.jsonl" --candidate-sha "${V11SHA}" \
  --candidate-label v11_9d0dbf45 --v11 "${R0}/v11/x/out/merged_preds.jsonl" --b0 "${R0}/b0/x/out/merged_preds.jsonl" \
  --parent "${R0}/parent/x/out/merged_preds.jsonl" ${GV11:+--geom-verdict "${GV11}"} --slot-verdict "${T}/SL2_slot_verdict.json"
run Q2_parent_as_candidate '^T4\(ii\) v2\.1: FAIL on object_counting \(B0 floor\), object_size_estimation \(B0 floor\) ' \
  "read-out: the old Stage-2 parent as the candidate (should fail for the right reasons only)" \
  "${RO[@]}" --candidate "${R0}/parent/x/out/merged_preds.jsonl" --candidate-sha "${PARSHA}" \
  --candidate-label s2parent_5529a5a3 --v11 "${R0}/v11/x/out/merged_preds.jsonl" --b0 "${R0}/b0/x/out/merged_preds.jsonl" \
  --parent "${R0}/parent/x/out/merged_preds.jsonl" --geom-verdict "${GPAR}" --slot-verdict "${T}/SL1_slot_verdict.json"
run Q3_b0_as_candidate '^T4\(ii\) v2\.1: FAIL on object_rel_direction_hard \(v1\.1 floor\), object_rel_direction_medium \(v1\.1 floor\), object_rel_distance \(v1\.1 floor\) ' \
  "read-out: B0 as the candidate (QA parts only; B0 has no geometry or slots)" \
  "${RO[@]}" --candidate-source hf_baseline --candidate "${R0}/b0/x/out/merged_preds.jsonl" \
  --candidate-sha "${B0SHA}" --candidate-label b0_prefill32 --v11 "${R0}/v11/x/out/merged_preds.jsonl" --b0 "${R0}/b0/x/out/merged_preds.jsonl" \
  --parent "${R0}/parent/x/out/merged_preds.jsonl"
if [ "${hv}" = 1 ]; then
  run Q5_no_qa_with_geometry_fail '^OUTCOME: 2 DO NOT SEAL: geometry or slot' \
    "QA predictions unavailable, geometry FAIL (SYNTHETIC S1 verdict, bound to v1.1's sha): outcome 2 is still decided (A3.2)" \
    "${RO[@]}" --no-qa "test: predictions withheld" --candidate-sha "${V11SHA}" --candidate-label SYNTHETIC_S1 \
    --geom-verdict "${T}/S1_geom_verdict.json" --slot-verdict "${T}/SL2_slot_verdict.json"
  run Q6_no_qa_geometry_pass '^OUTCOME: PENDING \(QA checks unavailable' \
    "QA predictions unavailable, geometry and slot PASS: PENDING, never a seal (A3.2)" \
    "${RO[@]}" --no-qa "test: predictions withheld" --candidate-sha "${V11SHA}" --candidate-label v11_9d0dbf45 \
    --geom-verdict "${T}/G3b_geom_verdict.json" --slot-verdict "${T}/SL2_slot_verdict.json"
fi
run Q4_v2_geom_verdict_refused 'T4\(iii\) geometry .*INVALID \(kind gate_v2_geom_verdict != gate_v2_1_geom_verdict\)' \
  "read-out: a v2 geometry verdict (kind gate_v2_geom_verdict) is not counted" \
  "${RO[@]}" --candidate "${R0}/parent/x/out/merged_preds.jsonl" --candidate-sha "${PARSHA}" \
  --candidate-label s2parent_5529a5a3 --v11 "${R0}/v11/x/out/merged_preds.jsonl" --b0 "${R0}/b0/x/out/merged_preds.jsonl" \
  --geom-verdict "${L}/verdict_s2parent_5529a5a3/20261201T132859Z/geom_verdict.json" --slot-verdict "${T}/SL1_slot_verdict.json"
echo >> "${SUM}"
if [ "${NFAIL}" = 0 ]; then echo "ALL_TESTS_PASS" >> "${SUM}"; else echo "SOME_TESTS_FAIL (${NFAIL})" >> "${SUM}"; fi
echo "tests written to ${T}" | tee -a "${SUM}"
cat "${SUM}"
[ "${NFAIL}" = 0 ]
