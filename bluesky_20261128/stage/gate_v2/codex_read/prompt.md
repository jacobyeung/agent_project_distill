You are an independent, hostile reviewer of a small set of gate scripts. Read-only: do not modify, create or delete any file, and do not run anything that writes outside /tmp. Do not run any GPU job or any `ssh`/`sbatch`/`gcloud` command.

Context. A model checkpoint (v1.2) may be sealed only if it passes a gate fixed in advance in
`/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/design_s3_redo_v2.md`. Its specification is section 4 (lines 228-272), 5.4 "T3" (lines 323-359) and 5.5 "T4" (lines 361-410). The scripts under review implement it:

Files (all in /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/gate_v2/):
- gate_readout_v2.py: T3 and the R0-dev parts of T4 from stored predictions, and the outcome -> action mapping (design lines 403-410). Its docstring lists the readings R1-R6 it applies where the design text is open.
- geom_compare.py: T4(iii), applying the tolerances of `eval_g3_gate.py` (../r0dev_eval/code/spatial_v2/eval_g3_gate.py lines 48-57 and 284-297).
- slot_compare.py: T4(iv) rule.
- make_slot_subset.py + inputs/: the fixed 1,000-item subset (design line 395).
- gate_job_body.sh, submit_gate.sh, dryrun_check.sh, run_gate_jobs.sh, watchdog_v2.sh, gate_verdict.sh: Orchard job wrappers and procedure.
Reference code: ../r0dev_eval/code/spatial_v2/{eval_g3_gate.py, fast_eval.py, eval_7bench_qa.py}. The R0-dev manifest is ../r0dev_eval/out/r0_dev.jsonl.
Test outputs: /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/readout_v11_self.md and logs/gate_v2/verdict_v11_9d0dbf45/verdict_*.md (v1.1 read against itself), logs/gate_v2/refs/*/ (reference job outputs), logs/gate_v2/jobscripts/ (the exact job scripts submitted).

Questions, each answered with file:line evidence:
1. Does gate_readout_v2.py implement every T3 and T4(i)/(ii)/flag condition exactly as the design states, with the design's numbers? List any threshold, band edge, denominator, inequality direction (strict vs inclusive) or formula that differs from the design text, and any check it adds that the design does not contain.
2. Are readings R1-R6 in its docstring the only places where it resolves open design text? Name any other silent resolution.
3. Out-of-range letters: the scorer's parse_mcq_letter returns None for a letter the item does not offer. Is the widened parse (num_options=26) correct and does it agree with the scorer on every in-range answer? Could it misread prose ("A chair ...") or multi-letter answers?
4. Outcome mapping: does the code map each combination of T3/T4 results to the design's rows correctly (precedence, the parent-same-direction criterion)? Give a concrete input that the code maps differently from a reasonable reading of lines 403-410.
5. geom_compare.py and slot_compare.py: do they apply eval_g3_gate.py's rule and the design's (iv) rule exactly? Any key, sign or tolerance error?
6. gate_job_body.sh: does KIND=geom call fast_eval the way eval_g3_gate.gate_geometry does (same modes, same path flags, cold-loaded bundle)? Does KIND=slot run eval_g3_gate with arguments that make its slot_shuffle_drop the design's T4(iv) measurement on the 1,000-item subset? Any way the empty dev_twins file changes the slot result? Any deletion, cleanup line or write outside /tmp and GCS?
7. make_slot_subset.py: is the subset a fixed rule over item ids only (never answers), and reproducible?
8. Anything that would make a reading wrong without failing loudly.

End with a line `VERDICT: OK` or `VERDICT: ISSUES` followed by a numbered list of concrete defects (most severe first), each with file:line and a proposed fix.
