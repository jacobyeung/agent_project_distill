#!/usr/bin/env python3
"""Assemble e05_v3n_all_verified.jsonl: kept E05 v2 rows (verbatim lines) + selected E05 v3n rows.

Selection per new family: walk candidates in sha256(row_id) order; every candidate up to the 464th pass must
be decided; take the passes. Lettered rows get their correct letter by position in that hash order
(i-th selected row -> "ABCD"[i % 4]), so each letter holds exactly 116 rows; distractor order is hash-fixed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from v3n_common import (  # noqa: E402
    KEPT_V2_FAMILIES, LETTERS, MC_FAMILIES, NEW_FAMILIES, TARGET_PER_FAMILY, render_mc_prompt, sha256_hex,
)

E05_V2 = Path("/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/e05_v2_all_verified.jsonl")
E05_V2_SHA = "30e4063147336a18b53e3fa1fff5457f5fb4f06e7dd4d2996c4d5ad1d547ce96"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cands-dir", type=Path, required=True)
    ap.add_argument("--run-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--natural-selection-dir", type=Path, default=None,
                    help="dir with selected_<family>.txt (row ids) for the numeric families; required for them")
    args = ap.parse_args()

    raw = E05_V2.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == E05_V2_SHA, "E05 v2 sha256 mismatch"
    kept_lines, kept_counts, dropped_counts = [], Counter(), Counter()
    for line in raw.decode("utf-8").splitlines():
        if not line.strip():
            continue
        fam = json.loads(line)["task_family"]
        if fam in KEPT_V2_FAMILIES:
            kept_lines.append(line)
            kept_counts[fam] += 1
        else:
            dropped_counts[fam] += 1

    decisions = {}
    for l in (args.run_dir / "decisions.jsonl").read_text().splitlines():
        if l.strip():
            d = json.loads(l)
            decisions[d["row_id"]] = d

    new_rows, sel_report = [], {}
    for fam in NEW_FAMILIES:
        cands = [json.loads(l) for l in (args.cands_dir / f"cands_{fam}.jsonl").read_text().splitlines() if l.strip()]
        cands.sort(key=lambda r: r["row_hash"])
        chosen, n_fail, undecided_before_target = [], 0, 0
        if fam not in MC_FAMILIES:
            if args.natural_selection_dir is None:
                raise SystemExit(f"{fam}: numeric families need --natural-selection-dir (draw rule pending)")
            want = [l.strip() for l in (args.natural_selection_dir / f"selected_{fam}.txt").read_text().splitlines() if l.strip()]
            by_id = {r["row_id"]: r for r in cands}
            for rid in want:
                d = decisions.get(rid)
                if d is None or d["verdict"] != "pass":
                    raise SystemExit(f"{fam}: selected row {rid} is not a verified pass")
                chosen.append((by_id[rid], d))
            sel_report[fam] = {"selected": len(chosen), "pool": len(cands), "rule": "external selection file",
                               "shortfall": max(0, TARGET_PER_FAMILY - len(chosen))}
            cands = []
        for r in cands:
            d = decisions.get(r["row_id"])
            if d is None:
                undecided_before_target += 1
                break
            if d["verdict"] == "pass":
                chosen.append((r, d))
                if len(chosen) >= TARGET_PER_FAMILY:
                    break
            else:
                n_fail += 1
        if undecided_before_target:
            raise SystemExit(f"{fam}: hash-order prefix not fully decided ({len(chosen)} passes so far)")
        if fam in MC_FAMILIES:
          sel_report[fam] = {"selected": len(chosen), "failed_in_prefix": n_fail, "pool": len(cands),
                           "shortfall": max(0, TARGET_PER_FAMILY - len(chosen))}
        for i, (r, d) in enumerate(chosen):
            out = {
                "row_id": r["row_id"],
                "stream": "S7_v3n_lettered" if fam in MC_FAMILIES else "S6_v3n_natural_range",
                "task_family": fam,
                "epistemic_mode": "CLEAN_1PASS",
                "dataset": r["dataset"],
                "canonical_scene": r["canonical_scene"],
                "canonical_room": r["canonical_room"],
                "exclusion_sha256": r["exclusion_sha256"],
                "extent_calibration": r["extent_calibration"],
                "metric_scale_locked": 1,
                "unit": r["unit"],
                "template_idx": r["template_idx"],
                "template_source": r["template_source"],
                "contact_frames_1idx": r["contact_frames_1idx"],
            }
            if fam in MC_FAMILIES:
                letter = LETTERS[i % len(LETTERS)]
                pos = LETTERS.index(letter)
                distract = sorted(r["distractor_options"], key=lambda t: sha256_hex(r["row_id"] + ":opt:" + t))
                options = distract[:pos] + [r["correct_option"]] + distract[pos:]
                assert len(options) == 4 and options[pos] == r["correct_option"]
                out["mc_subtype"] = r["mc_subtype"]
                out["question"] = r["question"]
                out["options"] = options
                out["prompt"] = render_mc_prompt(r["question"], options)
                out["gt_solver"] = {"op": fam, "exact_val": letter, "canonical_answer": letter,
                                    "answer_type": "mc_letter", "correct_option": r["correct_option"]}
            else:
                out["prompt"] = r["prompt"]
                out["gt_solver"] = r["gt_solver"]
            out["gt_detail"] = r["gt_detail"]
            out["audit"] = {
                **d["audit"],
                "verdict_reason": d["reason"],
                "referents": [{"label": x["label"], "instance_id": x["instance_id"], "best_frame": x["best_frame"]}
                              for x in r["referents"]],
                "recompute_math_exact": True,
                "selection": "sha256(row_id) order; first passes of a fully decided prefix",
            }
            new_rows.append(out)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8") as fh:
        for line in kept_lines:
            fh.write(line + "\n")
        for r in new_rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    digest = hashlib.sha256(args.out.read_bytes()).hexdigest()
    Path(str(args.out) + ".sha256").write_text(f"{digest}  {args.out.name}\n")
    rep = {"out": str(args.out), "sha256": digest, "n_rows": len(kept_lines) + len(new_rows),
           "kept_v2_rows": dict(kept_counts), "kept_v2_total": len(kept_lines),
           "dropped_v2_rows": dict(dropped_counts), "new_selection": sel_report, "new_total": len(new_rows)}
    (args.out.parent / "assemble_report.json").write_text(json.dumps(rep, indent=2) + "\n")
    print(json.dumps(rep, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
