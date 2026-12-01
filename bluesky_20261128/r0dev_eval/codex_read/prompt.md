You are an independent, skeptical reviewer. Review a small change that registers a held-out development set `r0_dev` with an evaluation package, and the asset build around it. All files are in the current directory (/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r0dev_eval). Read them; you may run read-only commands (diff, python3 -c to parse files, tar -t). Do not print or summarize any question text or answer values from the manifests.

Files:
- sealed/x/spatial_v2/  : the sealed evaluation code (reference, sha 159e269e of its tar).
- code/spatial_v2/      : the staged modified copy.
- r0dev_vs_159e269e.diff : the unified diff between them.
- out/tar_compare.json  : member-by-member comparison of the sealed tar and the new tar out/spatial_v2_code_s3_v11_r0dev.tar.
- convert_r0dev.py      : converts the source question file into the normalized manifest out/r0_dev.jsonl.
- check_manifest.py and out/check_manifest.out : load check with the staged code + gold-leak checks + media coverage.
- setup_check_job.sh, setup_check_job2.sh, out/job_178372.log : a CPU-only Orchard job that fetched the new code tar, ran the launcher's own staging lines, media preflight and input building.
- build_code_tar.py, compare_tars.py.

Questions to answer, each with file:line evidence:
1. Does the diff change anything beyond: the `r0_dev` registry entry in eval_7bench_qa.py, the launcher's benchmark allow-list, and the launcher's staging of the r0_dev manifest and media tar? Could any edited line change behavior for the six existing benchmarks (vsi5130, revsi999, vsti450, dsi, egoexo4d_2ab, dev_twins) in any env configuration?
2. Is the launcher change correct under `set -euo pipefail` (check the script header), for BENCHMARKS=r0_dev alone and mixed with other benchmarks? Is the sha256 sidecar format compatible with `stage_verified` (sha256sum -c) and the submit helper's `fetch_extract`?
3. Manifest: can the gold answer reach model input? Trace load_items -> model_input -> select_zero_tool_eval_views / HFBaselineAdapter.build_inputs / build_zero_tool_eval_inputs. Is the answer_type/gold format scorable by score_prediction for both mcq and numeric rows? Are the per-anchor timestamps and frame paths consumed as intended (resolve_eval_media explicit frame_paths branch)? Two source qids are duplicated and were suffixed `.1`/`.2`: any problem?
4. Is the tar rebuild faithful (format, member order, metadata) and does the comparison prove only those lines differ?
5. Anything in the setup job that makes its R0DEV_SETUP_OK line weaker than claimed?
End with a verdict line: `VERDICT: OK` or `VERDICT: BLOCKER: <reason>`.
