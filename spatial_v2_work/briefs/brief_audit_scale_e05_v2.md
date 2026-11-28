# Brief: Audit Complete `E05 v2` Shard-1 (`500` Traces / `440` Boxes) & Launch `v2_s2` (`2,500`-Row Scale Shard)

## Context
`E05 v2` Shard-1 (`/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/v2_s1/`) just completed cleanly: **`500 / 500` verified traces (`v2_s1_traces.jsonl`) + `440` high-IoU boxes (`v2_s1_boxes.jsonl`)**, `status: PASS`, `9.73 rows/min`.

## Exact Steps
1. **Launch `E05 v2` Shard-2 (`2,500` rows, detached via `setsid`) IMMEDIATELY FIRST** (launch while auditing `v2_s1`! Uses a disjoint seed `2026112803` and writes to `/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/v2_s2/`, `0` `/data2` NFS writes, `0` File API bytes):
   - First check that `pilot0_runner.py` with `--target-rows 2500 --seed 2026112803` mines `>=3,500` clean candidates cleanly (dry-check candidate count in 5s!). If `mine_candidate_specs` yields `<3,500` candidates, pass `--target-rows 2000` (or whatever exact clean yield exists without duplicating `v2_s1` prompts!) so it finishes cleanly at `status: PASS`.
   - Launch detached with `setsid` (`--workers 28 --argon-level MEDIUM --timeout 120 --author-models gemini-4-neon,gemini-4-carbon`), save PID to `v2_s2/pid.txt`, and confirm the first `10+` rows stream cleanly with `<10%` timeout rate and `0` HTTP `429`!
2. **Run Full Independent Verification + `Astra 6.2`'s 200-Row Stratified Audit on `v2_s1` (`500` traces / `440` boxes):**
   - Run `/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/v2_s1/verify_v2.py` across ALL `500` traces and `440` boxes (`0/500` & `0/440` exclusion hits, `11/11` canaries, `100%` math + `wire_xml` parity, `0` GT/RGB/UNSEEN/parallax/boilerplate violations).
   - Perform an **independent stratified audit of `200` rows** across all datasets (`arkitscenes`/`scannet`/`scannetpp`), task families, and epistemic modes:
     - Verify `>=97%` correct referent/answer & zero privileged `<tool_obs>` fields or split hits.
     - Report **all-candidate recall & box IoU vs independent GT** broken down by object area (`<1%` micro-objects vs `1–5%` vs `>=5%`) and domain (`arkitscenes`/`scannet`/`scannetpp`), including `p10` IoU on micro-positives (`>=0.70` bar), disagreement rate, and rejection breakdown (exactly per `Astra 6.2`'s audit contract!).
3. Write concise verified report to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit_e05_v2_s1_and_scale.md`.
   - Zero deletions, zero `git`, zero `/data2` NFS writes.
