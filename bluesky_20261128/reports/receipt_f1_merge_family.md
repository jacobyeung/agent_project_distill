# Receipt: the F1 merge family, its selection rule, and B1′'s phase-1 reading (lane `spatial_v2_v11/f1_merge_family`, 2026-12-02, trinity-2-18)

Status file: `logs/f1_family/status.txt` (one line per event, ET). Readings still running at hand-back are finished by two detached processes (§7); their result lines (`FAMILY_RESULT`, `FAMILY_CHOICE`, `B1P_PHASE1_RESULT`, `R1DEV_BUILT`) land in the status file and, at the end, in `reports/receipt_f1_merge_family_results.md` (§10).

## 1. Design and rule (fixed before any new member was read)
- `stage/f1_family/DESIGN.md`. Version 1 at 07:04 EST (`8fc9ffd5…`; `v1b` with the header time corrected). Version 2 at 07:20 EST after the cross-check: **`DESIGN b33be43e2b95b33f9866c2a0a4894f0196ca4d48338f0bc7db5080556585facb v2`**, with the rule as code `stage/f1_family/select_member.py` `e8e3544e…` (22 tests, `SELECT_TESTS PASS`). Frozen copies `DESIGN_v1_*.md`, `DESIGN_v1b_*.md`, `DESIGN_v2_*.md`, `select_member_v2_*.py`. The first member reading was submitted at 07:25, after the v2 line.
- **Family** (θ = θv + a_c(θc − θv) + a_0(θ0 − θv) per LM tensor; geo = embeddings + stored layers 0-23, top = stored layers 24-31 + final norm + `lm_head`):

| member | spec | what it tests | eligible |
|---|---|---|---|
| E0 `interp05` (`037070de…`) | `interp:0.5` | the reference | yes |
| M1 `interp10` | `interp:1.0` | full transplant endpoint (the earlier F1 review required it) | no: its LM is the control's |
| M2 `interp07` | `interp:0.7` | dose toward B1′; does slot use survive | yes |
| M3 `top10` | `lw:0:1` | B1′ only above every geometry read (2.75 B of 8.95 B LM parameters) | yes |
| M4 `geo05top10` | `lw:0.5:1` | E0 plus all of B1′ above the geometry reads | yes |
| M5 `ta065` | `ta:0.65` | task arithmetic θ0 + 0.65(D_v + D_c); 0.65 = the norm-matched scaling from the delta report (0.646) | yes |
| M6 `wise05` | `wise:0.5` | WiSE-FT toward B0, no B1′ weight: is the control needed at all | yes |

- **Rule** (§6 of the design): eligible = valid R0-dev reading + geometry PASS + slot PASS under the gate's tolerances; N1 (none eligible) first; challengers must beat E0's macro by more than 0.50; within 0.30 of the best challenger, fewest moved parameters, then smallest L2 from v1.2b, then table order; vetoes without reselection: N2 the paired macro CI against v1.2b has lower bound ≤ 0, N3 slot drop ≤ 0.00 pp, N4 macro < 51.60. R0-dev chooses; the choice is read once on R1-dev under gate v3; no runner-up is read there.
- `interp:0.3` was version 1's M1 and was replaced by `interp:1.0` after the cross-check; its bundle was already being built by job 179169 (`gs://…/spatial_v2/f1_family/interp03/`) and is never read.

## 2. What the code says about geometry (and the orchestrator's 07:20 ruling)
- The decoder loop runs stored layer i, then sets `lid = i + 1` (`stage2_model.py` 3073-3201). The L8 grounder reads the states after stored layers 0-7 and the embedding output; slot cross-attention injects after stored layers 15 and 23; taps 16/24 capture post-injection states. Stored layers 24-31, the final norm and `lm_head` feed no geometry module. The delta report's band rows are one layer off; its per-layer rows are right.
- The gate's geometry check T4(iii) executes only `frontend.trunk`, `depth_head` and `pose_head` (`fast_eval.py` 341-464, 506-519), so no LM merge can change it; E0's diagnostic 179150 matched v1.2b's values to five decimals. Per the orchestrator's 07:20 note, **no geometry job is run for the family: geom = PASS (by construction)** for every member whose receipt proves every non-LM byte equal to v1.2b's (the merge tool compares the whole file outside the rewritten LM ranges).
- The slot check T4(iv) is the only check that runs the merged LM, and its bar (drop ≥ 1.72 − 2.0 = −0.28 pp) passes a checkpoint that ignores its slots. Each member's slot drop is reported beside v1.2b's 1.78.

## 3. Cross-check
- Codex CLI (`gpt-6.2-astra`) refused at 07:05: usage limit, "try again at 11:16 AM". The same model at high effort read design v1b read-only through the NV gateway (`nv_agent.sh --model astra-6.2 --effort high --read-only`, wrapped in `lanemsg run spatial_v2_v11/f1_family_codex`): `stage/f1_family/codex_read/nv_astra_v1/result.md`, **ISSUES (7 blocking, 3 minor)**.
- **Main objection:** a two-parent merge can earn gate v3's causal BEATS sentence ("the geometry stages, as trained, improve QA") without isolating geometry, and both gate checks pass a dead geometry pathway. **Answer:** any verdict on a merged candidate is attributed to the merged recipe, never to geometry; the R1-dev scripts carry that ruling as a submission condition (§8), and only a slot drop ≥ 1.0 pp with an interval excluding 0 plus a wrong-scene intervention (not built) could support "the answers use geometry".
- The other answers, all in design §9: the `interp:1.0` endpoint added (B1); the rule turned into tested code with fixed 2-decimal inputs and a total tie order (B2); every artifact bound to the member's full sha and label, V3.5's slot-summary consistency check, and a defined retry ladder (B3); the slot PASS filter kept as the brief's own and labelled non-independent, N3 kept as a veto only (B4, ruling requested); merge-specific claim ruling required before R1-dev (B5); a three-parent acceptance record (B6); a gate v3 launch contract (B7); optimism wording, geometry wording and M6 wording fixed (minors). The cross-check confirmed the layer split, every coefficient, the 0.65 derivation and the parameter counts.

## 4. Merges
- Tool `stage/f1_family/merge_lm_fam.py` (`18815588…`), a copy of the diagnosis lane's `merge_lm.py` with the `lw`, `ta` and `wise` specs, a fail-closed group map, L2 distances, B0 shard hashes and a whole-file byte comparison outside the LM ranges. Synthetic self-test `stage/f1_family/selftest_merge_fam_1.out`: `MERGE_FAM_SELFTEST PASS`, including byte identity with the original tool on `interp:0.5` and `add:0.5`.
- **Reproduction on the real weights:** each job re-ran `interp:0.5` first and must reproduce `037070de…`. `F1FAM_REPRO_OK` in 179169 (07:19) and 179171 (07:22); the reproduction receipts give E0's L2 from v1.2b as 2.8346 (geo 2.5324, top 1.2737) and its untouched bytes digest `44e369ee…`.
- Jobs (CPU, `preempt`, 16 CPUs, 128G, `--no-requeue`): 179168 (geo05top10, interp07, top10) **failed at `ctl_extract`**: the GCS stream of the control tar broke mid-read (`gcloud storage cat … Connection broken: IncompleteRead(15450118003 bytes read, 3369691277 more expected)`, then tar EOF). A network fault, not the export format or a path: 179169 extracted the same tar on the same node, and 179168 wrote nothing. Plain rerun **179185** (07:23). 179169 (ta065, interp03, wise05) and 179171 (interp10).
- All six members built by 07:45 at `gs://cmu-gpucloud-jjyeung/spatial_v2/f1_family/<member>/consolidated_bundle`; each passed `bundle_check.py` and the receipt check before any reading, and the acceptance record (§8) on every one checked so far (`ACCEPT … PASS` in `logs/f1_family/finisher_status.txt`). `F1FAM_REPRO_OK` in all three successful jobs (179169, 179171, 179185).

| member | job | weights sha256 |
|---|---|---|
| interp10 | 179171 | `9eec74eb78f3e2398ee0853157a9f10bfaf29db50b47417212a026a5f6fc9422` |
| interp07 | 179185 | `5e476f3cbe958414291f09869bc4f2c0a435b0cd5448e5ca9df3c0b2ee8d4226` |
| top10 | 179185 | `4cc7750b67e13334bfdbbfb1e8b3e05548f5f5e60c5a345068e12b4ea9e54f2f` |
| geo05top10 | 179185 | `002319112e626c4287f330d25bf9f6ebfc9d226a0bfec95985a29a1553882f69` |
| ta065 | 179169 | `2ea8bef036f8094f5079f4a2982b758e6aa588614bde9615e1d2095e8fb74414` |
| wise05 | 179169 | `46e0b418930ecffd1736d3e0e2ce7d2d0ae1a90155a0984e466b3b4ee6b10fc5` |
| (interp03, not read) | 179169 | `7fe8fea2cb4986e9b458c225d2b99909fb2e655eca60d050c9e792f909b8cd16` |

## 5. Readings
- One detached submitter (`stage/f1_family/submitter.sh`): one Orchard poll a minute; at most 4 of this lane's jobs running or pending-unheld; submits only while `squeue -u jjyeung -h -p advanced | wc -l` ≤ 10 (count taken in the same ssh session as `sbatch`); a self-checking dry run before every submission; member readings only after `stage/f1_family/CROSSCHECK_ANSWERED`.
- Per member: R0-dev (scripts by `stage/f1_family/make_member_r0dev.sh`, v1.1's reference with make_adv.sh's rules, not held) and the slot check (`stage/f1_family/submit_gate_fam.sh`, the gate body pinned `99c67a7a…`, outputs `gs://…/spatial_v2/f1_family_gate_diag/<label>/slot/`). Order: phase-1 reading, then R0-dev (M4, M2, M3, M5, M6, M1), then slot (same order), as bundles land.
- Submitted: `b1p_phase1` 179174 (07:17), `r0dev_ta065` 179187, `r0dev_interp10` 179190, `slot_ta065` 179192, all PENDING `QOSMaxNodePerUserLimit` (our `advanced` jobs share one node, then full). The rest are tickets in `logs/f1_family/sub/tickets/`.
- **Orchestrator action at 07:31:** it HELD all four, to release them after the 4-GPU navigation job 179078 starts (about 07:55) so that our 1-GPU stream inherits its four GPUs together. What this broke and what changed: the submitter had counted only unheld jobs as this lane's active jobs, so the hold would have let it add up to four more unheld jobs, which would have grabbed the GPU freed at 07:55 and pinned us two-wide again. At 07:32 it was restarted to count every job of this lane present in `squeue`, held ones included, and to submit nothing until an anchored `JOB_RUNNING x6` line is in `logs/nav_x6/status.txt`; after that it keeps four of our 1-GPU jobs queued or running while tickets remain. The finisher acts only on terminal `sacct` states, so a held job is pending to it; nothing of ours was released or resubmitted by this lane.
- E0 is not re-read: R0-dev from `logs/qa_eval_pack/status.txt` (51.76 / 51.68, +2.14 [+0.56, +3.74] vs v1.2b), geometry PASS from 179150, slot from 179152 (pending at hand-back; if it ends without a result this lane re-runs it once as `interp05_r2`).

## 6. Where does the control gain its points? (brief item 4)
- Conversion job **179163** (`preempt`, CPU; built and submitted by a worker of this lane): `phase1/model_fp32.safetensors` (`2216b02a…`) → `gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/full_lr2e-6_phase1_export/b1prime_hf.tar`, tar sha256 **`efd62f6af6928e15189e8ecb0661158f0530bf32fd6966386d4a4477c44371e0`**, reload identity `2ecaebab…` (the same as B1′'s final export: the identity hashes names and sizes only, so the tar pin proves the checkpoint), max diff 0.0, 760 tensors. It calls B1′'s own `export_hf`, tar format and `reload_and_answer` unchanged; it skips the non-criterion training-row answers and reloads in float32 as B1′'s `main()` does on CPU. Scripts and self-test in `stage/f1_family/b1p_phase1/` (`handoff.json`).
- Evaluation **179174**: B1′'s primary protocol from `scripts_v3` with new prefixes (`gs://…/b1prime_v1/eval/r0dev_lr2e-6p1_primary_adv`), 1 GPU on `advanced`, not held. Read-out `stage/f1_family/b1p_phase1/readout_phase1.sh <jobid>` (tested on B1′ primary's own job: 52.83 / 52.60).
- **Reading rule, fixed now, before the reading:** the like-with-like comparison is each run against its own path. Spatial-V2's Stage 3 added +0.30 [−1.44, +2.04] macro (v1.2b − its Stage-2 parent). B1′'s phase 2 adds `52.60 − p1`, read from the paired `vs-B1p-primary` interval of `B1P_PHASE1_RESULT`. If that interval's upper bound is below 0 (B1′ gained significantly in phase 2), Stage 3 is where Spatial-V2 fails to learn and the held Stage-3 run is worth its slot. If the interval includes 0 and its point is within 1.0 of 0, B1′ was already ahead after phase 1: Stage 2 is where Spatial-V2 loses, and a Stage-3-only retraining is pointless. In between, the split is reported as measured. `vs-s2parent` crosses paths (B1′'s native path against the bundle path, which F0 says costs about 2 points for weights not trained on it) and is reported, not used for the rule.

## 7. Detached processes (all `setsid nohup`, trinity-2-18)
| pid | process | writes | ends |
|---|---|---|---|
| `logs/f1_family/sub/submitter.pid` | `stage/f1_family/submitter.sh` | `READING_SUBMITTED`, `MERGE_DONE`, `MERGE_FAILED`, `BLOCKED` in the status file; `logs/f1_family/sub/{poll_latest.txt,registry.txt,submitter_status.txt}` | `logs/f1_family/FINISHER_DONE`, or 36 h |
| `logs/f1_family/finisher.pid` | `stage/f1_family/finisher.py` | `FAMILY_RESULT`, `FAMILY_CHOICE`, `B1P_PHASE1_RESULT`, `READING_RERUN`, `R1DEV_BUILT`; `logs/f1_family/{results.json,finisher_status.txt}`; acceptance records | choice + phase-1 reading written, or 36 h |
| `logs/f1_family/report_appender.pid` | `stage/f1_family/report_appender.sh` | `reports/receipt_f1_merge_family_results.md`, its `/data2` copy and one INDEX line | `FINISHER_DONE`, or 40 h |

Only the submitter polls Orchard (one session a minute); the finisher reads its poll file. Event lines are matched anchored after the time stamp.

## 8. Built ahead for the chosen member (nothing submitted)
- **Acceptance check** `stage/f1_family/accept_merged_bundle.py <member>`: bundle check; receipt kind, spec, coefficients, group counts, moved parameters, 427 LM tensors, whole-file byte identity outside the LM ranges, tool sha; parents v1.2b `c0cb4050…` and B1′ `1aaaf5c3…` (verified in the job) and B0's four shard sha256 values against the Hugging Face cache's content addresses; `model_config.json` and every tokenizer file equal to v1.2b's. On E0: **`ACCEPT interp05 PASS`** (all four B0 shards match; two reproduction receipts bound). The finisher runs it on every new member.
- **R1-dev reading** `stage/f1_family/make_r1dev_choice.sh <member>` (from v1.2b's pinned R1-dev scripts, held, `-p advanced`, 1 GPU, 3 h; tested into `stage/f1_family/tests/`). Line 1 carries the condition: not submitted before `GATE_FIXED` is in `logs/gate_v3/status.txt` and the orchestrator says so, the merge claim ruling and the slot-subset reuse ruling are in `logs/gate_v3/rulings.txt`, and the V2.0 attestation is written and the attempt registered in `logs/gate_v3/r1dev_attempts.tsv`. The finisher builds and dry-runs it for the choice (`R1DEV_BUILT`). If E0 is chosen, the F1 lane's held `stage/f1_merge/r1dev_merge_interp05_f1_adv_{dry,submit}.sh` is the one script (one sha, one arm), under the same conditions.
- Sealing also needs official geometry and slot attempts for the chosen sha from `stage/gate_v2/run_gate_jobs_v2_1.sh` and its ledger (gate v3 V3.4/V3.5); this lane's slot readings are diagnostics.

## 9. What remains by hand (orchestrator)
1. Rulings before any R1-dev read of the choice: (a) a merged candidate's verdict is attributed to the merged recipe, never to geometry alone; (b) the family used the slot subset as a PASS filter (the brief's rule; not independent of the gate's slot attempt).
2. After `FAMILY_CHOICE`: the attestation (weights sha = the choice; rows: both parents trained on B1′'s rows `42678fed…` in the two-stage exposure; design file `stage/f1_family/DESIGN.md` `b33be43e…`; "training finished" = the merge's completion), its registration in `logs/gate_v3/r1dev_attempts.tsv`, the official geometry/slot attempts, then the release of the held R1-dev job.
3. If `FAMILY_CHOICE NONE`: the merge route stops; the reason line names the condition.
4. The held Stage-3 run: decide from `B1P_PHASE1_RESULT` by the rule in §6.

## 10. Limits kept
No Git; no deletions; no edits to existing workspace files (new files only under `stage/f1_family/`, `logs/f1_family/`, `reports/`); no training, no 4-GPU job, nothing on `general`; CPU jobs on `preempt` (179163, 179168, 179169, 179171, 179185) and 1-GPU readings on `advanced` through the one submitter; no job of another lane touched; GCS through `gcloud_orchard.sh`, new prefixes only, no weights on Trinity; no R1-dev output or benchmark data read. Copied to `/data2/jjyeung/agent_project_data/distill_design/F1_MERGE_FAMILY_20261202.md` with one `INDEX.md` line.
