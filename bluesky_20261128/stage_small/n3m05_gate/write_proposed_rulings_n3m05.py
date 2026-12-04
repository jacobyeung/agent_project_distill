"""Write the two proposed rulings for the merged checkpoint n3m05 (lane spatial_v2_v11/n3m05_gate_prep).

usage: python3 -B write_proposed_rulings_n3m05.py   -> stage/n3m05_gate/PROPOSED_RULINGS_N3M05.txt (line 1 binding, line 2 claim)
                                                       and stage/n3m05_gate/USER_THIRD_LOOK_RULING.template.txt

Line 1 holds two blanks, @@USER_LINE_TIME@@ and @@USER_LINE_SHA256@@: the time and the sha256 of the user's decision line,
which does not exist yet. After the orchestrator has written that line to logs/gate_v3/rulings.txt, fill_rulings_n3m05.py
fills both blanks from it and prints the two lines to issue. The binding ruling names the sha256 of
stage/n3m05_gate/gate_v3t/FROZEN_MANIFEST_V3T.sha256 as it is when this script runs.
"""
import hashlib
from pathlib import Path

WS = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128")
D = WS / "stage/n3m05_gate"
MF = D / "gate_v3t/FROZEN_MANIFEST_V3T.sha256"
SHA = "3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129"
N3 = "e58af63c1efccd3ec880a541c1e109102a2cfb368a2401cbc31406c42b35c428"
B1P = "1aaaf5c3104640d4567a2f818e4a194202295a9c43d4c475111841dd8c92be89"
TOOL = "18815588148d92bc5017c8dd29914158c0690006ca47f0967438fee6a94b9c44"
B = "gs://cmu-gpucloud-jjyeung/spatial_v2"
PRE = f"{B}/eval_r1dev_20261202/n3m05_native_3c1d7039"
LIVE = f"{B}/eval_r1dev_20261202/live_logs/n3m05_native_3c1d7039"
BUNDLE = f"{B}/diag_dir_medium_20261203/merge_n3/n3m05/consolidated_bundle"
CODE = f"{B}/v12b_native_20261202/code/spatial_v2_code_s3_v11_r1dev_f5layout.tar.zst"
CODE_SHA = "5333ddb64e4799e3d08c2ba82364fc7cda89abf955f8cdf431b605df8ff1c9fa"
SLOT_SHA = "05b3cfd1fd970cc900d6ef64fc34d7a2388e6f839c6c29fd946f0db5c0e24ff8"
LAYOUT = "--bundle-vis-placement user_turn --bundle-vis-markers on --bundle-mrope native"
ms = hashlib.sha256(MF.read_bytes()).hexdigest()

DISCLOSE = (
    "(i) it is the third candidate read on R1-dev, read after two verdicts were known: v12b_native (outcome 3, do not seal, "
    "2026-12-03 01:36 EST) and s3nn_native = N3, one of this checkpoint's two parents (outcome 3, 2026-12-03 15:31 EST); both "
    "failed the direction-medium floor against v1.1 and the matched-control comparison, and n3m05 was conceived after both "
    "verdicts to repair direction medium, the family R1-dev showed failing; treated as three separate valid tests, a "
    "candidate that truly ties the control would show BEATS on at least one with nominal probability at most about 0.075, a "
    "bound that does not apply to a candidate designed after seeing which family failed on the holdout; (ii) it is a merged recipe: half of its "
    "language model is the matched control's own weights, so a comparison against that control is a comparison with one of its "
    "own two parents, not between independent models, and part of any closeness to the control is built in; (iii) it was "
    "selected on development data: strength 0.5 was named in N3M05_DEV_RULING before any merge existed and was kept after the "
    "dose points 0.25 (n3m025 f8abf0e9) and 0.75 (n3m075 b7c31daa) were read on the same development data (DOSE in "
    "logs/n3m05_read/status.txt; DOSE_RULE and DOSE_SUMMARY in logs/merge_dose/status.txt); (iv) the development rule fixed "
    "beforehand (N3M05_DEV_RULING) came out INCONCLUSIVE (N3M05_RULE): every clause passed except the R0-dev counting band for "
    "answers of 1, 15.32% against a ceiling of 15.00%, a band the matched control itself fails at 15.58% (CONTEXT_HABITS in "
    "logs/merge_dose/status.txt)")

BINDING = (
    "N3M05_NATIVE_BINDING_RULING (distill_orch, after the user's decision USER_THIRD_LOOK_RULING of @@USER_LINE_TIME@@ (user "
    "decision line sha256 @@USER_LINE_SHA256@@), before any n3m05_native reading on R1-dev and before its geometry and slot "
    "attempts are reserved; the third candidate read on R1-dev) The gate candidate n3m05_native is the merged checkpoint n3m05, "
    f"weights sha256 {SHA} (bundle {BUNDLE}; language model = 0.5 x Spatial-V2 N3 {N3} + 0.5 x the matched control B1' LR 2e-6 "
    f"export {B1P}; every other tensor, the header and model_config.json byte-identical to N3's; merge job 180128, merge tool "
    f"sha256 {TOOL}, MERGE_CHECK OK 2026-12-03 17:26:49 EST in logs/n3m05/status.txt; built and read on development data under "
    "N3M05_DEV_RULING) read with one fixed inference configuration, N3's: evaluator build "
    f"{CODE} (sha256 {CODE_SHA}, the declared R1-dev code plus the f5 switch files; this build does not read the bundle's "
    f"declared vis_layout, so the switches carry the layout and must equal the declaration) with {LAYOUT}, the reader "
    "configuration that produced N3M05_R0DEV on R0-dev (logs/n3m05_read/status.txt 2026-12-03 19:38:37 EST, CHECK_OK "
    f"switches=native; R0-dev build {SLOT_SHA[:8]}, the same switch hunks); its R1-dev result and live-log prefixes are {PRE} "
    f"and {LIVE} (a V5.2 rule 2 re-run uses the same names with the suffix _r2); it is read on R1-dev once, in one of two pinned "
    "forms (stage/n3m05_gate/r1dev/: 4 shards on 4 GPUs on advanced, or 1 shard on 1 GPU on general), only after the "
    "orchestrator appends '<YYYY-MM-DD HH:MM:SS> EST CANDIDATE_CONFIRMED n3m05_native' to logs/n3m05_gate/status.txt after this "
    "ruling and before the registration. (1) V5.2 rule 6 stands unchanged (this sha is no reference arm); the derived tool "
    "reads only this label with this sha. (2) Its T4(iv) attempts come only from "
    "logs/n3m05_gate/reservations_native/sha_3c1d7039b7b02621__slot (at most two, each reserved after this ruling; the first "
    f"PASS or FAIL counts), each a run of gate_job_body_v2_1.sh changed only to the R0-dev switch build {SLOT_SHA} and the same "
    "three switches (stage/v12b_native/gate_job_body_v2_1_native.sh unchanged), counted only if its slot summary is the one its "
    "reserved job printed and that job's own log names the label, the build, the switches and this sha; the development slot "
    "check of this sha (N3M05_SLOT, job 180154, drop +2.28 pp) is not an attempt, and under SLOT_REUSE_RULING the verdict report "
    "states beside the slot result that the development rule used the gate's slot subset as a pass filter. (3) Its T4(iii) is "
    "read as GATE_V3.md V3.4 says: the first PASS or FAIL v2.1 geometry attempt bound to this sha in "
    "logs/gate_v2/reservations_v2_1/sha_3c1d7039b7b02621__geom, run by stage/gate_v2/run_gate_jobs_v2_1.sh unchanged (label "
    "n3m05_3c1d7039, a second attempt if A3.2 allows one n3m05_3c1d7039_a2, each ATTEMPT record naming that label and this sha; sealed code tar, no layout switch; the geometry job runs no language-model layer and every tensor it reads "
    "is byte-identical to N3's, so its values are expected to equal those of N3's attempt, job 180078, PASS), counted only if "
    "it was reserved after this ruling (the time in its ledger ATTEMPT file is later than this line) and its summary's label, "
    "body and job are the one geometry job that launcher recorded for that ledger label in logs/gate_v2/watch_jobs_v2_1.txt; "
    "N3's geometry attempt is not this candidate's. (4) A report is a gate verdict only if "
    "the candidate's reading is positively bound: every shard receipt records builder_kwargs exactly {num_views 16, "
    "vis_placement user_turn, vis_markers on, mrope_mode native}, the number of shard receipts equals the count the counted "
    "attempt's registration note records as '<n> shard(s)', the job log that carries the DONE line is the job whose anchored "
    "'CANDIDATE_SUBMITTED n3m05_native <id> HELD' line in logs/n3m05_gate/status.txt names that registered result prefix, that "
    "job's own log logged the code tar pinned and verified at its sha256 with no overlay, the build's sidecar still names that "
    "sha256, and the frozen read-out accepts the reading; any other report is not a gate verdict. (5) Every threshold, "
    "statistic, reference reading, band, margin, B1' selection and other rule of GATE_V3.md applies unchanged; this ruling "
    "predates the registration of every R1-dev attempt of the candidate; every registered attempt's prefixes are the ruled "
    "ones; the registration note records 1 or 4 shard(s); exactly one N3M05_NATIVE_CLAIM_RULING line predates the registration; "
    "exactly one USER_THIRD_LOOK_RULING line mentions this sha, and it ends 'authorises one third R1-dev reading, of n3m05 weights sha256 "
    f"{SHA}, under GATE_V3.md unchanged', predates this ruling, the confirmation and the registration, and this ruling names its "
    "sha256; CANDIDATE_CONFIRMED "
    "n3m05_native (logs/n3m05_gate/status.txt) is written after this ruling and before the registration; the attestation given "
    "to the verdict is the registered one (the same sha256; stage/n3m05_gate/attestation_n3m05_native.json) and names both "
    "parents' sha256 values, the merge tool's sha256 and the merge job; otherwise the report is not a gate verdict. Disclosures: every verdict report and every sentence citing "
    f"this candidate's verdict states, in plain words, {DISCLOSE}; and beside the comparison, the two readers (bundle reader with "
    "the native-layout switches; the control's native HF reader; residual +0.19 [-0.17, +0.57] macro on R0-dev for identical "
    "weights) and the slot-subset reuse. The verdict of record is logs/n3m05_gate/verdict_v3t_n3m05_native/<UTC>/verdict.md, "
    f"printed by bash stage/n3m05_gate/gate_v3t/gate_verdict_v3t.sh n3m05_native {SHA} <the counted attempt's registered result "
    "prefix> stage/n3m05_gate/attestation_n3m05_native.json, whose files are the second candidate's ruled gate_v3s files with "
    "this candidate's label, sha, prefixes, slot ledger, ruling tags, confirmation file and verdict and lock directory, the "
    "merged-candidate attestation check and MERGE_CLAIM_RULING wording of gate_v3m, the USER_THIRD_LOOK_RULING checks of item "
    f"(5) and the four disclosures (no geometry sentence printed by the tool), at manifest sha256 {ms}; the frozen "
    "gate_verdict_v3.sh is not the verdict of record for this candidate.")

CTAIL = ("; it was the third checkpoint read on R1-dev, read after two verdicts were known; half of its language model is the "
         "matched control's own weights, so this is a comparison with one of its own two parents, not between independent "
         "models; strength 0.5 was kept among three read on development data; the development rule fixed beforehand was "
         "INCONCLUSIVE (R0-dev counting answers of 1, 15.32% against a ceiling of 15.00%; the control reads 15.58%)")
SUBJ = ("one Spatial-V2 checkpoint, whose language model averages the Spatial-V2 and the matched-control weights (0.5 x N3 "
        f"{N3[:16]}... + 0.5 x the matched control B1' LR 2e-6 {B1P[:16]}...; every other tensor N3's), read with the "
        "backbone's native input layout,")
CLAIM = (
    "N3M05_NATIVE_CLAIM_RULING (distill_orch, after the user's decision USER_THIRD_LOOK_RULING and before any n3m05_native "
    f"reading on R1-dev) Claim wording for the merged candidate n3m05_native (weights {SHA}), whatever its outcome, under "
    "MERGE_CLAIM_RULING: every outcome is attributed to the merged recipe, never to the geometry stages. A BEATS outcome (1S) "
    f"supports only '{SUBJ} is above the matched control on R1-dev by D macro points (room-level 95% interval [L, U]), with "
    f"and without room size{CTAIL}'. A MATCHES outcome (1W) supports only '{SUBJ} is no more than N points below the matched control "
    f"on R1-dev (one-sided 97.5% room-level bound, the less favourable of with and without room size){CTAIL}', N being 1 or "
    "2 as the verdict prints; never 'matches', 'ties' or 'no cost' without that bound. No outcome supports a sentence that the geometry "
    "stages, as trained, improve question answering, that the answers use the geometry pathway, or that an unmerged Spatial-V2 "
    "checkpoint reaches the control; no slot or wrong-scene diagnostic changes this. No sentence drops any of the four "
    "disclosures quoted above. Outcome 2 (geometry or slot) and "
    "outcome 3 (habit, score or matched control) support no question-answering claim for this checkpoint and end the merge "
    "line: no other interpolation strength or other merge of these parents is read on R1-dev, and v1.1 stays the checkpoint "
    "downstream starts from unless the orchestrator rules otherwise; a TRAILS labelled 'not shown to be no more than 2 points "
    "below' is a lack of resolution, not a demonstrated deficit. A seal (1S or 1W) makes n3m05 the checkpoint the manipulation "
    "and navigation fine-tunes start from, with the claim above and nothing more.")

USER_T = ("<YYYY-MM-DD HH:MM:SS> EST USER_THIRD_LOOK_RULING (the user's decision, relayed verbatim by distill_orch; received "
          "<YYYY-MM-DD HH:MM> EST) \"<the user's exact words>\" authorises one third R1-dev reading, of n3m05 weights sha256 "
          f"{SHA}, under GATE_V3.md unchanged")

for t in (BINDING, CLAIM, USER_T):
    assert "\n" not in t
assert BINDING.count("manifest sha256 ") == 1 and f" {SHA} " in BINDING and f" {PRE} " in BINDING and f" {LIVE} " in BINDING
(D / "PROPOSED_RULINGS_N3M05.txt").write_text(BINDING + "\n" + CLAIM + "\n")
(D / "USER_THIRD_LOOK_RULING.template.txt").write_text(USER_T + "\n")
print(f"PROPOSED_RULINGS_N3M05.txt sha256 {hashlib.sha256((BINDING + chr(10) + CLAIM + chr(10)).encode()).hexdigest()} "
      f"(names manifest {ms}); binding {len(BINDING)} chars, claim {len(CLAIM)} chars")
