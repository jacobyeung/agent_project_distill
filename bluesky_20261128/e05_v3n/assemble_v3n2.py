#!/usr/bin/env python3
"""Assemble e05_v3n_all_verified.jsonl (+ e05_v3n_s2_nodt.jsonl) from the draw's selected_<family>.txt.

- 6 kept E05 v2 families: every existing row, verbatim line.
- chiral_direction_toward / _away: rows on dev_twins scenes and siblings verbatim (Stage-3 drops them itself),
  plus the drawn kept rows (verbatim) and the drawn new rows.
- New families: the drawn rows; lettered rows get "ABCD"[i % 4] by position in sha256(row_id) order.
s2_nodt = the same rows minus every row on the 30 dev_twins scenes and their same-room siblings.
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
from strata_v3n import CHIRAL_FAMILIES  # noqa: E402
from v3n_common import KEPT_V2_FAMILIES, LETTERS, MC_FAMILIES, NEW_FAMILIES, render_mc_prompt, sha256_hex  # noqa: E402

E05_V2 = Path("/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/e05_v2_all_verified.jsonl")
E05_V2_SHA = "30e4063147336a18b53e3fa1fff5457f5fb4f06e7dd4d2996c4d5ad1d547ce96"
K1 = Path("/scratch/jjyeung/orch_n30/k1_ops3/work/manifest_v2/a40fbc19.json")


def write_with_sha(path: Path, lines) -> str:
    with path.open("w", encoding="utf-8") as fh:
        for ln in lines:
            fh.write(ln + "\n")
    dg = hashlib.sha256(path.read_bytes()).hexdigest()
    Path(str(path) + ".sha256").write_text(f"{dg}  {path.name}\n")
    return dg


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cands-dir", type=Path, required=True)
    ap.add_argument("--chiral-cands-dir", type=Path, required=True)
    ap.add_argument("--run-dir", type=Path, required=True)
    ap.add_argument("--draw-dir", type=Path, required=True)
    ap.add_argument("--dev-twins", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--exclude-kept", type=Path, default=None)
    ap.add_argument("--name-prefix", default="e05_v3n")
    args = ap.parse_args()
    excl = set()
    if args.exclude_kept:
        excl = {l.split("\t")[0].strip() for l in args.exclude_kept.read_text().splitlines() if l.strip() and not l.startswith("#")}
    raw = E05_V2.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == E05_V2_SHA
    dt = sorted({ln.split("#", 1)[0].strip() for ln in args.dev_twins.read_text().splitlines()} - {""})
    room_of = {c["canonical"]: c["room"].replace("::", "/") for c in json.loads(K1.read_bytes())["captures"]}
    dt_rooms = {room_of[s] for s in dt if s in room_of}

    def on_dt(scene: str) -> bool:
        return scene in dt or room_of.get(scene) in dt_rooms

    sel = {}
    for fam in tuple(NEW_FAMILIES) + CHIRAL_FAMILIES:
        sel[fam] = [l.strip() for l in (args.draw_dir / f"selected_{fam}.txt").read_text().splitlines() if l.strip()]
    sel_set = {f: set(v) for f, v in sel.items()}
    dec = {}
    for l in (args.run_dir / "decisions.jsonl").read_text().splitlines():
        if l.strip():
            d = json.loads(l)
            dec[d["row_id"]] = d

    out_lines, out_rows_meta = [], []  # (line, family, scene)
    stats = Counter()
    for line in raw.decode("utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        fam = r["task_family"]
        if fam not in KEPT_V2_FAMILIES:
            stats[f"dropped_v2:{fam}"] += 1
            continue
        if r["row_id"] in excl:
            stats[f"dropped_instance0:{fam}"] += 1
            continue
        if fam in CHIRAL_FAMILIES and not on_dt(r["canonical_scene"]) and r["row_id"] not in sel_set[fam]:
            stats[f"chiral_kept_not_drawn:{fam}"] += 1
            continue
        out_lines.append(line)
        out_rows_meta.append((fam, r["canonical_scene"]))
        stats[f"kept_v2:{fam}"] += 1

    def audit_of(r, d):
        return {**d["audit"], "verdict_reason": d["reason"],
                "referents": [{"label": x["label"], "instance_id": x["instance_id"], "best_frame": x["best_frame"]}
                              for x in r["referents"]],
                "recompute_math_exact": True,
                "selection": "L1 sampling notice: water-filling over fixed strata, sha256(row_id) order within strata"}

    base_keys = ("row_id", "dataset", "canonical_scene", "canonical_room", "exclusion_sha256", "extent_calibration",
                 "unit", "template_idx", "template_source", "contact_frames_1idx")
    for fam in CHIRAL_FAMILIES:
        cands = {json.loads(l)["row_id"]: json.loads(l) for l in (args.chiral_cands_dir / f"cands_{fam}.jsonl").read_text().splitlines() if l.strip()}
        for rid in sel[fam]:
            if rid not in cands:
                continue  # kept v2 row, already written verbatim
            r, d = cands[rid], dec[rid]
            assert d["verdict"] == "pass"
            o = {"row_id": rid, "stream": r["stream"], "task_family": fam, "epistemic_mode": r["epistemic_mode"]}
            o.update({k: r[k] for k in base_keys if k != "row_id"})
            o.update({"metric_scale_locked": 1, "twin_of": r["twin_of"], "prompt": r["prompt"], "gt_solver": r["gt_solver"],
                      "gt_detail": r["gt_detail"], "audit": audit_of(r, d)})
            out_lines.append(json.dumps(o, ensure_ascii=False))
            out_rows_meta.append((fam, r["canonical_scene"]))
            stats[f"new:{fam}"] += 1

    for fam in NEW_FAMILIES:
        cands = {}
        for l in (args.cands_dir / f"cands_{fam}.jsonl").read_text().splitlines():
            if l.strip():
                r = json.loads(l)
                cands[r["row_id"]] = r
        ids = sorted(sel[fam], key=sha256_hex)
        for i, rid in enumerate(ids):
            r, d = cands[rid], dec[rid]
            assert d["verdict"] == "pass"
            o = {"row_id": rid, "stream": "S7_v3n_lettered" if fam in MC_FAMILIES else "S6_v3n_natural_range",
                 "task_family": fam, "epistemic_mode": "CLEAN_1PASS"}
            o.update({k: r[k] for k in base_keys if k != "row_id"})
            o["metric_scale_locked"] = 1
            if fam in MC_FAMILIES:
                letter = LETTERS[i % 4]
                pos = LETTERS.index(letter)
                distract = sorted(r["distractor_options"], key=lambda t: sha256_hex(rid + ":opt:" + t))
                options = distract[:pos] + [r["correct_option"]] + distract[pos:]
                assert options[pos] == r["correct_option"] and len(set(options)) == 4
                o.update({"mc_subtype": r["mc_subtype"], "question": r["question"], "options": options,
                          "prompt": render_mc_prompt(r["question"], options),
                          "gt_solver": {"op": fam, "exact_val": letter, "canonical_answer": letter,
                                        "answer_type": "mc_letter", "correct_option": r["correct_option"]}})
            else:
                o.update({"prompt": r["prompt"], "gt_solver": r["gt_solver"]})
            o["gt_detail"] = r["gt_detail"]
            o["audit"] = audit_of(r, d)
            out_lines.append(json.dumps(o, ensure_ascii=False))
            out_rows_meta.append((fam, r["canonical_scene"]))
            stats[f"new:{fam}"] += 1

    args.out_dir.mkdir(parents=True, exist_ok=True)
    main_p = args.out_dir / f"{args.name_prefix}_all_verified.jsonl"
    nodt_p = args.out_dir / f"{args.name_prefix}_s2_nodt.jsonl"
    dg_main = write_with_sha(main_p, out_lines)
    nodt = [ln for ln, (f, sc) in zip(out_lines, out_rows_meta) if not on_dt(sc)]
    dg_nodt = write_with_sha(nodt_p, nodt)
    fam_main = Counter(f for f, _ in out_rows_meta)
    fam_nodt = Counter(f for f, sc in out_rows_meta if not on_dt(sc))
    rep = {"main": {"path": str(main_p), "sha256": dg_main, "rows": len(out_lines), "by_family": dict(sorted(fam_main.items()))},
           "s2_nodt": {"path": str(nodt_p), "sha256": dg_nodt, "rows": len(nodt), "by_family": dict(sorted(fam_nodt.items()))},
           "stats": dict(sorted(stats.items())), "dev_twins_rooms": len(dt_rooms)}
    (args.out_dir / "assemble_report.json").write_text(json.dumps(rep, indent=2) + "\n")
    print(json.dumps(rep, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
