"""Single-command `G3` gate evaluator for one sealed Stage-3 consolidated bundle.

Sub-gates (each `PASS` / `FAIL` / `SKIPPED` in `g3_gate_receipt.json`):
  1. `r0_dev_delta`      R0-dev direct zero-tool QA, paired delta vs `--baseline-preds-jsonl` (B0) >= +3.0 pp.
  2. `dev_twins`         Stage-3-held-out counterfactual twins (Stage-2 trained K1 geometry on these 30 rooms;
                         the receipt's `dev_twins_lineage` records both facts): both_twins_correct >= 80 %, ordinary_non_twin drop <= 1 pp
                         vs B0 on the same rows; correct_flip reported (optional `--min-correct-flip-pct`).
  3. `slot_shuffle_drop` the same questions under `slot_intervention_mode="none"` vs `"shuffle"`, drop >= 10 pp.
  4. `geometry`          optional (`--run-geom-eval`): `fast_eval.py` K1-heldout + Hab90 non-regression vs
                         `--geom-ref-json`, and batch-1 p95 latency <= 150 ms.
`overall` is `PASS` iff every non-skipped sub-gate passes and the bundle checks pass.

Subcommand `prepare-dev-twins` converts the `work_bs4_counterfactual_slots/cache` split into normalized JSONL.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from .eval_7bench_qa import (
    EvalItem,
    TOOL_MARKER_RE,
    ZeroToolViolation,
    add_model_args,
    evaluate_items,
    is_correct,
    load_adapter,
    load_items,
    preflight_media,
    read_pred_jsonl,
    score_prediction,
    sha256_file,
    verify_sealed_bundle,
    write_json,
    write_jsonl,
)

DEFAULT_THRESHOLDS = {
    "r0_min_delta_pp": 3.0,
    "twins_min_both_correct_pct": 80.0,
    "ordinary_max_drop_pp": 1.0,
    "shuffle_min_drop_pp": 10.0,
    "latency_max_p95_ms": 150.0,
    "geom_rot_med_tol_deg": 0.5,
    "geom_absrel_tol": 0.005,
    "geom_delta1_tol": 0.005,
}


def _pct(vals: Sequence[float]) -> float:
    return 100.0 * math.fsum(vals) / len(vals) if vals else float("nan")


def _verdict(ok: bool) -> str:
    return "PASS" if ok else "FAIL"


# ---------------------------------------------------------------------------------------------------
# Baseline predictions (B0)
# ---------------------------------------------------------------------------------------------------


def load_baseline_scores(path: Optional[str], items: Sequence[EvalItem]) -> Dict[str, float]:
    """Re-score B0 predictions with the same canonical scorer (`pred_text`), or trust `score` if no text."""
    if not path:
        return {}
    _, rows = read_pred_jsonl(Path(path))
    by_qid = {str(r["qid"]): r for r in rows if r.get("slot_intervention_mode", "none") == "none"}
    out: Dict[str, float] = {}
    for it in items:
        r = by_qid.get(it.qid)
        if r is None:
            continue
        if "pred_text" in r:
            if TOOL_MARKER_RE.search(str(r["pred_text"])):
                raise ZeroToolViolation(f"Baseline prediction {it.qid} contains tool markers")
            out[it.qid] = score_prediction(it.answer_type, str(r["pred_text"]), it.gold, it.options, it.label_set)[0]
        else:
            out[it.qid] = float(r["score"])
    return out


# ---------------------------------------------------------------------------------------------------
# Sub-gates
# ---------------------------------------------------------------------------------------------------


def gate_r0_dev(rows: Sequence[Mapping[str, Any]], baseline: Mapping[str, float], min_delta_pp: float) -> Dict[str, Any]:
    qids = sorted(r["qid"] for r in rows)
    score = {r["qid"]: float(r["score"]) for r in rows}
    missing = [q for q in qids if q not in baseline]
    acc = _pct([score[q] for q in qids])
    res: Dict[str, Any] = {"n": len(qids), "accuracy_pct": round(acc, 4), "threshold_delta_pp": min_delta_pp}
    if not qids:
        res.update(verdict="FAIL", reason="no R0-dev items")
        return res
    if missing:
        res.update(verdict="FAIL", reason=f"baseline missing {len(missing)} qids", baseline_missing=missing[:10])
        return res
    b_acc = _pct([baseline[q] for q in qids])
    diffs = np.asarray([score[q] - baseline[q] for q in qids], dtype=np.float64)
    delta = acc - b_acc
    res.update(
        baseline_accuracy_pct=round(b_acc, 4),
        delta_pp=round(delta, 4),
        paired_wins=int((diffs > 0).sum()),
        paired_losses=int((diffs < 0).sum()),
        verdict=_verdict(delta >= min_delta_pp - 1e-9),
    )
    return res


def gate_dev_twins(
    rows: Sequence[Mapping[str, Any]],
    items: Sequence[EvalItem],
    baseline: Mapping[str, float],
    min_both_pct: float,
    max_ord_drop_pp: float,
    min_correct_flip_pct: Optional[float] = None,
) -> Dict[str, Any]:
    by_qid = {r["qid"]: r for r in rows}
    it_by = {it.qid: it for it in items}
    pairs: Dict[str, Dict[str, str]] = {}
    for it in items:
        pid = it.extra.get("twin_pair_id")
        if pid:
            role = str(it.extra.get("twin_role", "a"))
            if role in pairs.setdefault(str(pid), {}):
                raise ValueError(f"Twin pair {pid} has duplicate role {role}")
            pairs[str(pid)][role] = it.qid
    both, flip, flip_cond, invariant = [], [], [], []
    by_type: Dict[str, List[float]] = {}
    incomplete = 0
    for pid, mem in sorted(pairs.items()):
        if set(mem) != {"a", "b"}:
            incomplete += 1
            continue
        ra, rb = by_qid[mem["a"]], by_qid[mem["b"]]
        ia, ib = it_by[mem["a"]], it_by[mem["b"]]
        ca, cb = bool(ra["correct"]), bool(rb["correct"])
        both.append(1.0 if (ca and cb) else 0.0)
        by_type.setdefault(str(ia.extra.get("twin_type", "default")), []).append(both[-1])
        gold_differs = str(ia.gold).strip().lower() != str(ib.gold).strip().lower()
        if gold_differs:
            pa, pb = ra.get("parsed"), rb.get("parsed")
            flip.append(1.0 if (ca and cb and pa != pb) else 0.0)
            invariant.append(1.0 if (pa is not None and pa == pb) else 0.0)
            if ca:
                flip_cond.append(1.0 if cb else 0.0)
    ord_qids = sorted(it.qid for it in items if it.extra.get("is_ordinary_non_twin"))
    ord_acc = _pct([float(by_qid[q]["score"]) for q in ord_qids])
    res: Dict[str, Any] = {
        "n_items": len(rows),
        "n_pairs": len(both),
        "n_incomplete_pairs": incomplete,
        "both_twins_correct_pct": round(_pct(both), 4) if both else None,
        "both_twins_by_type_pct": {k: round(_pct(v), 4) for k, v in sorted(by_type.items())},
        "correct_flip_pct": round(_pct(flip), 4) if flip else None,
        "correct_flip_cond_pct": round(_pct(flip_cond), 4) if flip_cond else None,
        "spurious_invariance_pct": round(_pct(invariant), 4) if invariant else None,
        "n_ordinary": len(ord_qids),
        "ordinary_non_twin_pct": round(ord_acc, 4) if ord_qids else None,
        "thresholds": {"both_twins_min_pct": min_both_pct, "ordinary_max_drop_pp": max_ord_drop_pp,
                       "correct_flip_min_pct": min_correct_flip_pct},
    }
    reasons: List[str] = []
    if not both or incomplete:
        reasons.append(f"pairs={len(both)} incomplete={incomplete}")
    elif _pct(both) < min_both_pct - 1e-9:
        reasons.append("both_twins_correct below threshold")
    if ord_qids:
        missing = [q for q in ord_qids if q not in baseline]
        if missing:
            reasons.append(f"baseline missing {len(missing)} ordinary qids")
        else:
            b_ord = _pct([baseline[q] for q in ord_qids])
            drop = b_ord - ord_acc
            res.update(ordinary_baseline_pct=round(b_ord, 4), ordinary_drop_pp=round(drop, 4))
            if drop > max_ord_drop_pp + 1e-9:
                reasons.append("ordinary_non_twin drop above threshold")
    else:
        reasons.append("no ordinary_non_twin rows")
    if min_correct_flip_pct is not None and (not flip or _pct(flip) < min_correct_flip_pct - 1e-9):
        reasons.append("correct_flip below threshold")
    res["verdict"] = "FAIL" if reasons else "PASS"
    if reasons:
        res["reasons"] = reasons
    return res


def gate_slot_shuffle(rows_none: Sequence[Mapping[str, Any]], rows_shuf: Sequence[Mapping[str, Any]], min_drop_pp: float) -> Dict[str, Any]:
    a = {r["qid"]: float(r["score"]) for r in rows_none}
    b = {r["qid"]: float(r["score"]) for r in rows_shuf}
    if not b or set(b) - set(a):
        return {"verdict": "FAIL", "reason": "shuffle set empty or not a subset of the clean set"}
    qids = sorted(b)
    acc_none, acc_shuf = _pct([a[q] for q in qids]), _pct([b[q] for q in qids])
    drop = acc_none - acc_shuf
    by_bm: Dict[str, Tuple[List[float], List[float]]] = {}
    bm_of = {r["qid"]: r["benchmark"] for r in rows_shuf}
    for q in qids:
        x = by_bm.setdefault(bm_of[q], ([], []))
        x[0].append(a[q])
        x[1].append(b[q])
    return {
        "n": len(qids),
        "acc_none_pct": round(acc_none, 4),
        "acc_shuffle_pct": round(acc_shuf, 4),
        "drop_pp": round(drop, 4),
        "drop_by_split_pp": {k: round(_pct(v[0]) - _pct(v[1]), 4) for k, v in sorted(by_bm.items())},
        "threshold_drop_pp": min_drop_pp,
        "verdict": _verdict(drop >= min_drop_pp - 1e-9),
    }


GEOM_PATH_FLAGS = (
    ("k1_manifest", "--manifest"),
    ("k1_frames_root", "--frames-root"),
    ("k1_gt_root", "--gt-root"),
    ("k1_excl_dir", "--excl-dir"),
    ("hab_npz", "--habitat-npz"),
    ("geom_da3_dir", "--da3-dir"),
)


def geometry_path_args(args: argparse.Namespace) -> List[str]:
    """Explicit `fast_eval.py` data paths (Orchard-staged K1 / Hab90 / DA3) so no Trinity default is used."""
    out: List[str] = []
    for attr, flag in GEOM_PATH_FLAGS:
        v = getattr(args, attr, None)
        if v:
            if not Path(v).exists():
                raise FileNotFoundError(f"--{attr.replace('_', '-')} {v} does not exist")
            out += [flag, str(v)]
    return out


def gate_geometry(args: argparse.Namespace, out_dir: Path, th: Mapping[str, float]) -> Dict[str, Any]:
    """Call `fast_eval.py` (K1-heldout native + Hab90) and compare to `--geom-ref-json`."""
    py = args.geom_python or sys.executable
    pkg_root = str(Path(__file__).resolve().parents[1])
    recs: Dict[str, Any] = {}
    try:
        path_args = geometry_path_args(args)
    except FileNotFoundError as exc:
        return {"verdict": "FAIL", "reason": str(exc)}
    if not path_args and not getattr(args, "allow_trinity_geom_defaults", False):
        return {"verdict": "FAIL", "reason": "geometry gate needs explicit --k1-manifest/--k1-frames-root/--k1-gt-root/"
                "--k1-excl-dir/--hab-npz (or --allow-trinity-geom-defaults)"}
    for mode, name in (("native_k1", "k1_heldout"), ("habitat_e0", "hab90")):
        out_json = out_dir / f"geom_{name}.json"
        cmd = [py, "-B", "-m", "spatial_v2.fast_eval", "--mode", mode, "--bundle-dir", args.bundle_dir,
               "--out-json", str(out_json)] + path_args + list(args.geom_extra_args or [])
        proc = subprocess.run(cmd, cwd=pkg_root, capture_output=True, text=True)
        if proc.returncode != 0:
            return {"verdict": "FAIL", "reason": f"fast_eval {mode} exit {proc.returncode}", "stderr_tail": proc.stderr[-2000:]}
        recs[name] = json.loads(out_json.read_text())
    k1 = recs["k1_heldout"].get("native_k1_heldout", {})
    hab = recs["hab90"].get("habitat_e0", {})
    cur = {
        "k1_rot_med_deg": k1.get("overall", {}).get("rot_med_deg"),
        "k1_absrel": k1.get("overall", {}).get("absrel"),
        "k1_delta1": k1.get("overall", {}).get("delta1"),
        "hab90_fovfix_absrel": hab.get("fovfix", {}).get("absrel"),
        "hab90_fovfix_delta1": hab.get("fovfix", {}).get("delta1"),
        "latency_p95_ms": k1.get("latency_batch1_ms", {}).get("p95"),
    }
    res: Dict[str, Any] = {"current": cur, "receipts": {k: f"geom_{k}.json" for k in recs}, "path_args": path_args}
    reasons: List[str] = []
    lat = cur["latency_p95_ms"]
    if lat is None or float(lat) > th["latency_max_p95_ms"]:
        reasons.append(f"batch-1 p95 latency {lat} ms > {th['latency_max_p95_ms']}")
    if args.geom_ref_json:
        ref = json.loads(Path(args.geom_ref_json).read_text())
        res["reference"] = ref
        checks = (
            ("k1_rot_med_deg", +1, th["geom_rot_med_tol_deg"]),
            ("k1_absrel", +1, th["geom_absrel_tol"]),
            ("k1_delta1", -1, th["geom_delta1_tol"]),
            ("hab90_fovfix_absrel", +1, th["geom_absrel_tol"]),
            ("hab90_fovfix_delta1", -1, th["geom_delta1_tol"]),
        )
        for key, worse_sign, tol in checks:
            if ref.get(key) is None:
                continue
            if cur[key] is None or worse_sign * (float(cur[key]) - float(ref[key])) > tol:
                reasons.append(f"{key} regressed: {cur[key]} vs ref {ref[key]} (tol {tol})")
    else:
        reasons.append("--geom-ref-json missing: non-regression cannot be checked")
    res["verdict"] = "FAIL" if reasons else "PASS"
    if reasons:
        res["reasons"] = reasons
    return res


# ---------------------------------------------------------------------------------------------------
# dev_twins preparation from the BS4 counterfactual cache
# ---------------------------------------------------------------------------------------------------

_FIXED_LABELS = {"chiral_4way": ["front", "right", "back", "left"], "motion_yaw_2way": ["clockwise", "counterclockwise"]}
_REL_SIZE_RE = re.compile(r"between (?:the )?(.+?) and (?:the )?(.+?)[,;:]", re.IGNORECASE)


def prepare_dev_twins(cache_dir: str, out_jsonl: str, split: str = "dev_twins") -> Dict[str, Any]:
    cdir = Path(cache_dir)
    rows = json.loads((cdir / "dataset_rows.json").read_text())
    pairs = json.loads((cdir / "twin_pairs.json").read_text())
    by_idx = {int(r["idx"]): r for r in rows}
    role: Dict[int, Tuple[str, str, str]] = {}
    for p in pairs:
        if p.get("split") != split:
            continue
        role[int(p["idx_a"])] = (p["pair_id"], "a", p["twin_type"])
        role[int(p["idx_b"])] = (p["pair_id"], "b", p["twin_type"])
    out: List[Dict[str, Any]] = []
    n_skipped = 0
    for r in rows:
        if r.get("split") != split:
            continue
        ht = str(r["head_type"])
        label_set: Optional[List[str]] = None
        if ht.startswith("reg_"):
            at = "numeric"
        else:
            at = "label"
            label_set = _FIXED_LABELS.get(ht)
            if ht == "rel_size_2way":
                meta = r.get("meta") or {}
                if meta.get("obj_a") and meta.get("obj_b"):
                    label_set = [str(meta["obj_a"]), str(meta["obj_b"])]  # both objects the prompt names
                else:
                    m = _REL_SIZE_RE.search(str(r["prompt"]) + ",")
                    label_set = [m.group(1).strip(), m.group(2).strip()] if m else None
            if not label_set:
                n_skipped += 1
                continue
        row: Dict[str, Any] = {
            "qid": f"dev_twins:{r['row_id']}",
            "benchmark": "dev_twins",
            "category": str(r["task_family"]),
            "question": str(r["prompt"]),
            "options": None,
            "answer_type": at,
            "label_set": label_set,
            "gold": r["canonical_answer"],
            "scene_id": str(r["canonical_scene"]),
            "media": {"canonical_scene": r["canonical_scene"], "dataset": r["dataset"],
                      "contact_frames_0idx": r.get("contact_frames_0idx")},
            "is_ordinary_non_twin": bool(r.get("is_ordinary_non_twin", False)),
        }
        if int(r["idx"]) in role:
            pid, rl, tt = role[int(r["idx"])]
            row.update(twin_pair_id=pid, twin_role=rl, twin_type=tt)
        out.append(row)
    # Drop pairs whose partner was skipped so every pair stays complete
    have = {}
    for o in out:
        if "twin_pair_id" in o:
            have.setdefault(o["twin_pair_id"], set()).add(o["twin_role"])
    out = [o for o in out if "twin_pair_id" not in o or have[o["twin_pair_id"]] == {"a", "b"}]
    p = Path(out_jsonl)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(o, sort_keys=True) + "\n" for o in out), encoding="utf-8")
    info = {"n_items": len(out), "n_pairs": sum(1 for v in have.values() if v == {"a", "b"}),
            "n_ordinary": sum(1 for o in out if o["is_ordinary_non_twin"]), "n_skipped_no_label_set": n_skipped,
            "out": str(p), "sha256": sha256_file(p)}
    print(json.dumps(info))
    return info


# ---------------------------------------------------------------------------------------------------
# dev_twins lineage (which training stages saw the 30 dev_twins K1 rooms)
# ---------------------------------------------------------------------------------------------------


def dev_twins_lineage(args: argparse.Namespace, tw_items: Sequence[EvalItem]) -> Dict[str, Any]:
    """Receipt block stating whether the evaluated bundle (and its Stage-2 parent) trained on dev_twins rooms."""
    scenes = sorted({str((it.model_input.get("media") or {}).get("canonical_scene") or it.model_input.get("scene_id", ""))
                     for it in tw_items} - {""})
    man: Dict[str, Any] = {}
    mp = Path(args.bundle_dir) / "manifest.json"
    if mp.is_file():
        man = json.loads(mp.read_text())
    excl = dict(man.get("stage3_eval_exclusions") or {})
    excluded = set(excl.get("exclude_scenes") or [])
    dropped = set(excl.get("dropped_captures") or [])
    s3_qa_excluded = bool(scenes) and set(scenes) <= (excluded | dropped)
    in_k1_train: Optional[int] = None
    if getattr(args, "k1_manifest", None) and Path(args.k1_manifest).is_file():
        caps = json.loads(Path(args.k1_manifest).read_text())["captures"]
        caps = caps if isinstance(caps, list) else list(caps.values())
        split = {str(c["canonical"]): str(c.get("k1_split", c.get("split", ""))) for c in caps}
        in_k1_train = sum(1 for s in scenes if split.get(s) == "train")
    s2_flag = getattr(args, "parent_s2_trained_dev_twins_rooms", "yes")
    return {
        "n_dev_twins_scenes": len(scenes),
        "stage": man.get("stage"),
        "stage3_excluded_dev_twins_from_qa_and_k1_replay": s3_qa_excluded,
        "stage3_exclude_scenes_sha256": excl.get("exclude_scenes_sha256"),
        "stage3_qa_rows_dropped": excl.get("dropped_qa_rows"),
        "dev_twins_scenes_with_k1_split_train": in_k1_train,
        "parent_stage2_trained_geometry_on_dev_twins_rooms": {"yes": True, "no": False}.get(s2_flag),
        "parent_bundle_sha256": man.get("parent_bundle_sha256"),
        "heldout_scope": ("qa_only: Stage-2 trained K1 geometry on these rooms; use vsi5130/dsi/R0-dev for "
                          "fully unseen-room claims") if s2_flag != "no" else "qa_and_geometry",
    }


# ---------------------------------------------------------------------------------------------------
# Main gate
# ---------------------------------------------------------------------------------------------------


def run_gate(args: argparse.Namespace) -> Dict[str, Any]:
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    th = dict(DEFAULT_THRESHOLDS)
    for k in th:
        v = getattr(args, k, None)
        if v is not None:
            th[k] = float(v)
    t0 = time.time()
    bundle = verify_sealed_bundle(args.bundle_dir, args.expected_bundle_sha256, args.expected_fp32_gdn)
    r0_items = load_items(args.r0_dev_jsonl, benchmark="r0_dev")
    tw_items = load_items(args.dev_twins_jsonl, benchmark="dev_twins")
    for it in r0_items:
        it.benchmark = "r0_dev"
    for it in tw_items:
        it.benchmark = "dev_twins"
    clash = {it.qid for it in r0_items} & {it.qid for it in tw_items}
    if clash:
        raise ValueError(f"R0-dev and dev_twins share qids: {sorted(clash)[:5]}")
    lineage = dev_twins_lineage(args, tw_items)
    if args.require_stage3_dev_twins_exclusion and not lineage["stage3_excluded_dev_twins_from_qa_and_k1_replay"]:
        raise RuntimeError(f"Bundle manifest does not record the dev_twins Stage-3 exclusion: {lineage}")
    media_check = None
    if not args.no_media_preflight and not (args.mock_model and not args.input_builder):
        media_check = preflight_media(r0_items + tw_items, args.media_root)
    adapter = load_adapter(args, bundle)
    eval_state = adapter.eval_state()

    rows_r0 = evaluate_items(adapter, r0_items, "none", log_every=args.log_every)
    rows_tw = evaluate_items(adapter, tw_items, "none", log_every=args.log_every)
    shuffle_items = (r0_items if args.shuffle_on in ("r0", "both") else []) + (tw_items if args.shuffle_on in ("twins", "both") else [])
    rows_sh = evaluate_items(adapter, shuffle_items, "shuffle", seed=args.shuffle_seed, log_every=args.log_every)
    rows_zero: List[Dict[str, Any]] = []
    if args.report_zero_drop:
        # `shuffle` splices channel groups across slot types; `zero` removes slot content outright. Reporting both
        # separates "slots carry the answer" from "out-of-manifold slot chimeras break decoding" (audit P2-3).
        rows_zero = evaluate_items(adapter, shuffle_items, "zero", seed=args.shuffle_seed, log_every=args.log_every)
    hdr = {"bundle_sha256": bundle["bundle_sha256"], "kind": "g3_gate_preds"}
    write_jsonl(out_dir / "preds_r0_dev_none.jsonl", hdr, rows_r0)
    write_jsonl(out_dir / "preds_dev_twins_none.jsonl", hdr, rows_tw)
    write_jsonl(out_dir / "preds_shuffle.jsonl", hdr, rows_sh)
    if rows_zero:
        write_jsonl(out_dir / "preds_zero.jsonl", hdr, rows_zero)

    baseline = load_baseline_scores(args.baseline_preds_jsonl, r0_items + tw_items)
    gates: Dict[str, Any] = {
        "r0_dev_delta": gate_r0_dev(rows_r0, baseline, th["r0_min_delta_pp"]),
        "dev_twins": gate_dev_twins(rows_tw, tw_items, baseline, th["twins_min_both_correct_pct"],
                                    th["ordinary_max_drop_pp"], args.min_correct_flip_pct),
        "slot_shuffle_drop": gate_slot_shuffle(rows_r0 + rows_tw, rows_sh, th["shuffle_min_drop_pp"]),
        "geometry": gate_geometry(args, out_dir, th) if args.run_geom_eval else {"verdict": "SKIPPED"},
    }
    if rows_zero:
        z = gate_slot_shuffle(rows_r0 + rows_tw, rows_zero, th["shuffle_min_drop_pp"])
        z.pop("verdict", None)
        z["note"] = "report only (not gating): slot_intervention_mode='zero' drop, paired with the shuffle gate"
        gates_report = {"slot_zero_drop": z}
    else:
        gates_report = {}
    all_rows = rows_r0 + rows_tw + rows_sh + rows_zero
    if any(TOOL_MARKER_RE.search(str(r["pred_text"])) for r in all_rows):
        raise ZeroToolViolation("Tool markers in G3 predictions")
    lats = [float(r["latency_ms"]) for r in rows_r0 + rows_tw]
    overall = all(g["verdict"] in ("PASS", "SKIPPED") for g in gates.values())
    receipt = {
        "kind": "g3_gate_receipt",
        "overall": _verdict(overall),
        "bundle_sha256": bundle["bundle_sha256"],
        "bundle": bundle,
        "eval_state": eval_state,
        "model_source": "mock" if adapter.is_mock else "bundle",
        "zero_tool": {"tool_calls": 0, "tool_markers_found": 0, "runtime_guard": not args.no_runtime_guard},
        "thresholds": th,
        "gates": gates,
        "reports": gates_report,
        "dev_twins_lineage": lineage,
        "media_preflight": media_check,
        "qa_latency_ms": {"p50": round(float(np.percentile(lats, 50)), 4) if lats else None,
                          "p95": round(float(np.percentile(lats, 95)), 4) if lats else None,
                          "note": "full zero-tool generation; the latency gate uses fast_eval batch-1 p95"},
        "inputs": {
            "r0_dev_jsonl": str(args.r0_dev_jsonl), "r0_dev_sha256": sha256_file(args.r0_dev_jsonl),
            "dev_twins_jsonl": str(args.dev_twins_jsonl), "dev_twins_sha256": sha256_file(args.dev_twins_jsonl),
            "baseline_preds_jsonl": args.baseline_preds_jsonl,
            "baseline_sha256": sha256_file(args.baseline_preds_jsonl) if args.baseline_preds_jsonl else None,
            "shuffle_on": args.shuffle_on, "shuffle_seed": args.shuffle_seed,
        },
        "elapsed_sec": round(time.time() - t0, 3),
    }
    write_json(out_dir / "g3_gate_receipt.json", receipt)
    print(json.dumps({"overall": receipt["overall"], **{k: v["verdict"] for k, v in gates.items()}}), flush=True)
    return receipt


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Spatial-V2 G3 gate evaluator")
    sub = ap.add_subparsers(dest="cmd")
    pt = sub.add_parser("prepare-dev-twins")
    pt.add_argument("--cache-dir", required=True)
    pt.add_argument("--out", required=True)
    g = sub.add_parser("gate")
    add_model_args(g)
    g.add_argument("--r0-dev-jsonl", required=True)
    g.add_argument("--dev-twins-jsonl", required=True)
    g.add_argument("--baseline-preds-jsonl", default=None)
    g.add_argument("--out-dir", required=True)
    g.add_argument("--shuffle-on", choices=("r0", "twins", "both"), default="both")
    g.add_argument("--shuffle-seed", type=int, default=0)
    g.add_argument("--min-correct-flip-pct", type=float, default=None)
    g.add_argument("--report-zero-drop", action="store_true",
                   help="Also run slot_intervention_mode='zero' on the shuffle set and report its drop (not gating)")
    g.add_argument("--run-geom-eval", action="store_true")
    g.add_argument("--geom-ref-json", default=None, help='{"k1_rot_med_deg":..,"k1_absrel":..,"k1_delta1":..,"hab90_fovfix_absrel":..}')
    g.add_argument("--geom-python", default=None)
    g.add_argument("--k1-manifest", default=None, help="fast_eval --manifest (Orchard: <k1>/manifest_train_clean.json)")
    g.add_argument("--k1-frames-root", default=None, help="fast_eval --frames-root")
    g.add_argument("--k1-gt-root", default=None, help="fast_eval --gt-root")
    g.add_argument("--k1-excl-dir", default=None, help="fast_eval --excl-dir")
    g.add_argument("--hab-npz", default=None, help="fast_eval --habitat-npz (Hab90)")
    g.add_argument("--geom-da3-dir", default=None, help="fast_eval --da3-dir")
    g.add_argument("--allow-trinity-geom-defaults", action="store_true")
    g.add_argument("--parent-s2-trained-dev-twins-rooms", choices=("yes", "no", "unknown"), default="yes",
                   help="Stage-2 parent trained K1 geometry on the dev_twins rooms (default yes: all 30 are k1_split=train)")
    g.add_argument("--require-stage3-dev-twins-exclusion", action="store_true",
                   help="Fail unless the bundle manifest records the dev_twins Stage-3 exclusion")
    g.add_argument("--geom-extra-args", nargs=argparse.REMAINDER, default=None)
    for k in DEFAULT_THRESHOLDS:
        g.add_argument("--" + k.replace("_", "-"), dest=k, type=float, default=None)
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0].startswith("--"):
        argv = ["gate"] + argv  # single-command form: `python -m spatial_v2.eval_g3_gate --bundle-dir ...`
    args = build_parser().parse_args(argv)
    if args.cmd == "prepare-dev-twins":
        prepare_dev_twins(args.cache_dir, args.out)
        return 0
    if args.cmd == "gate":
        rec = run_gate(args)
        return 0 if rec["overall"] == "PASS" else 1
    build_parser().print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
