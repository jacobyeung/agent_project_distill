"""CPU tests for `eval_g3_gate.py`, `eval_7bench_qa.py`, and `orchard_eval_qa_launch.sh`."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pytest
import torch
from safetensors.torch import save_file

from spatial_v2 import eval_7bench_qa as E
from spatial_v2 import eval_g3_gate as G

SPATIAL_V2_DIR = Path(E.__file__).resolve().parent
MOCK_SPEC = f"{__name__}:make_mock_model"


# ---------------------------------------------------------------------------------------------------
# Mock zero-tool model + synthetic sealed bundle
# ---------------------------------------------------------------------------------------------------


class MockZeroToolModel:
    """Answers from `mock_answers.json` in the bundle dir: {"none": {qid: text}, "shuffle": {qid: text}}."""

    is_mock = True
    training = False

    def __init__(self, answers: Dict[str, Dict[str, str]], behavior: str = "") -> None:
        self.answers = answers
        self.behavior = behavior
        self.calls: List[str] = []

    def generate_zero_tool(self, prompt_text: str, model_input: Dict[str, Any], max_new_tokens: int = 32,
                           temperature: float = 0.0, slot_intervention_mode: str = "none", **_: Any) -> Dict[str, Any]:
        assert temperature == 0.0
        assert "gold" not in model_input and "answer" not in model_input
        qid = model_input["qid"]
        self.calls.append(f"{slot_intervention_mode}:{qid}")
        if self.behavior == "subprocess":
            subprocess.run(["true"])
        table = self.answers.get(slot_intervention_mode) or self.answers["none"]
        text = table.get(qid, self.answers["none"].get(qid, ""))
        return {"generated_ids": None, "texts": [text], "prefill_ms": 10.0, "decode_ms": 5.0}


def make_mock_model(bundle_dir: str) -> MockZeroToolModel:
    cfg = json.loads((Path(bundle_dir) / "mock_answers.json").read_text())
    return MockZeroToolModel(cfg["answers"], cfg.get("behavior", ""))


GDN_NAMES = [f"lm.model.language_model.layers.{i}.linear_attn.{p}" for i in range(2) for p in ("A_log", "dt_bias", "norm.weight")]


def make_bundle(root: Path, *, gdn_dtype: torch.dtype = torch.float32, extra_keys: Optional[List[str]] = None,
                answers: Optional[Dict[str, Dict[str, str]]] = None, behavior: str = "") -> Path:
    b = root / "bundle"
    b.mkdir(parents=True, exist_ok=True)
    sd = {n: torch.zeros(4, dtype=gdn_dtype) for n in GDN_NAMES}
    sd["lm.model.embed_tokens.weight"] = torch.randn(8, 4, dtype=torch.bfloat16)
    for k in extra_keys or []:
        sd[k] = torch.zeros(2)
    save_file(sd, str(b / "model_consolidated.safetensors"))
    sha = hashlib.sha256((b / "model_consolidated.safetensors").read_bytes()).hexdigest()
    (b / "model_config.json").write_text(json.dumps({"tiny": True, "requires_teacher_files": False,
                                                     "external_tool_calls_at_inference": False}))
    (b / "dtype_manifest.json").write_text(json.dumps({
        "weights_file": "model_consolidated.safetensors", "weights_sha256": sha,
        "gated_deltanet_fp32_count": len(GDN_NAMES), "gated_deltanet_fp32_tensors": {n: "torch.float32" for n in GDN_NAMES},
        "requires_teacher_files": False}))
    (b / "mock_answers.json").write_text(json.dumps({"answers": answers or {"none": {}}, "behavior": behavior}))
    return b


def write_jsonl(path: Path, rows: List[Dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


# ---------------------------------------------------------------------------------------------------
# 1. Canonical parsers and VSIBench MRA
# ---------------------------------------------------------------------------------------------------


def _lab_mra(pred, target, start=0.5, end=0.95, interval=0.05):
    """Verbatim copy of agent/evaluation/scoring.py::mean_relative_accuracy (official VSIBench)."""
    if pred is None or target is None or target == 0:
        return 0.0
    num_pts = (end - start) / interval + 2
    conf = np.linspace(start, end, int(num_pts))
    return float(((abs(pred - target) / target) <= 1 - conf).mean())


OPTS = ["A. 1.2 m", "B. 2.3 m", "C. 3.1 m", "D. 4.0 m"]


@pytest.mark.parametrize(
    "text,expected",
    [
        ("B", "B"), ("B.", "B"), ("(C)", "C"), ("**D**", "D"), ("Answer: A", "A"), ("The answer is (B).", "B"),
        ("<answer>C</answer>", "C"), ("<think>maybe A</think> D", "D"), ("B) 2.3 m", "B"), ("2.3 m", "B"),
        ("A or B", None), ("A, B", None), ("Answer: A ... answer: B", None), ("E", None), ("", None),
        ("I cannot tell from the video.", None), ("a chair is closer", None), ("b", "B"), ("A chair", None),
    ],
)
def test_parse_mcq_letter(text, expected):
    assert E.parse_mcq_letter(text, options=OPTS) == expected


def test_mcq_scoring_gold_forms():
    assert E.score_prediction("mcq", "B", "B", OPTS)[0] == 1.0
    assert E.score_prediction("mcq", "B", "2.3 m", OPTS)[0] == 1.0  # gold given as option text
    assert E.score_prediction("mcq", "B", 1, OPTS)[0] == 1.0  # gold given as option index
    assert E.score_prediction("mcq", "A or B", "B", OPTS)[0] == 0.0
    assert E.score_prediction("mcq", "garbage!!", "B", OPTS)[0] == 0.0


@pytest.mark.parametrize(
    "text,expected",
    [("3.5", 3.5), ("about 1,234 cm", 1234.0), ("45%", 45.0), (".5 meters", 0.5), ("Answer: 7", 7.0),
     ("<answer>2.25</answer>", 2.25), ("first 2 then 3", 3.0), ("three chairs", 3.0), ("", None),
     ("I cannot determine the distance.", None), ("unknown", None), ("-1.5", -1.5)],
)
def test_parse_number(text, expected):
    assert E.parse_number(text) == expected


def test_mra_matches_official_grid_and_edges():
    assert len(np.linspace(0.5, 0.95, int((0.95 - 0.5) / 0.05 + 2))) == 10
    for gt in (0.37, 1.0, 2.5, 13.0, 250.0):
        for ratio in np.linspace(0.0, 2.2, 89):
            p = float(gt * ratio)
            assert E.mean_relative_accuracy(p, gt) == _lab_mra(p, gt)
    assert E.mean_relative_accuracy(2.0, 2.0) == 1.0
    assert E.mean_relative_accuracy(1.5, 1.0) == pytest.approx(0.1)
    assert E.mean_relative_accuracy(1.05, 1.0) == _lab_mra(1.05, 1.0)  # tie on the 0.95 boundary
    assert E.mean_relative_accuracy(None, 1.0) == 0.0
    assert E.mean_relative_accuracy(1.0, 0.0) == 0.0
    assert E.score_prediction("numeric", "I refuse", "3")[0] == 0.0
    assert E.score_prediction("numeric", "{malformed", "3")[0] == 0.0
    assert E.score_prediction("numeric", "50%", "50")[0] == 1.0
    assert E.score_prediction("numeric", "1,000", "1000")[0] == 1.0


def test_parse_label_closed_set():
    yaw = ["clockwise", "counterclockwise"]
    assert E.parse_label("Counterclockwise (left).", yaw) == "counterclockwise"
    assert E.parse_label("counter-clockwise", yaw) == "counterclockwise"
    assert E.parse_label("clockwise", yaw) == "clockwise"
    assert E.parse_label("clockwise or counterclockwise", yaw) is None
    assert E.parse_label("The babyfoot table is larger.", ["table", "babyfoot table"]) == "babyfoot table"
    assert E.parse_label("", yaw) is None
    assert E.score_prediction("label", "Answer: left", "left", None, ["front", "right", "back", "left"])[0] == 1.0


def test_gold_never_reaches_model_and_tool_markers():
    with pytest.raises(E.GoldLeakError):
        E.assert_no_gold_in_model_input({"qid": "x", "media": {"ground_truth": 3}})
    with pytest.raises(E.ZeroToolViolation):
        E.assert_zero_tool_text("<tool_obs>depth=3</tool_obs> 3.0")
    with pytest.raises(E.ZeroToolViolation):
        E.assert_zero_tool_text('{"tool_calls": [1]}')
    E.assert_zero_tool_text("The chair is 3.0 m away")


# ---------------------------------------------------------------------------------------------------
# 2. Sealed bundle verification
# ---------------------------------------------------------------------------------------------------


def test_bundle_verification_fail_closed(tmp_path):
    b = make_bundle(tmp_path / "ok")
    info = E.verify_sealed_bundle(b)
    assert info["da3_metric_exported"] is False and info["gated_deltanet_fp32"] == "6/6"
    with pytest.raises(E.BundleVerificationError):
        E.verify_sealed_bundle(b, expected_sha256="0" * 64)
    b2 = make_bundle(tmp_path / "da3", extra_keys=["frontend.da3_metric.head.weight"])
    with pytest.raises(E.BundleVerificationError):
        E.verify_sealed_bundle(b2)
    b3 = make_bundle(tmp_path / "bf16", gdn_dtype=torch.bfloat16)
    with pytest.raises(E.BundleVerificationError):
        E.verify_sealed_bundle(b3)
    b4 = make_bundle(tmp_path / "tamper")
    with (b4 / "model_consolidated.safetensors").open("ab") as f:
        f.write(b"\x00")
    with pytest.raises(E.BundleVerificationError):
        E.verify_sealed_bundle(b4)
    cfg = json.loads((b / "model_config.json").read_text())
    cfg["tiny"] = False
    (b / "model_config.json").write_text(json.dumps(cfg))
    with pytest.raises(E.BundleVerificationError):  # non-tiny bundle needs 72/72
        E.verify_sealed_bundle(b)


# ---------------------------------------------------------------------------------------------------
# 3. G3 gate end-to-end with a mock generate_zero_tool model
# ---------------------------------------------------------------------------------------------------


def _g3_data(root: Path) -> Dict[str, Any]:
    r0 = []
    for i in range(20):
        if i % 2 == 0:
            r0.append({"qid": f"r0:{i}", "category": "rel_dist", "question": f"Which is closest? {i}", "options": OPTS,
                       "answer_type": "mcq", "gold": "B"})
        else:
            r0.append({"qid": f"r0:{i}", "category": "abs_dist", "question": f"How far? {i}", "answer_type": "numeric", "gold": "2.0"})
    tw = []
    yaw = ["clockwise", "counterclockwise"]
    for p in range(10):
        ga, gb = ("clockwise", "counterclockwise") if p % 2 == 0 else ("counterclockwise", "clockwise")
        for role, g in (("a", ga), ("b", gb)):
            tw.append({"qid": f"tw:{p}{role}", "category": "motion_yaw", "question": f"Turn? {p}{role}", "answer_type": "label",
                       "label_set": yaw, "gold": g, "twin_pair_id": f"pair{p}", "twin_role": role, "twin_type": "motion_yaw_reversal",
                       "is_ordinary_non_twin": False})
    for j in range(10):
        tw.append({"qid": f"tw:o{j}", "category": "metric_distance", "question": f"Distance {j}?", "answer_type": "numeric",
                   "gold": "1.0", "is_ordinary_non_twin": True})
    return {"r0": write_jsonl(root / "r0_dev.jsonl", r0), "tw": write_jsonl(root / "dev_twins.jsonl", tw), "r0_rows": r0, "tw_rows": tw}


def _perfect(rows):
    out = {}
    for r in rows:
        out[r["qid"]] = r["gold"]
    return out


def _run_g3(tmp_path: Path, answers: Dict[str, Dict[str, str]], baseline: Dict[str, str], extra: Optional[List[str]] = None):
    d = _g3_data(tmp_path / "data")
    b = make_bundle(tmp_path / "b", answers=answers)
    bl = write_jsonl(tmp_path / "b0.jsonl", [{"_header": {"model": "B0"}}] + [{"qid": q, "pred_text": t} for q, t in baseline.items()])
    out = tmp_path / "out"
    argv = ["--bundle-dir", str(b), "--mock-model", MOCK_SPEC, "--r0-dev-jsonl", str(d["r0"]), "--dev-twins-jsonl", str(d["tw"]),
            "--baseline-preds-jsonl", str(bl), "--out-dir", str(out)] + (extra or [])
    rc = G.main(argv)
    return rc, json.loads((out / "g3_gate_receipt.json").read_text()), d, out


def _answers_for(d_r0, d_tw, r0_wrong: int, tw_pairs_wrong: int, ord_wrong: int):
    none = _perfect(d_r0 + d_tw)
    for i in range(r0_wrong):
        q = f"r0:{i}"
        none[q] = "A" if i % 2 == 0 else "9.0"
    for p in range(tw_pairs_wrong):
        none[f"tw:{p}b"] = none[f"tw:{p}a"]  # invariant answer -> pair fails
    for j in range(ord_wrong):
        none[f"tw:o{j}"] = "5.0"
    shuffle = {q: ("C" if q.startswith("r0:") and int(q.split(":")[1]) % 2 == 0 else "clockwise" if q.startswith("tw:") and "o" not in q else "9.0")
               for q in none}
    return {"none": none, "shuffle": shuffle}


def test_g3_gate_pass(tmp_path):
    d = _g3_data(tmp_path / "probe")
    ans = _answers_for(d["r0_rows"], d["tw_rows"], r0_wrong=0, tw_pairs_wrong=1, ord_wrong=0)
    base = dict(ans["none"])
    for i in range(4):  # B0 misses 4/20 R0 items -> +20 pp
        base[f"r0:{i}"] = "A" if i % 2 == 0 else "9.0"
    rc, rec, _, out = _run_g3(tmp_path, ans, base)
    g = rec["gates"]
    assert rc == 0 and rec["overall"] == "PASS", rec
    assert g["r0_dev_delta"]["delta_pp"] == pytest.approx(20.0) and g["r0_dev_delta"]["verdict"] == "PASS"
    assert g["dev_twins"]["both_twins_correct_pct"] == pytest.approx(90.0)
    assert g["dev_twins"]["correct_flip_pct"] == pytest.approx(90.0)
    assert g["dev_twins"]["spurious_invariance_pct"] == pytest.approx(10.0)
    assert g["dev_twins"]["ordinary_drop_pp"] == pytest.approx(0.0)
    assert g["slot_shuffle_drop"]["verdict"] == "PASS" and g["slot_shuffle_drop"]["drop_pp"] > 10.0
    assert g["geometry"]["verdict"] == "SKIPPED"
    assert rec["bundle"]["da3_metric_exported"] is False and rec["eval_state"]["whole_vis_mask_eval"] == 0.0
    assert rec["zero_tool"]["tool_calls"] == 0 and len(rec["bundle_sha256"]) == 64
    hdr, rows = E.read_pred_jsonl(out / "preds_shuffle.jsonl")
    assert hdr["bundle_sha256"] == rec["bundle_sha256"] and {r["slot_intervention_mode"] for r in rows} == {"shuffle"}
    assert len(rows) == 20 + 30  # exact same questions as the clean pass


def test_g3_gate_threshold_fails(tmp_path):
    d = _g3_data(tmp_path / "probe")
    # (a) R0 delta exactly +2.5 pp?  20 items -> +5 pp per item; use 0 vs 0 -> delta 0 -> FAIL
    ans = _answers_for(d["r0_rows"], d["tw_rows"], 0, 0, 0)
    rc, rec, _, _ = _run_g3(tmp_path / "a", ans, dict(ans["none"]))
    assert rc == 1 and rec["gates"]["r0_dev_delta"]["verdict"] == "FAIL" and rec["overall"] == "FAIL"
    assert rec["gates"]["dev_twins"]["verdict"] == "PASS"
    # (b) both_twins 70% (< 80) and ordinary drop 10 pp (> 1)
    ans_b = _answers_for(d["r0_rows"], d["tw_rows"], 0, 3, 1)
    base_b = _answers_for(d["r0_rows"], d["tw_rows"], 4, 0, 0)["none"]
    rc, rec, _, _ = _run_g3(tmp_path / "b", ans_b, base_b)
    tw = rec["gates"]["dev_twins"]
    assert tw["both_twins_correct_pct"] == pytest.approx(70.0) and tw["ordinary_drop_pp"] == pytest.approx(10.0)
    assert tw["verdict"] == "FAIL" and rec["gates"]["r0_dev_delta"]["verdict"] == "PASS"
    # (c) shuffle identical to clean -> 0 pp drop -> FAIL
    ans_c = _answers_for(d["r0_rows"], d["tw_rows"], 0, 0, 0)
    ans_c["shuffle"] = dict(ans_c["none"])
    rc, rec, _, _ = _run_g3(tmp_path / "c", ans_c, base_b)
    assert rec["gates"]["slot_shuffle_drop"]["drop_pp"] == 0.0 and rec["gates"]["slot_shuffle_drop"]["verdict"] == "FAIL"
    # (d) exact-threshold boundary: delta == +3.0 pp passes with a custom 3.0 bar on 5 pp granularity -> use 5.0 bar
    rc, rec, _, _ = _run_g3(tmp_path / "d", ans, _answers_for(d["r0_rows"], d["tw_rows"], 1, 0, 0)["none"],
                            ["--r0-min-delta-pp", "5.0"])
    assert rec["gates"]["r0_dev_delta"]["delta_pp"] == pytest.approx(5.0) and rec["gates"]["r0_dev_delta"]["verdict"] == "PASS"
    # (e) missing baseline -> FAIL closed
    rc, rec, _, _ = _run_g3(tmp_path / "e", ans, {})
    assert rec["gates"]["r0_dev_delta"]["verdict"] == "FAIL" and rec["gates"]["dev_twins"]["verdict"] == "FAIL"


def test_g3_prepare_dev_twins_from_bs4_cache(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    rows = [
        {"row_id": "m_f", "idx": 0, "split": "dev_twins", "head_type": "motion_yaw_2way", "task_family": "motion_yaw_forward",
         "prompt": "Did the camera turn clockwise or counterclockwise?", "canonical_answer": "clockwise", "canonical_scene": "arkitscenes/1",
         "dataset": "arkitscenes", "is_ordinary_non_twin": False},
        {"row_id": "m_r", "idx": 1, "split": "dev_twins", "head_type": "motion_yaw_2way", "task_family": "motion_yaw_reversed",
         "prompt": "Reversed: clockwise or counterclockwise?", "canonical_answer": "counterclockwise", "canonical_scene": "arkitscenes/1",
         "dataset": "arkitscenes", "is_ordinary_non_twin": False},
        {"row_id": "rs", "idx": 2, "split": "dev_twins", "head_type": "rel_size_2way", "task_family": "relative_size_neighbor_guard",
         "prompt": "Between the mug and the whiteboard, identify the larger one.", "canonical_answer": "whiteboard",
         "meta": {"obj_a": "mug", "obj_b": "whiteboard"},
         "canonical_scene": "scannetpp/x", "dataset": "scannetpp", "is_ordinary_non_twin": False},
        {"row_id": "d", "idx": 3, "split": "dev_twins", "head_type": "reg_distance_m", "task_family": "metric_distance",
         "prompt": "How far?", "canonical_answer": "1.98", "canonical_scene": "scannetpp/x", "dataset": "scannetpp", "is_ordinary_non_twin": True},
        {"row_id": "t", "idx": 4, "split": "train", "head_type": "reg_count", "task_family": "count", "prompt": "Count",
         "canonical_answer": "3", "canonical_scene": "scannet/scene0700", "dataset": "scannet", "is_ordinary_non_twin": True},
    ]
    pairs = [{"pair_id": "motyaw_0", "twin_type": "motion_yaw_reversal", "split": "dev_twins", "idx_a": 0, "idx_b": 1}]
    (cache / "dataset_rows.json").write_text(json.dumps(rows))
    (cache / "twin_pairs.json").write_text(json.dumps(pairs))
    info = G.prepare_dev_twins(str(cache), str(tmp_path / "tw.jsonl"))
    assert info["n_items"] == 4 and info["n_pairs"] == 1 and info["n_ordinary"] == 1
    items = {it.qid: it for it in E.load_items(tmp_path / "tw.jsonl")}
    assert items["dev_twins:rs"].label_set == ["mug", "whiteboard"] and "label_set" not in items["dev_twins:rs"].model_input
    assert "gold" not in items["dev_twins:m_f"].model_input and items["dev_twins:m_f"].extra["twin_role"] == "a"


# ---------------------------------------------------------------------------------------------------
# 4. 7-benchmark evaluator: sharding, merge equivalence, fail-closed checks
# ---------------------------------------------------------------------------------------------------


def _bench_root(root: Path) -> Dict[str, str]:
    answers: Dict[str, str] = {}
    cats = ["object_counting", "object_rel_distance", "room_size_estimation"]
    for bm, n in (("vsi5130", 13), ("revsi999", 7), ("resti_clean", 6)):
        rows = []
        for i in range(n):
            cat = cats[i % 3]
            qid = f"{bm}:{i}"
            if cat == "object_rel_distance":
                rows.append({"qid": qid, "benchmark": bm, "category": cat, "question": f"q{i}", "options": OPTS, "answer_type": "mcq",
                             "gold": "C", "scene_id": f"scene{i:04d}"})
                answers[qid] = "C" if i % 2 else "A"
            else:
                rows.append({"qid": qid, "benchmark": bm, "category": cat, "question": f"q{i}", "answer_type": "numeric",
                             "gold": str(2.0 + i), "scene_id": f"scene{i:04d}"})
                answers[qid] = str((2.0 + i) * (1.0 + 0.07 * (i % 5)))
        write_jsonl(root / f"{bm}.jsonl", rows)
    return answers


def _run_7b(tmp_path: Path, bundle: Path, data: Path, out: Path, shard: int, n: int, extra: Optional[List[str]] = None):
    return E.main(["run", "--bundle-dir", str(bundle), "--mock-model", MOCK_SPEC, "--benchmarks", "vsi5130,revsi999,resti_clean",
                   "--data-root", str(data), "--out-dir", str(out), "--shard-idx", str(shard), "--num-shards", str(n),
                   "--allow-count-mismatch", "--lineage-exclusions", str(tmp_path / "lineage.json")] + (extra or []))


def test_7bench_two_shard_merge_equals_one_shard(tmp_path):
    data = tmp_path / "bench"
    answers = _bench_root(data)
    (tmp_path / "lineage.json").write_text(json.dumps({"resti_clean": {"qids": ["resti_clean:5"], "scene_ids": ["scene0004"]}}))
    b = make_bundle(tmp_path, answers={"none": answers})
    assert _run_7b(tmp_path, b, data, tmp_path / "one", 0, 1) == 0
    one = E.main(["--merge-shards", "--out-dir", str(tmp_path / "one"), "--num-shards", "1"])
    assert one == 0
    for s in (0, 1):
        assert _run_7b(tmp_path, b, data, tmp_path / "two", s, 2) == 0
    assert E.main(["merge", "--out-dir", str(tmp_path / "two"), "--num-shards", "2"]) == 0
    m1 = json.loads((tmp_path / "one" / "merged_receipt.json").read_text())
    m2 = json.loads((tmp_path / "two" / "merged_receipt.json").read_text())
    assert m1["tables"] == m2["tables"] and m1["n_items"] == m2["n_items"] == 13 + 7 + 4
    assert m1["bundle_sha256"] == m2["bundle_sha256"] == E.verify_sealed_bundle(b)["bundle_sha256"]
    assert m2["dataset_meta"]["counts"]["resti_clean"]["n_lineage_excluded"] == 2
    p1 = [json.dumps(r, sort_keys=True) for r in E.read_pred_jsonl(tmp_path / "one" / "merged_preds.jsonl")[1]]
    p2 = [json.dumps(r, sort_keys=True) for r in E.read_pred_jsonl(tmp_path / "two" / "merged_preds.jsonl")[1]]
    assert p1 == p2
    t = m2["tables"]["vsi5130"]
    assert t["official_pct"] == t["macro_over_categories_pct"] and set(t["per_category"]) == {
        "object_counting", "object_rel_distance", "room_size_estimation"}
    for s in (0, 1):
        hdr, _ = E.read_pred_jsonl(tmp_path / "two" / f"preds_shard{s:02d}of02.jsonl")
        assert hdr["bundle_sha256"] == m2["bundle_sha256"]
    # Missing shard -> merge fails closed
    (tmp_path / "three").mkdir()
    assert _run_7b(tmp_path, b, data, tmp_path / "three", 0, 2) == 0
    with pytest.raises(ValueError):
        E.main(["merge", "--out-dir", str(tmp_path / "three"), "--num-shards", "2"])


def test_7bench_fail_closed_sha_lineage_and_zero_tool(tmp_path):
    data = tmp_path / "bench"
    answers = _bench_root(data)
    (tmp_path / "lineage.json").write_text(json.dumps({"resti_clean": {"qids": []}}))
    b = make_bundle(tmp_path, answers={"none": answers})
    with pytest.raises(E.BundleVerificationError):
        _run_7b(tmp_path, b, data, tmp_path / "o1", 0, 1, ["--expected-bundle-sha256", "f" * 64])
    with pytest.raises(ValueError, match="lineage"):
        E.main(["run", "--bundle-dir", str(b), "--mock-model", MOCK_SPEC, "--benchmarks", "resti_clean", "--data-root", str(data),
                "--out-dir", str(tmp_path / "o2"), "--allow-count-mismatch"])
    with pytest.raises(ValueError, match="expected"):
        E.main(["run", "--bundle-dir", str(b), "--mock-model", MOCK_SPEC, "--benchmarks", "vsi5130", "--data-root", str(data),
                "--out-dir", str(tmp_path / "o3")])
    bad = dict(answers)
    bad["vsi5130:0"] = "<tool_obs>depth 3.1</tool_obs> 3.1"
    b2 = make_bundle(tmp_path / "toolout", answers={"none": bad})
    with pytest.raises(E.ZeroToolViolation):
        _run_7b(tmp_path, b2, data, tmp_path / "o4", 0, 1)
    b3 = make_bundle(tmp_path / "toolproc", answers={"none": answers}, behavior="subprocess")
    with pytest.raises(E.ZeroToolViolation):
        _run_7b(tmp_path, b3, data, tmp_path / "o5", 0, 1)
    # Different bundle SHA across shards -> merge refuses
    b4 = make_bundle(tmp_path / "other", answers={"none": answers}, gdn_dtype=torch.float32, extra_keys=["x.y"])
    assert _run_7b(tmp_path, b, data, tmp_path / "mix", 0, 2) == 0
    assert _run_7b(tmp_path, b4, data, tmp_path / "mix", 1, 2) == 0
    with pytest.raises(ValueError, match="Inconsistent"):
        E.main(["merge", "--out-dir", str(tmp_path / "mix")])


def test_7bench_prepare_vsibench_style_rows(tmp_path):
    raw = [{"id": 1, "question_type": "object_rel_distance", "question": "Which?", "options": ["A. x", "B. y"], "ground_truth": "B",
            "scene_name": "scene0001"},
           {"id": 2, "question_type": "object_counting", "question": "How many?", "options": None, "ground_truth": "4",
            "scene_name": "scene0002"}]
    (tmp_path / "raw.json").write_text(json.dumps(raw))
    (tmp_path / "ids.txt").write_text("1\n2\n")
    E.main(["prepare", "--benchmark", "vsi5130", "--raw", str(tmp_path / "raw.json"), "--id-filter", str(tmp_path / "ids.txt"),
            "--out", str(tmp_path / "vsi5130.jsonl")])
    items = E.load_items(tmp_path / "vsi5130.jsonl")
    assert [it.answer_type for it in items] == ["mcq", "numeric"]
    assert all("ground_truth" not in it.model_input and "gold" not in it.model_input for it in items)
    assert items[0].gold == "B" and items[1].model_input["scene_id"] == "scene0002"


def test_orchard_eval_launcher_bash_n():
    sh = SPATIAL_V2_DIR / "orchard_eval_qa_launch.sh"
    assert sh.is_file()
    res = subprocess.run(["bash", "-n", str(sh)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    txt = sh.read_text()
    assert "set -euo pipefail" in txt and "CUDA_VISIBLE_DEVICES=\"${i}\"" in txt and "EXPECTED_BUNDLE_SHA256" in txt


# ---------------------------------------------------------------------------------------------------
# Real-schema media resolution + counterfactual transforms (audit P0-2 / P0-3 / P1-1 / P1-4)
# ---------------------------------------------------------------------------------------------------

_DATA2 = Path("/data2/jjyeung/agent_project_data")
REAL_MEDIA_ROOTS = [
    _DATA2,                                                  # vsibench_videos/<dataset>/<scene>.mp4
    _DATA2 / "external_benchmarks/revsi",                    # 32_frame/<scene>.mp4
    _DATA2 / "dsi_mmsi_gt_subsets_20260924/dsi",             # frames/<scene>/
    _DATA2 / "req161_xbench_datasets_20260824",              # DSI-Bench/videos/<aug>/...
    Path("/scratch/jjyeung/stage2_gcs_pack/k1_tree"),        # manifest_train_clean.json + frames/
]
MEDIA_ROOT_STR = ",".join(str(p) for p in REAL_MEDIA_ROOTS)

# Verbatim rows (gold dropped) from the staged stage3_eval_v1/manifests/*.jsonl files.
REAL_ROWS = {
    "vsi5130": {"answer_type": "numeric", "benchmark": "vsi5130", "category": "object_counting", "gold": "2",
                "label_set": None, "media": {"dataset": "scannet"}, "options": None, "qid": "vsi5130:t1",
                "question": "How many chair(s) are in this room?", "scene_id": "scene0025_01"},
    "revsi999": {"answer_type": "numeric", "benchmark": "revsi999", "category": "object_counting_single", "gold": "2",
                 "label_set": None, "media": {"dataset": "ARKitScenes", "num_frames": "32"}, "options": None,
                 "qid": "revsi999:1", "question": "How many trash bin(s) are in the scene?", "scene_id": "41069021"},
    "vsti450": {"answer_type": "mcq", "benchmark": "vsti450", "category": "camera_obj_rel_dist_v1", "gold": "A",
                "label_set": None, "media": {"dataset": "scannet"}, "options": ["A. desk", "B. telephone", "C. table", "D. keyboard"],
                "qid": "vsti450:4489", "question": "Measuring from the closest point of each object, which of these objects "
                "(desk, telephone, table, keyboard) is the closest to the camera in frame 5 of 32?", "scene_id": "scene0025_01"},
    "dev_twins": {"answer_type": "numeric", "benchmark": "dev_twins", "category": "small_object_size_lt30cm", "gold": "3.6",
                  "is_ordinary_non_twin": True, "label_set": None,
                  "media": {"canonical_scene": "scannetpp/07ff1c45bb", "contact_frames_0idx": [0, 5, 10, 15, 20, 25],
                            "dataset": "scannetpp"}, "options": None, "qid": "dev_twins:e05_v2_00019_scannetpp_07ff1c45bb",
                  "question": "In inches, how long is the principal 3D axis of the mug?", "scene_id": "scannetpp/07ff1c45bb"},
}
# DSI clip 103 (SynFMC dynamic) in all four DSI-Bench augmentations; scene_id = sha1(relative_path)[:16].
DSI_103 = {"std": "39df52aefc98ea13", "hflip": "0f2cbf9802c81a00", "reverse": "7af4940440814eaa",
           "reverse_hflip": "444084b5561c1175"}
DSI_Q = ("In this video clip, how is the camera moving relative to its starting orientation?\n"
         "Options: A: Moving forward; B: Moving backward; C: Moving left; D: Moving right")


def _dsi_row(aug: str, scene: Optional[str] = None) -> Dict[str, Any]:
    return {"answer_type": "mcq", "benchmark": "dsi", "category": "Obj:moving cam", "gold": "A", "label_set": None,
            "media": {"dataset": "dsibench"}, "options": None, "qid": f"dsi:{aug}__row_t103", "question": DSI_Q,
            "scene_id": scene or DSI_103[aug]}


def _model_input(row: Dict[str, Any], tmp_path: Path) -> Dict[str, Any]:
    p = write_jsonl(tmp_path / f"{row['benchmark']}_{abs(hash(row['qid']))}.jsonl", [row])
    it = E.load_items(p)[0]
    assert "gold" not in it.model_input and it.model_input["qid"] == row["qid"]
    return it.model_input


def _need(*paths: Path) -> None:
    for p in paths:
        if not p.exists():
            pytest.skip(f"real media not on this node: {p}")


def _tok():
    from spatial_v2.stage2_data import DeterministicTraceTokenizer

    return DeterministicTraceTokenizer(vocab_size=1024)


@pytest.mark.parametrize("bench", ["vsi5130", "revsi999", "vsti450", "dev_twins"])
def test_real_schema_media_resolution(bench, tmp_path):
    from spatial_v2.stage3_data import build_zero_tool_eval_inputs, resolve_eval_media

    _need(*{"vsi5130": [_DATA2 / "vsibench_videos/scannet/scene0025_01.mp4"],
            "vsti450": [_DATA2 / "vsibench_videos/scannet/scene0025_01.mp4"],
            "revsi999": [_DATA2 / "external_benchmarks/revsi/32_frame/41069021.mp4"],
            "dev_twins": [REAL_MEDIA_ROOTS[4] / "manifest_train_clean.json"]}[bench])
    pytest.importorskip("av") if bench != "dev_twins" else None
    mi = _model_input(REAL_ROWS[bench], tmp_path)
    res = resolve_eval_media(mi, MEDIA_ROOT_STR)
    assert res["kind"] == ("frames" if bench == "dev_twins" else "video")
    kw = build_zero_tool_eval_inputs(mi, tokenizer=_tok(), media_root=MEDIA_ROOT_STR, num_views=16, grid_hw=(4, 4), return_meta=True)
    fi = kw["frame_indices"][0].tolist()
    meta = kw["eval_media_meta"]
    assert kw["rgb_qwen"].shape == (1, 16, 3, 64, 64) and kw["rgb_da3"].shape == (1, 16, 3, 56, 56)
    assert len(fi) == 16 and fi == sorted(fi) and max(fi) <= 31 and meta["n_anchor"] == 32
    assert meta["applied_transforms"] == [] and not torch.isnan(kw["rgb_qwen"]).any()
    ts = kw["timestamps"][0]
    assert bool((ts[1:] > ts[:-1]).all())
    if bench != "dev_twins":
        sec = meta["timestamps_sec"]
        assert sec is not None and all(b > a for a, b in zip(sec, sec[1:])) and sec[-1] > 1.0  # real PTS seconds
    if bench == "vsti450":
        assert 4 in fi  # "frame 5 of 32"
    if bench == "dev_twins":
        assert set(REAL_ROWS["dev_twins"]["media"]["contact_frames_0idx"]) <= set(fi)
        assert res["source"].startswith("k1:") and meta["twin_pixel_transform"] is None


def test_real_dsi_counterfactual_clips_are_pretransformed_not_double_applied(tmp_path):
    from spatial_v2.stage3_data import build_zero_tool_eval_inputs

    _need(*[REAL_MEDIA_ROOTS[2] / "frames" / s for s in DSI_103.values()])
    tok = _tok()
    out = {}
    for aug in DSI_103:
        mi = _model_input(_dsi_row(aug), tmp_path)
        kw = build_zero_tool_eval_inputs(mi, tokenizer=tok, media_root=MEDIA_ROOT_STR, num_views=32, grid_hw=(4, 4), return_meta=True)
        meta = kw["eval_media_meta"]
        assert meta["pre_transformed"] and meta["applied_transforms"] == []
        assert meta["baked_transforms"] == ([] if aug == "std" else aug.split("_"))
        assert kw["frame_indices"][0].tolist() == list(range(32))
        out[aug] = kw["rgb_qwen"][0]
    std = out["std"]
    for aug in ("hflip", "reverse", "reverse_hflip"):
        assert not torch.equal(out[aug], std), aug  # strictly non-identical counterfactual inputs
    d = lambda a, b: float((a - b).abs().mean())
    # hflip clip == mirrored std clip (codec noise only): the builder did not flip it a second time
    assert d(out["hflip"], torch.flip(std, dims=[-1])) < 0.5 * d(out["hflip"], std)
    # reverse clip runs backwards: its first frame matches std's last frame better than std's first
    assert d(out["reverse"][0], std[-1]) < d(out["reverse"][0], std[0])
    assert d(out["reverse_hflip"][0], torch.flip(std[-1], dims=[-1])) < d(out["reverse_hflip"][0], std[-1])


def test_dsi_base_clip_with_explicit_transforms_and_provenance_check(tmp_path):
    from spatial_v2.stage3_data import build_zero_tool_eval_inputs

    _need(REAL_MEDIA_ROOTS[2] / "frames" / DSI_103["std"])
    tok = _tok()
    base = _model_input(_dsi_row("std"), tmp_path)
    std = build_zero_tool_eval_inputs(base, tokenizer=tok, media_root=MEDIA_ROOT_STR, num_views=32, grid_hw=(4, 4), return_meta=True)["rgb_qwen"][0]
    # Base (non-pre-transformed) media + explicit transforms: exact frames[::-1] and width-axis flip
    mi = {**base, "eval_transforms": ["reverse", "hflip"], "media": {**base["media"], "pre_transformed": False}}
    kw = build_zero_tool_eval_inputs(mi, tokenizer=tok, media_root=MEDIA_ROOT_STR, num_views=32, grid_hw=(4, 4), return_meta=True)
    assert kw["eval_media_meta"]["applied_transforms"] == ["reverse", "hflip"]
    assert torch.equal(kw["rgb_qwen"][0], torch.flip(std, dims=[0, -1]))
    # A qid aug that disagrees with the resolved clip's aug fails closed
    with pytest.raises(ValueError, match="aug"):
        build_zero_tool_eval_inputs(_model_input(_dsi_row("hflip", scene=DSI_103["std"]), tmp_path), tokenizer=tok,
                                    media_root=MEDIA_ROOT_STR, num_views=4, grid_hw=(4, 4), return_meta=True)


def test_real_dsi_scene_map_covers_staged_dsi_and_resolves_bench_videos(tmp_path):
    from spatial_v2.stage3_data import _dsi_scene_map, resolve_eval_media

    m = _dsi_scene_map()
    assert len(m) >= 919 and all(v.split("/", 1)[0] in ("std", "reverse", "hflip", "reverse_hflip") for v in m.values())
    vids = REAL_MEDIA_ROOTS[3] / "DSI-Bench" / "videos"
    _need(vids)
    row = _dsi_row("reverse", scene="cbb290a195c4a748")  # dsi:reverse__row_000490 scene, not in dsi_frames.tar
    res = resolve_eval_media(_model_input(row, tmp_path), MEDIA_ROOT_STR)
    assert res["kind"] == "video" and res["dsi_relpath"].startswith("reverse/") and res["pre_transformed"]


def test_media_preflight_and_adapter_forward_real_builder(tmp_path):
    from spatial_v2.stage3_data import EvalMediaNotFound, resolve_eval_media

    frames = tmp_path / "media" / "frames" / "abcdef0123456789"
    frames.mkdir(parents=True)
    from PIL import Image

    for i in range(40):
        Image.fromarray(np.full((16, 20, 3), i * 6, dtype=np.uint8)).save(frames / f"abcdef0123456789_{i:06d}.png")
    ok = _dsi_row("std", scene="abcdef0123456789")
    missing = _dsi_row("hflip", scene="ffffffffffffffff")
    items = E.load_items(write_jsonl(tmp_path / "dsi.jsonl", [ok, missing]))
    with pytest.raises(FileNotFoundError, match="lack staged media"):
        E.preflight_media(items, str(tmp_path / "media"))
    with pytest.raises(EvalMediaNotFound):
        resolve_eval_media(items[1].model_input, str(tmp_path / "media"))
    assert E.preflight_media(items[:1], str(tmp_path / "media"))["kinds"] == {"dsi:frames": 1}

    seen: Dict[str, Any] = {}

    class _M:
        is_mock, training, tiny = True, False, True

        def generate_zero_tool(self, rgb_da3, rgb_qwen, input_ids, attention_mask=None, *, max_new_tokens=32,
                               temperature=0.0, slot_intervention_mode="none", frame_indices=None, timestamps=None,
                               view_mask=None, tokenizer=None, eos_token_id=None, pad_token_id=None, slot_shuffle_seed=None):
            seen.update(n=int(rgb_qwen.shape[1]), fi=frame_indices[0].tolist())
            return {"texts": ["A"], "prefill_ms": 1.0, "decode_ms": 1.0}

    from spatial_v2.stage3_data import build_zero_tool_eval_inputs

    ad = E.ZeroToolAdapter(_M(), tokenizer=_tok(), input_builder=build_zero_tool_eval_inputs,
                           media_root=str(tmp_path / "media"), builder_kwargs={"num_views": 8})
    rows = E.evaluate_items(ad, items[:1])
    assert seen["n"] == 8 and max(seen["fi"]) <= 31 and rows[0]["score"] == 1.0
    assert rows[0]["media_kind"] == "frames" and rows[0]["applied_transforms"] == []


_EGO_ASSETS = Path("/scratch/jjyeung/stage3_eval_assets")


def _egoexo_row(take: str = "minnesota_rockclimbing_022_10") -> Dict[str, Any]:
    """Real `egoexo4d_2ab` row schema (first row of the staged JSONL): 5 synced cameras x 6 times."""
    cams = ["aria03", "cam01", "cam02", "cam03", "cam04"]
    idx_t = [(1746, 58.2), (2094, 69.8), (2442, 81.4), (2790, 93.0), (3138, 104.6), (3486, 116.2)]
    return {"answer_type": "mcq", "benchmark": "egoexo4d_2ab", "category": "2A-4", "gold": "A", "label_set": None,
            "media": {"cameras": ["aria03", "cam01", "cam04", "cam02", "cam03"], "dataset": "egoexo4d",
                      "frame_name_fmt": "{camera_id}/f{frame_idx:06d}.jpg",
                      "frames": [[c, i, t] for c in cams for i, t in idx_t], "frames_dir": f"frames/{take}",
                      "suite": "2A", "take_name": take, "video_until_s": 116.2},
            "options": ["A. front-left", "B. front-right", "C. rear-left", "D. rear-right"],
            "qid": "egoexo4d_2ab:t2a_01ce2f684047", "question": "Facing as the wearer faces at 01:56.2, in which "
            "horizontal direction is static camera cam04?", "scene_id": "a9898443-2f7f-45f6-ab60-7b1831b71dcf"}


def test_egoexo4d_2ab_frame_list_resolves_under_media_root(tmp_path):
    from PIL import Image

    from spatial_v2.stage3_data import EvalMediaNotFound, build_zero_tool_eval_inputs, resolve_eval_media

    row = _egoexo_row()
    root = tmp_path / "media"
    for c, i, _ in row["media"]["frames"]:
        fp = root / row["media"]["frames_dir"] / c / f"f{i:06d}.jpg"
        fp.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(np.full((12, 20, 3), i % 251, dtype=np.uint8)).save(fp)
    mi = _model_input(row, tmp_path)
    res = resolve_eval_media(mi, f"{tmp_path / 'other_root'},{root}")
    assert res["kind"] == "frames" and len(res["paths"]) == 30 and res["source"].startswith("frame_list:")
    assert res["paths"][0] == str(root / "frames/minnesota_rockclimbing_022_10/aria03/f001746.jpg")
    assert res["paths"][-1].endswith("/cam04/f003486.jpg") and res["timestamps"][:2] == [58.2, 69.8]
    assert res["timestamps_are_sec"] and res["frame_cameras"][6] == "cam01" and not res["pre_transformed"]
    assert E.preflight_media(E.load_items(write_jsonl(tmp_path / "ego.jsonl", [row])), str(root))["kinds"] == {
        "egoexo4d_2ab:frames": 1}
    kw = build_zero_tool_eval_inputs(mi, tokenizer=_tok(), media_root=str(root), num_views=16, grid_hw=(4, 4),
                                     return_meta=True)
    assert kw["rgb_qwen"].shape == (1, 16, 3, 64, 64) and max(kw["frame_indices"][0].tolist()) < 30
    # One missing listed frame fails closed (never a partial or text-only item).
    (root / row["media"]["frames_dir"] / "cam02" / "f002442.jpg").rename(tmp_path / "moved.jpg")
    with pytest.raises(EvalMediaNotFound, match="1/30 listed frames missing"):
        resolve_eval_media(mi, str(root))
    with pytest.raises(EvalMediaNotFound, match="Listed frames missing"):
        resolve_eval_media(mi, str(tmp_path / "empty"))


def test_egoexo4d_2ab_causal_exo_refs_survive_anchor_and_view_subsampling(tmp_path):
    """`2B-4` causal items: 73 dense Aria frames + 2 exo refs; both refs stay in the 32 anchors and the 16 views."""
    from PIL import Image

    from spatial_v2.stage3_data import build_zero_tool_eval_inputs, resolve_eval_media

    take = "synthetic_causal_take"
    frames = [["aria02", 30 * t, float(t)] for t in range(73)] + [["cam02", 1260, 42.0], ["cam05", 1260, 42.0]]
    row = {**_egoexo_row(take), "qid": "egoexo4d_2ab:t2b_synthetic", "category": "2B-4"}
    row["media"] = {**row["media"], "frames": frames, "cameras": ["aria02", "cam02", "cam05"],
                    "frame_packet": {"mode": "causal_video", "streams": ["aria02"], "uniform_frames": 32,
                                     "exo_refs": [{"stream": "cam05", "time_s": 42.0}, {"stream": "cam02", "time_s": 42.0}]}}
    root = tmp_path / "media"
    for c, i, _ in frames:
        fp = root / f"frames/{take}" / c / f"f{i:06d}.jpg"
        fp.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(np.full((12, 20, 3), i % 251, dtype=np.uint8)).save(fp)
    mi = _model_input(row, tmp_path)
    res = resolve_eval_media(mi, str(root))
    assert len(res["paths"]) == 75 and res["pinned_indices"] == [73, 74]
    kw = build_zero_tool_eval_inputs(mi, tokenizer=_tok(), media_root=str(root), num_views=16, grid_hw=(4, 4),
                                     return_meta=True)
    fi = kw["frame_indices"][0].tolist()
    assert kw["eval_media_meta"]["n_anchor"] == 32 and {30, 31} <= set(fi) and len(fi) == 16 and fi == sorted(fi)


def test_egoexo4d_2ab_all_staged_items_match_frames_tar_listing():
    import tarfile

    from spatial_v2.stage3_data import _frame_list_rels

    jl, tar = _EGO_ASSETS / "egoexo4d_2ab.jsonl", _EGO_ASSETS / "egoexo4d_2ab_frames.tar"
    _need(jl, tar)
    with tarfile.open(tar) as tf:
        names = {n.lstrip("./") for n in tf.getnames()}
    items = E.load_items(jl)
    assert len(items) == 205
    n_frames = 0
    for it in items:
        media = it.model_input["media"]
        rels, times, cams = _frame_list_rels(media)
        missing = [r for r in rels if f"{media['frames_dir'].strip('/')}/{r}" not in names]
        assert not missing, (it.qid, missing[:3])
        assert times is not None and len(times) == len(rels) and None not in cams
        n_frames += len(rels)
    assert n_frames > 0


def test_load_eval_tokenizer_fails_closed(tmp_path):
    with pytest.raises(E.BundleVerificationError, match="tokenizer"):
        E.load_eval_tokenizer(tmp_path / "bundle_without_tokenizer")


def test_g3_geometry_flags_forwarded_and_lineage(tmp_path):
    ns = G.build_parser().parse_args(["gate", "--bundle-dir", str(tmp_path), "--r0-dev-jsonl", "a", "--dev-twins-jsonl", "b",
                                      "--out-dir", str(tmp_path), "--k1-manifest", str(tmp_path), "--hab-npz", str(tmp_path)])
    assert G.geometry_path_args(ns) == ["--manifest", str(tmp_path), "--habitat-npz", str(tmp_path)]
    ns2 = G.build_parser().parse_args(["gate", "--bundle-dir", str(tmp_path), "--r0-dev-jsonl", "a", "--dev-twins-jsonl", "b",
                                       "--out-dir", str(tmp_path)])
    assert G.gate_geometry(ns2, tmp_path, G.DEFAULT_THRESHOLDS)["verdict"] == "FAIL"  # no silent Trinity defaults
    (tmp_path / "manifest.json").write_text(json.dumps({"stage": "stage3_qa_sft", "stage3_eval_exclusions": {
        "exclude_scenes": ["scannetpp/07ff1c45bb"], "dropped_captures": ["scannetpp/07ff1c45bb"], "dropped_qa_rows": 1}}))
    it = E.load_items(write_jsonl(tmp_path / "tw.jsonl", [REAL_ROWS["dev_twins"]]))
    lin = G.dev_twins_lineage(ns2, it)
    assert lin["stage3_excluded_dev_twins_from_qa_and_k1_replay"] is True
    assert lin["parent_stage2_trained_geometry_on_dev_twins_rooms"] is True and lin["heldout_scope"].startswith("qa_only")


def test_orchard_launchers_bash_n_and_audit_defaults():
    for name in ("orchard_stage3_launch.sh", "orchard_eval_qa_launch.sh"):
        res = subprocess.run(["bash", "-n", str(SPATIAL_V2_DIR / name)], capture_output=True, text=True)
        assert res.returncode == 0, (name, res.stderr)
    s3 = (SPATIAL_V2_DIR / "orchard_stage3_launch.sh").read_text()
    assert "#SBATCH --mem=512G" in s3 and 'SEQ_LEN="${SEQ_LEN:-192}"' in s3 and 'EXPECT_E05_ROWS="${EXPECT_E05_ROWS:-4641}"' in s3
    assert "spatial_v2/${RUN_ID}" in s3 and "ALLOW_UNPINNED_PARENT" in s3 and "--exclude-scenes-file" in s3
    assert "MALLOC_ARENA_MAX" in s3 and "PYTHONUNBUFFERED=1" in s3
    ev = (SPATIAL_V2_DIR / "orchard_eval_qa_launch.sh").read_text()
    assert "#SBATCH --mem=512G" in ev and 'MIN_FREE_TMP_GIB="${MIN_FREE_TMP_GIB:-300}"' in ev
    assert 'BENCHMARKS="${BENCHMARKS:-vsi5130,revsi999,vsti450,dsi}"' in ev and "spatial_v2_code_s3_v11.tar.zst" in ev
    assert "stage3_eval_v1/manifests" in ev and "stage3_eval_v1/media" in ev and "da3_deps.tar.zst" in ev
    for t in ("dsi_frames.tar", "revsi_32frame.tar", "sti_bench_videos.tar", "vsibench_videos.tar"):
        assert t in ev
    assert "import torch, transformers, addict, depth_anything_3" in ev and "MALLOC_ARENA_MAX" in ev
    assert (SPATIAL_V2_DIR / "manifests" / "dsi_scene_to_relpath.json").is_file()


def test_g3_zero_intervention_report_and_lineage_in_receipt(tmp_path):
    d = _g3_data(tmp_path / "probe")
    ans = _answers_for(d["r0_rows"], d["tw_rows"], r0_wrong=0, tw_pairs_wrong=0, ord_wrong=0)
    ans["zero"] = {q: "9.0" for q in ans["none"]}
    rc, rec, _, out = _run_g3(tmp_path, ans, dict(ans["none"]), extra=["--report-zero-drop"])
    z = rec["reports"]["slot_zero_drop"]
    assert "verdict" not in z and z["n"] == 50 and z["drop_pp"] > 10.0
    assert (out / "preds_zero.jsonl").is_file() and set(rec["gates"]) == {"r0_dev_delta", "dev_twins", "slot_shuffle_drop", "geometry"}
    lin = rec["dev_twins_lineage"]
    assert lin["parent_stage2_trained_geometry_on_dev_twins_rooms"] is True
    assert lin["stage3_excluded_dev_twins_from_qa_and_k1_replay"] is False  # mock bundle has no Stage-3 manifest


class _DecodeTok:
    """Stand-in for the bundle tokenizer: `DeterministicTraceTokenizer` plus a fixed `decode`."""

    def __new__(cls):
        from spatial_v2.stage2_data import DeterministicTraceTokenizer

        class _T(DeterministicTraceTokenizer):
            def decode(self, ids, skip_special_tokens=True, **_kw):
                return "A"

        return _T(vocab_size=1024)


def test_real_stage3_bundle_load_adapter_bf16_and_one_item(tmp_path, monkeypatch):
    """Real tiny Stage-3 bundle (AuxSlotReadout) through the real `load_adapter` (no `--mock-model`) in bf16."""
    from PIL import Image

    from spatial_v2.config import SpatialV2UnifiedConfig
    from spatial_v2.stage2_model import SpatialV2Stage2Model
    from spatial_v2.train_stage2 import export_consolidated_bundle

    torch.manual_seed(7)
    cfg = SpatialV2UnifiedConfig.spatial_v2_v1(vla_head_mode="none", tiny=True, use_aux_slot_readout=True)
    m = SpatialV2Stage2Model.from_unified_config(cfg, gradient_checkpointing=False, freeze_qwen_vision=True)
    bundle = tmp_path / "bundle"
    export_consolidated_bundle(bundle_dir=bundle, model=m)
    del m
    info = E.verify_sealed_bundle(bundle)
    assert info["da3_metric_exported"] is False

    scene = "abcdef0123456789"
    frames = tmp_path / "media" / "frames" / scene
    frames.mkdir(parents=True)
    for i in range(40):
        Image.fromarray(np.full((64, 96, 3), (i * 6) % 255, dtype=np.uint8)).save(frames / f"{scene}_{i:06d}.png")
    data = tmp_path / "bench7"
    write_jsonl(data / "dsi.jsonl", [_dsi_row("std", scene=scene)])
    monkeypatch.setattr(E, "load_eval_tokenizer", lambda *a, **k: _DecodeTok())

    args = E.build_parser().parse_args([
        "run", "--bundle-dir", str(bundle), "--benchmarks", "dsi", "--data-root", str(data),
        "--media-root", str(tmp_path / "media"), "--num-views", "4", "--out-dir", str(tmp_path / "out"),
        "--shard-idx", "0", "--num-shards", "1", "--device", "cpu", "--dtype", "bf16", "--max-new-tokens", "2",
        "--input-builder", "spatial_v2.stage3_data:build_zero_tool_eval_inputs", "--allow-count-mismatch",
    ])
    adapter = E.load_adapter(args, info)
    assert not adapter.is_mock and adapter.model.aux_slot_readout is not None
    cnt, names = adapter.model.verify_fp32_deltanet(expected_count=None)
    assert cnt == len(names) == 72  # second value is the protected-name list, never a violation list
    assert all(p.dtype == torch.bfloat16 for p in adapter.model.aux_slot_readout.parameters())
    items = E.load_items(data / "dsi.jsonl")
    rows = E.evaluate_items(adapter, items)
    assert len(rows) == 1 and rows[0]["pred_text"] == "A" and rows[0]["score"] == 1.0

    rec = E.cmd_run(args)  # full CLI path: verify -> collect -> preflight -> load_adapter -> eval -> receipt
    assert rec["model_source"] == "bundle" and rec["n_shard_items"] == 1


def _call_from_fake_triton(argv: List[str]) -> None:
    """Run `subprocess.Popen(argv)` from a frame whose filename contains `/triton/`."""
    code = compile("import subprocess\np = subprocess.Popen(argv, stdout=subprocess.PIPE)\np.communicate()\n",
                   "/site-packages/triton/runtime/build.py", "exec")
    exec(code, {"argv": argv})


def test_guard_allows_triton_toolchain_subprocess():
    with E.NoExternalCallsGuard() as guard:
        _call_from_fake_triton(["gcc", "--version"])
    assert len(guard.toolchain_calls) == 1 and "gcc" in guard.toolchain_calls[0]
    assert guard.tool_calls == [] and guard.violations == []
    # A non-toolchain binary is still blocked even from a triton frame.
    with E.NoExternalCallsGuard() as guard2:
        with pytest.raises(E.ZeroToolViolation):
            _call_from_fake_triton(["bash", "-c", "echo hi"])
    assert guard2.toolchain_calls == [] and len(guard2.violations) == 1


@pytest.mark.parametrize("argv", [["ptxas", "--version"], ["gcc", "--version"], ["bash", "-c", "echo hi"]])
def test_guard_blocks_non_triton_subprocess(argv):
    with E.NoExternalCallsGuard() as guard:
        with pytest.raises(E.ZeroToolViolation):
            subprocess.Popen(argv)
    assert guard.toolchain_calls == [] and len(guard.violations) == 1


# ---------------------------------------------------------------------------------------------------
# dev_twins benchmark + HF-baseline (B0) adapter on the shared media / views / prompt / guard / scorer
# ---------------------------------------------------------------------------------------------------

DEV_TWINS_JSONL = _EGO_ASSETS / "dev_twins.jsonl"
K1_TREE = REAL_MEDIA_ROOTS[4]


def test_dev_twins_registered_all_rows_load_and_resolve(tmp_path):
    assert E.BENCHMARKS["dev_twins"]["expected_count"] == 1081 and "dev_twins" in E.ALL_BENCHMARKS
    _need(DEV_TWINS_JSONL)
    args = E.build_parser().parse_args(["run", "--hf-baseline-dir", str(tmp_path), "--benchmarks", "dev_twins",
                                        "--data-root", str(_EGO_ASSETS), "--out-dir", str(tmp_path / "o")])
    items, meta = E.collect_items(args)  # fails closed unless exactly 1,081 rows
    assert len(items) == 1081 and meta["counts"]["dev_twins"]["n_eval"] == 1081
    assert all("gold" not in it.model_input and "label_set" not in it.model_input for it in items)
    assert {it.answer_type for it in items} == {"numeric", "label"}
    assert all(it.label_set for it in items if it.answer_type == "label")
    twins = [it for it in items if it.extra.get("twin_pair_id")]
    assert twins and all(it.extra.get("twin_role") in ("a", "b") for it in twins)
    _need(K1_TREE / "manifest_train_clean.json")
    from spatial_v2.stage3_data import select_zero_tool_eval_views

    pf = E.preflight_media(items, str(K1_TREE))  # every row resolves to its K1 32-anchor capture
    assert pf == {"n_items": 1081, "kinds": {"dev_twins:frames": 1081}}
    for it in items[:3]:
        v = select_zero_tool_eval_views(dict(it.model_input), str(K1_TREE), num_views=16)
        assert v["res"]["source"].startswith("k1:") and v["n_anchor"] == 32 and len(v["sel"]) == 16
        assert set(it.model_input["media"]["contact_frames_0idx"]) <= set(v["sel"]) and v["applied"] == []
        assert v["prompt"].startswith("Frame indices (1-indexed): [") and it.model_input["question"] in v["prompt"]


def _frames_media(root: Path, scenes: List[str], n: int = 40, hw: tuple = (48, 64)) -> Path:
    from PIL import Image

    rng = np.random.default_rng(3)
    for sc in scenes:
        d = root / "frames" / sc
        d.mkdir(parents=True, exist_ok=True)
        for i in range(n):
            Image.fromarray(rng.integers(0, 255, (*hw, 3), dtype=np.uint8)).save(d / f"{sc}_{i:06d}.png")
    return root


def _hf_bench(tmp_path: Path) -> Dict[str, Any]:
    """6 DSI-style items on synthetic frame dirs: 4 MCQ + 2 numeric, with known stub answers."""
    scenes = [f"{i:016x}" for i in range(1, 7)]
    media = _frames_media(tmp_path / "media", scenes)
    rows, answers = [], {}
    for i, sc in enumerate(scenes):
        q = f"Question number {i}: how is the camera moving?"
        if i < 4:
            rows.append({"qid": f"dsi:std__row_h{i}", "benchmark": "dsi", "category": f"cat{i % 2}", "question": q,
                         "options": ["A. forward", "B. backward", "C. left", "D. right"], "answer_type": "mcq",
                         "gold": "B", "scene_id": sc, "media": {"dataset": "dsibench"}})
            answers[q] = "B" if i % 2 == 0 else "The answer is (C)"
        else:
            rows.append({"qid": f"dsi:std__row_h{i}", "benchmark": "dsi", "category": "dist", "question": q,
                         "answer_type": "numeric", "gold": "2.0", "scene_id": sc, "media": {"dataset": "dsibench"}})
            answers[q] = "2.1" if i == 4 else "<answer>3.5</answer>"
    write_jsonl(tmp_path / "bench" / "dsi.jsonl", rows)
    return {"media": media, "answers": answers, "rows": rows}


def _stub_hf_dir(root: Path) -> Path:
    d = root / "models--Org--StubVLM" / "snapshots" / "0123abcd"
    d.mkdir(parents=True)
    (d / "config.json").write_text(json.dumps({"architectures": ["StubVLM"], "model_type": "stub"}))
    (d / "tokenizer.json").write_text("{}")
    save_file({"w": torch.zeros(2)}, str(d / "model.safetensors"))
    return d


class _StubTok:
    def __init__(self, table: List[str]) -> None:
        self.table = table

    def decode(self, ids, skip_special_tokens=True):
        return "".join(self.table[int(i) - 1000] for i in ids)

    def convert_tokens_to_ids(self, t):
        return 7


class _StubProcessor:
    """Records every rendered chat; emits one id per item that `_StubHFModel` echoes into the answer slot."""

    def __init__(self, answers: Dict[str, str]) -> None:
        self.answers = answers
        self.questions = list(answers)
        self.tokenizer = _StubTok([answers[q] for q in self.questions])
        self.rendered: List[str] = []
        self.n_images: List[int] = []

    def apply_chat_template(self, msgs, tokenize=False, add_generation_prompt=True, enable_thinking=True):
        c = msgs[0]["content"]
        txt = "<|im_start|>user\n" + "".join("<|image_pad|>" for x in c if x["type"] == "image")
        txt += [x["text"] for x in c if x["type"] == "text"][0] + "<|im_end|>\n<|im_start|>assistant\n"
        return txt + ("<think>\n\n</think>\n\n" if enable_thinking is False else "<think>\n")

    def __call__(self, text, images, return_tensors="pt", return_mm_token_type_ids=False):
        t = text[0]
        self.rendered.append(t)
        self.n_images.append(len(images))
        qi = [i for i, q in enumerate(self.questions) if q in t]
        assert len(qi) == 1
        ids = torch.tensor([[5, 7, 7, 9, 2000 + qi[0]]])
        out = {"input_ids": ids, "attention_mask": torch.ones_like(ids),
               "pixel_values": torch.stack([torch.from_numpy(np.asarray(im, dtype=np.float32)) for im in images])}
        if return_mm_token_type_ids:
            out["mm_token_type_ids"] = (ids == 7).long()
        return out


class _StubHFModel:
    training = False
    dtype = torch.float32

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    def generate(self, input_ids, attention_mask=None, pixel_values=None, mm_token_type_ids=None, do_sample=True,
                 num_beams=1, max_new_tokens=0, **_):
        assert do_sample is False and num_beams == 1 and mm_token_type_ids is not None
        self.calls.append({"n_img": int(pixel_values.shape[0]), "max_new_tokens": max_new_tokens})
        _call_from_fake_triton(["gcc", "--version"])  # an allowlisted Triton toolchain spawn, logged per item
        ans = torch.tensor([[1000 + int(input_ids[0, -1]) - 2000]])
        return torch.cat([input_ids, ans], dim=1)


def _hf_run(tmp_path, hf_dir, data, media, out, shard, n, extra=None):
    return E.main(["run", "--hf-baseline-dir", str(hf_dir), "--benchmarks", "dsi", "--data-root", str(data),
                   "--media-root", str(media), "--out-dir", str(out), "--shard-idx", str(shard), "--num-shards", str(n),
                   "--num-views", "8", "--device", "cpu", "--dtype", "fp32", "--allow-count-mismatch"] + (extra or []))


def test_hf_baseline_adapter_stub_run_merge_receipts_and_fail_closed(tmp_path, monkeypatch):
    b = _hf_bench(tmp_path)
    hf_dir = _stub_hf_dir(tmp_path / "hub")
    procs: List[_StubProcessor] = []

    def _fake_load(d, dtype, device, impl="auto"):
        procs.append(_StubProcessor(b["answers"]))
        return _StubHFModel(), procs[-1]

    monkeypatch.setattr(E, "load_hf_baseline", _fake_load)
    data = tmp_path / "bench"
    assert _hf_run(tmp_path, hf_dir, data, b["media"], tmp_path / "one", 0, 1) == 0
    assert E.main(["merge", "--out-dir", str(tmp_path / "one"), "--num-shards", "1", "--hf-baseline-dir", str(hf_dir)]) == 0
    for s in (0, 1):
        assert _hf_run(tmp_path, hf_dir, data, b["media"], tmp_path / "two", s, 2) == 0
    assert E.main(["merge", "--out-dir", str(tmp_path / "two"), "--num-shards", "2"]) == 0
    m1 = json.loads((tmp_path / "one" / "merged_receipt.json").read_text())
    m2 = json.loads((tmp_path / "two" / "merged_receipt.json").read_text())
    ident = E.describe_hf_baseline(hf_dir)
    for m in (m1, m2):
        assert m["model_source"] == "hf_baseline" and m["bundle_sha256"] is None
        assert m["model_identity_sha256"] == ident["hf_baseline_identity_sha256"]
        assert m["hf_model_id"] == "Org/StubVLM" and m["bundle"]["hf_revision"] == "0123abcd"
        assert m["hf_baseline_dir"] == str(hf_dir) and m["hf_baseline_config_sha256"] == ident["hf_baseline_config_sha256"]
        assert m["zero_tool"] == {"tool_calls": 0, "tool_markers_found": 0, "toolchain_calls_count": 6, "toolchain_binaries": ["gcc"]}
        assert m["hf_generation"]["think_mode"] == "nothink" and m["hf_generation"]["images_per_item"] == 8
        assert m["hf_generation"]["do_sample"] is False and m["hf_generation"]["dtype"] == "fp32"
    assert m1["tables"] == m2["tables"] and m1["n_items"] == m2["n_items"] == 6
    # Exact scores: MCQ 2/4 correct (macro over cat0 100%, cat1 0%), numeric MRA(2.1|2.0)=0.9, MRA(3.5|2.0)=0.0
    t = m1["tables"]["dsi"]
    assert t["per_category"]["cat0"]["score_pct"] == 100.0 and t["per_category"]["cat1"]["score_pct"] == 0.0
    assert t["per_category"]["dist"]["score_pct"] == round(100.0 * (_lab_mra(2.1, 2.0) + 0.0) / 2, 4)
    _, rows = E.read_pred_jsonl(tmp_path / "one" / "merged_preds.jsonl")
    gold = {r["qid"]: r for r in b["rows"]}
    for r in rows:
        g = gold[r["qid"]]
        assert r["tool_calls"] == 0 and r["media_kind"] == "frames"
        assert r["score"] == E.score_prediction(g["answer_type"], r["pred_text"], g["gold"], g.get("options"))[0]
    shard_rec = json.loads((tmp_path / "two" / "receipt_shard01of02.json").read_text())
    assert shard_rec["zero_tool"]["toolchain_calls_count"] == 3 and shard_rec["model_source"] == "hf_baseline"
    # The rendered prompt is the bundle builder's prompt text; 8 images per item, all calls greedy.
    from spatial_v2.stage3_data import build_zero_tool_eval_inputs, select_zero_tool_eval_views

    it = E.load_items(data / "dsi.jsonl")[0]
    v = select_zero_tool_eval_views(dict(it.model_input), str(b["media"]), num_views=8)
    rendered = [t for t in procs[0].rendered if it.model_input["question"] in t]
    assert len(rendered) == 1 and v["prompt"] in rendered[0] and rendered[0].endswith("<think>\n\n</think>\n\n")
    assert rendered[0].count("<|image_pad|>") == 8 and set(procs[0].n_images) == {8}
    kw = build_zero_tool_eval_inputs(dict(it.model_input), tokenizer=_tok(), media_root=str(b["media"]), num_views=8,
                                     return_meta=True)
    assert kw["frame_indices"][0].tolist() == v["sel"]

    # Fail closed: an HF-baseline dir never passes as a sealed bundle, mixed shards refuse, identity must match.
    with pytest.raises(ValueError, match="not a sealed bundle"):
        E.main(["merge", "--out-dir", str(tmp_path / "one"), "--expected-bundle-sha256", "a" * 64])
    with pytest.raises(E.BundleVerificationError, match="identity mismatch"):
        E.main(["merge", "--out-dir", str(tmp_path / "one"), "--expected-hf-baseline-id", "f" * 64])
    with pytest.raises(E.BundleVerificationError, match="identity mismatch"):
        E.main(["merge", "--out-dir", str(tmp_path / "one"), "--expected-hf-baseline-id", "Org/Other"])
    assert E.main(["merge", "--out-dir", str(tmp_path / "one"), "--expected-hf-baseline-id", "Org/StubVLM@0123abcd"]) == 0
    with pytest.raises(E.BundleVerificationError, match="identity mismatch"):
        _hf_run(tmp_path, hf_dir, data, b["media"], tmp_path / "bad", 0, 1, ["--expected-hf-baseline-id", "e" * 64])
    with pytest.raises(ValueError, match="exclusive"):
        _hf_run(tmp_path, hf_dir, data, b["media"], tmp_path / "bad", 0, 1, ["--expected-bundle-sha256", "a" * 64])
    with pytest.raises(SystemExit):
        _hf_run(tmp_path, hf_dir, data, b["media"], tmp_path / "bad", 0, 1, ["--bundle-dir", str(tmp_path)])
    bundle = make_bundle(tmp_path / "sealed", answers={"none": {}})
    assert E.main(["run", "--bundle-dir", str(bundle), "--mock-model", MOCK_SPEC, "--benchmarks", "dsi", "--data-root",
                   str(data), "--out-dir", str(tmp_path / "mix"), "--shard-idx", "0", "--num-shards", "2",
                   "--allow-count-mismatch"]) == 0
    assert _hf_run(tmp_path, hf_dir, data, b["media"], tmp_path / "mix", 1, 2) == 0
    with pytest.raises(ValueError, match="Inconsistent"):
        E.main(["merge", "--out-dir", str(tmp_path / "mix")])
    # Sealed-bundle shards refuse HF identity checks; the sealed-bundle receipt now logs toolchain calls too.
    (tmp_path / "mix" / "receipt_shard01of02.json").rename(tmp_path / "mix_hf_receipt.json")
    rec0 = json.loads((tmp_path / "mix" / "receipt_shard00of02.json").read_text())
    assert rec0["model_source"] == "mock" and rec0["zero_tool"]["toolchain_calls_count"] == 0
    assert rec0["model_identity_sha256"] == rec0["bundle_sha256"] == E.verify_sealed_bundle(bundle)["bundle_sha256"]
    with pytest.raises(ValueError, match="HF-baseline identity checks"):
        E.main(["merge", "--out-dir", str(tmp_path / "mix"), "--num-shards", "2", "--expected-hf-baseline-id", "a" * 64])


def test_hf_baseline_think_modes_and_tool_marker_output(tmp_path, monkeypatch):
    b = _hf_bench(tmp_path)
    proc = _StubProcessor(b["answers"])
    info = E.describe_hf_baseline(_stub_hf_dir(tmp_path / "hub"))
    ad = E.HFBaselineAdapter(_StubHFModel(), proc, info, media_root=str(b["media"]), builder_kwargs={"num_views": 4},
                             think_mode="strip")
    it = E.load_items(tmp_path / "bench" / "dsi.jsonl")[0]
    assert ad.generate(it.model_input).text == "B"
    assert ad.last_rendered_text.endswith("<|im_start|>assistant\n")  # bundle training prefix (think stub stripped)
    assert ad.last_media_meta["frame_indices"] == [0, 10, 21, 31] and len(ad.toolchain_binaries) == 1
    with pytest.raises(ValueError):
        ad.generate(it.model_input, slot_intervention_mode="shuffle")
    proc.answers[it.model_input["question"]] = "<tool_call>depth()</tool_call>"
    proc.tokenizer.table[0] = "<tool_call>depth()</tool_call>"
    with pytest.raises(E.ZeroToolViolation):
        ad.generate(it.model_input)
    with pytest.raises(ValueError):
        E.HFBaselineAdapter(_StubHFModel(), proc, info, think_mode="think")


def test_hf_view_images_match_bundle_rgb_qwen_with_transforms(tmp_path):
    from spatial_v2.data_k1_local import QWEN_MEAN, QWEN_STD
    from spatial_v2.stage3_data import build_zero_tool_eval_inputs, load_selected_view_images, select_zero_tool_eval_views

    _frames_media(tmp_path / "media", ["00000000000000aa"], n=40, hw=(37, 53))
    mi = {"qid": "dsi:std__row_x", "benchmark": "dsi", "question": "Where is the chair in frame 7 of 32?", "scene_id": "00000000000000aa",
          "media": {"dataset": "dsibench", "pre_transformed": False, "contact_frames_0idx": [3]}}
    for tr in ([], ["hflip"], ["reverse", "hflip"]):
        m = {**mi, "eval_transforms": tr}
        v = select_zero_tool_eval_views(m, str(tmp_path / "media"), num_views=16)
        imgs = load_selected_view_images(v, 320, 320)
        arr = np.stack([np.asarray(im, dtype=np.float32) / 255.0 for im in imgs])
        t = (torch.from_numpy(arr).permute(0, 3, 1, 2) - torch.tensor(QWEN_MEAN).view(1, 3, 1, 1)) / torch.tensor(QWEN_STD).view(1, 3, 1, 1)
        kw = build_zero_tool_eval_inputs(m, tokenizer=_tok(), media_root=str(tmp_path / "media"), num_views=16, return_meta=True)
        assert kw["frame_indices"][0].tolist() == v["sel"] and {3, 6} <= set(v["sel"])
        assert kw["eval_media_meta"]["applied_transforms"] == tr == v["applied"]
        assert torch.equal(t, kw["rgb_qwen"][0])  # bit-exact: same frames, resize, flip order, normalization


_QWEN35_PROC = [Path(p) for p in (__import__("os").environ.get("SPATIAL_V2_QWEN35_PROCESSOR_DIR", ""),
                                  "/scratch/jjyeung/stage3_eval_assets/qwen35_processor") if p]


def _tiny_qwen35_dir(root: Path) -> Path:
    """Tiny random `Qwen3_5ForConditionalGeneration` with the real Qwen3.5 tokenizer / processor / chat template."""
    import shutil

    src = next((p for p in _QWEN35_PROC if (p / "tokenizer.json").is_file() and (p / "preprocessor_config.json").is_file()), None)
    if src is None:
        pytest.skip("Qwen3.5 processor files not on this node (set SPATIAL_V2_QWEN35_PROCESSOR_DIR)")
    from transformers import AutoConfig, Qwen3_5ForConditionalGeneration

    d = root / "models--Qwen--Qwen3.5-9B" / "snapshots" / "c202236235762e1c871ad0ccb60c8ee5ba337b9a"
    d.mkdir(parents=True)
    for n in ("preprocessor_config.json", "video_preprocessor_config.json", "tokenizer.json", "tokenizer_config.json",
              "chat_template.jinja", "vocab.json", "merges.txt"):
        if (src / n).is_file():
            shutil.copy(src / n, d / n)
    cfg = json.loads((src / "config.json").read_text())
    tc = cfg["text_config"]
    tc.update(hidden_size=64, intermediate_size=128, num_hidden_layers=2, layer_types=["linear_attention", "full_attention"],
              num_attention_heads=2, num_key_value_heads=1, head_dim=32, linear_num_key_heads=1, linear_num_value_heads=2,
              linear_key_head_dim=16, linear_value_head_dim=16, mtp_num_hidden_layers=0)
    tc["rope_parameters"]["mrope_section"] = [2, 1, 1]
    cfg["vision_config"].update(depth=1, hidden_size=32, intermediate_size=64, num_heads=2, out_hidden_size=64)
    (d / "config.json").write_text(json.dumps(cfg))
    torch.manual_seed(0)
    Qwen3_5ForConditionalGeneration(AutoConfig.from_pretrained(str(d), local_files_only=True)).save_pretrained(str(d))
    return d


def test_hf_baseline_tiny_qwen35_real_processor_cmd_run_merge(tmp_path, monkeypatch):
    """Real `AutoModelForImageTextToText` load + real Qwen3.5 processor files through `cmd_run` / `cmd_merge`."""
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    hf_dir = _tiny_qwen35_dir(tmp_path / "hub")
    b = _hf_bench(tmp_path)
    data = tmp_path / "bench"
    extra = ["--max-new-tokens", "3"]
    assert _hf_run(tmp_path, hf_dir, data, b["media"], tmp_path / "one", 0, 1, extra) == 0
    for s in (0, 1):
        assert _hf_run(tmp_path, hf_dir, data, b["media"], tmp_path / "two", s, 2, extra) == 0
    for o in ("one", "two"):
        assert E.main(["merge", "--out-dir", str(tmp_path / o), "--hf-baseline-dir", str(hf_dir),
                       "--expected-hf-baseline-id", "Qwen/Qwen3.5-9B@c202236235762e1c871ad0ccb60c8ee5ba337b9a"]) == 0
    m1 = json.loads((tmp_path / "one" / "merged_receipt.json").read_text())
    m2 = json.loads((tmp_path / "two" / "merged_receipt.json").read_text())
    assert m1["model_source"] == m2["model_source"] == "hf_baseline" and m1["bundle_sha256"] is None
    assert m1["hf_model_id"] == "Qwen/Qwen3.5-9B" and m1["bundle"]["architectures"] == ["Qwen3_5ForConditionalGeneration"]
    assert m1["zero_tool"]["tool_calls"] == 0 and isinstance(m1["zero_tool"]["toolchain_calls_count"], int)
    assert m1["tables"] == m2["tables"] and m1["n_items"] == 6
    p1 = {r["qid"]: r for r in E.read_pred_jsonl(tmp_path / "one" / "merged_preds.jsonl")[1]}
    p2 = {r["qid"]: r for r in E.read_pred_jsonl(tmp_path / "two" / "merged_preds.jsonl")[1]}
    assert {q: r["pred_text"] for q, r in p1.items()} == {q: r["pred_text"] for q, r in p2.items()}  # greedy, deterministic
    gold = {r["qid"]: r for r in b["rows"]}
    for q, r in p1.items():
        assert r["score"] == E.score_prediction(gold[q]["answer_type"], r["pred_text"], gold[q]["gold"], gold[q].get("options"))[0]
    gen = m1["hf_generation"]
    assert gen["image_hw"] == [320, 320] and gen["images_per_item"] == 8 and gen["max_new_tokens"] == 3
    # Pixel parity: the processor's pixel_values are the bundle builder's rgb_qwen, Qwen2-VL patchified.
    model, proc = E.load_hf_baseline(str(hf_dir), torch.float32, torch.device("cpu"))
    ad = E.HFBaselineAdapter(model, proc, E.describe_hf_baseline(hf_dir), media_root=str(b["media"]), builder_kwargs={"num_views": 8})
    it = E.load_items(data / "dsi.jsonl")[0]
    built = ad.build_inputs(it.model_input)
    enc = built["enc"]
    from spatial_v2.stage3_data import build_zero_tool_eval_inputs

    kw = build_zero_tool_eval_inputs(dict(it.model_input), tokenizer=_tok(), media_root=str(b["media"]), num_views=8, return_meta=True)
    assert built["meta"]["frame_indices"] == kw["frame_indices"][0].tolist()
    rq = kw["rgb_qwen"][0].float()
    ps, m_, tps = 16, 2, 2
    ref = []
    for img in rq:
        C, H, W = img.shape
        pt = img.unsqueeze(0).repeat(tps, 1, 1, 1).reshape(1, tps, C, H // ps // m_, m_, ps, W // ps // m_, m_, ps)
        ref.append(pt.permute(0, 3, 6, 4, 7, 2, 1, 5, 8).reshape((H // ps) * (W // ps), C * tps * ps * ps))
    assert torch.allclose(enc["pixel_values"].float(), torch.cat(ref), atol=1e-6, rtol=0)
    assert enc["image_grid_thw"].tolist() == [[1, 20, 20]] * 8
    img_tok = proc.tokenizer.convert_tokens_to_ids("<|image_pad|>")
    assert int((enc["input_ids"] == img_tok).sum()) == 8 * 100 == int(enc["mm_token_type_ids"].sum())
    assert built["prompt"] in built["text"] and built["text"].endswith("<|im_start|>assistant\n<think>\n\n</think>\n\n")


# ---------------------------------------------------------------------------------------------------
# Carbon audit #2: fair B0 prompt/parsers, egoexo4d_2ab camera@time grounding, Triton $CC, small HF views
# ---------------------------------------------------------------------------------------------------


def test_parse_label_answer_is_without_colon_and_mcq_semicolon():
    labs = ["whiteboard", "mug"]
    assert E.parse_label("The answer is whiteboard", labs) == "whiteboard"
    assert E.parse_label("The answer is: mug.", labs) == "mug"
    assert E.parse_label("Answer - whiteboard", labs) == "whiteboard"
    assert E.parse_label("The whiteboard is larger than the mug", labs) is None  # still ambiguous
    assert E.score_prediction("label", "The answer is whiteboard", "whiteboard", label_set=labs)[0] == 1.0
    # egoexo4d_2ab 2B-3 asks for "<letter>; <metres>"
    assert E.parse_mcq_letter("A; 1.5", options=OPTS) == "A"
    assert E.parse_mcq_letter("<answer>B; 2.3</answer>", options=OPTS) == "B"
    assert E.parse_mcq_letter("C;1.5", options=OPTS) == "C"
    assert E.parse_mcq_letter("A; B", options=OPTS) is None
    assert E.score_prediction("mcq", "A; 1.5", "A", OPTS)[0] == 1.0


def test_hf_format_instruction_default_on_opt_out_and_token_caps(tmp_path):
    b = _hf_bench(tmp_path)
    info = E.describe_hf_baseline(_stub_hf_dir(tmp_path / "hub"))
    it = E.load_items(tmp_path / "bench" / "dsi.jsonl")[0]
    ad = E.HFBaselineAdapter(_StubHFModel(), _StubProcessor(b["answers"]), info, media_root=str(b["media"]),
                             builder_kwargs={"num_views": 4})
    assert ad.max_new_tokens == E.HF_DEFAULT_MAX_NEW_TOKENS == 128
    res = ad.generate(it.model_input)
    body = ad.last_rendered_text
    assert it.model_input["question"] in body and E.HF_FORMAT_INSTRUCTION in body
    assert body.index(it.model_input["question"]) < body.index(E.HF_FORMAT_INSTRUCTION)
    assert "<answer>" in E.HF_FORMAT_INSTRUCTION and "dsi" not in E.HF_FORMAT_INSTRUCTION.lower()
    assert res.n_new_tokens == 1 and res.truncated is False
    g = ad.generation_settings()
    assert g["hf_format_instruction"] is True and g["hf_format_instruction_text"] == E.HF_FORMAT_INSTRUCTION
    off = E.HFBaselineAdapter(_StubHFModel(), _StubProcessor(b["answers"]), info, media_root=str(b["media"]),
                              builder_kwargs={"num_views": 4}, format_instruction=False)
    off.generate(it.model_input)
    assert E.HF_FORMAT_INSTRUCTION not in off.last_rendered_text and off.generation_settings()["hf_format_instruction"] is False
    base = ["run", "--hf-baseline-dir", str(tmp_path), "--benchmarks", "dsi", "--data-root", str(tmp_path / "bench"),
            "--out-dir", str(tmp_path / "o")]
    ns = E.build_parser().parse_args(base)
    assert ns.hf_format_instruction is True and E._resolve_max_new_tokens(ns, hf=True) == 128
    assert E._resolve_max_new_tokens(ns, hf=False) == 32
    ns2 = E.build_parser().parse_args(base + ["--no-hf-format-instruction", "--max-new-tokens", "48"])
    assert ns2.hf_format_instruction is False and E._resolve_max_new_tokens(ns2, hf=True) == 48


def test_hf_receipts_record_parse_none_and_truncated_counts(tmp_path, monkeypatch):
    b = _hf_bench(tmp_path)
    q_bad = b["rows"][1]["question"]
    b["answers"][q_bad] = "I cannot tell from these views."  # parser -> None
    hf_dir = _stub_hf_dir(tmp_path / "hub")
    monkeypatch.setattr(E, "load_hf_baseline", lambda d, dtype, device, impl="auto": (_StubHFModel(), _StubProcessor(b["answers"])))
    data = tmp_path / "bench"
    assert _hf_run(tmp_path, hf_dir, data, b["media"], tmp_path / "cap1", 0, 1, ["--max-new-tokens", "1"]) == 0
    rec = json.loads((tmp_path / "cap1" / "receipt_shard00of01.json").read_text())
    assert rec["parse_none_count"] == 1 and rec["truncated_count"] == 6  # 1 generated token == cap 1
    assert rec["output_health"]["per_benchmark"]["dsi"] == {"n": 6, "parse_none_count": 1, "truncated_count": 6,
                                                            "truncation_unknown_count": 0, "non_truncated_count": 0,
                                                            "truncation_rate": 1.0}
    assert rec["non_truncated_count"] == 0 and rec["truncation_rate"] == 1.0 and rec["truncation_unknown_count"] == 0
    assert E.main(["merge", "--out-dir", str(tmp_path / "cap1"), "--num-shards", "1"]) == 0
    m = json.loads((tmp_path / "cap1" / "merged_receipt.json").read_text())
    assert m["parse_none_count"] == 1 and m["truncated_count"] == 6
    assert "Unparsed answers: 1" in (tmp_path / "cap1" / "merged_tables.md").read_text()
    for s in (0, 1):  # default HF cap 128 -> nothing truncated, counts sum over shards in merge
        assert _hf_run(tmp_path, hf_dir, data, b["media"], tmp_path / "dflt", s, 2) == 0
    assert E.main(["merge", "--out-dir", str(tmp_path / "dflt"), "--num-shards", "2"]) == 0
    m2 = json.loads((tmp_path / "dflt" / "merged_receipt.json").read_text())
    assert m2["parse_none_count"] == 1 and m2["truncated_count"] == 0 and m2["hf_generation"]["max_new_tokens"] == 128
    assert m2["non_truncated_count"] == 6 and m2["truncation_rate"] == 0.0 and m2["hf_generation"]["hf_prefill_answer"] is False
    assert m2["hf_generation"]["hf_format_instruction"] is True
    _, rows = E.read_pred_jsonl(tmp_path / "dflt" / "merged_preds.jsonl")
    assert all(r["n_new_tokens"] == 1 and r["truncated"] is False for r in rows)
    # Sealed-bundle receipts carry the same keys (mock text-only model: token count unknown).
    bundle = make_bundle(tmp_path / "sealed", answers={"none": {}})
    assert E.main(["run", "--bundle-dir", str(bundle), "--mock-model", MOCK_SPEC, "--benchmarks", "dsi", "--data-root",
                   str(data), "--out-dir", str(tmp_path / "mock"), "--allow-count-mismatch"]) == 0
    r0 = json.loads((tmp_path / "mock" / "receipt_shard00of01.json").read_text())
    assert "parse_none_count" in r0 and r0["truncated_count"] == 0
    assert r0["output_health"]["truncation_unknown_count"] + r0["truncated_count"] <= r0["n_shard_items"]


def _ego_media(root: Path, row: Dict[str, Any]) -> None:
    from PIL import Image

    for c, i, _ in row["media"]["frames"]:
        fp = root / row["media"]["frames_dir"] / c / f"f{i:06d}.jpg"
        fp.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(np.full((12, 20, 3), i % 251, dtype=np.uint8)).save(fp)


def test_egoexo4d_2ab_camera_time_header_and_per_camera_endpoints(tmp_path):
    from spatial_v2.stage3_data import _fmt_mmss, build_zero_tool_eval_inputs, select_zero_tool_eval_views

    assert _fmt_mmss(58.2) == "00:58.2" and _fmt_mmss(116.2) == "01:56.2" and _fmt_mmss(5.0) == "00:05.0"
    row = _egoexo_row()
    root = tmp_path / "media"
    _ego_media(root, row)
    mi = _model_input(row, tmp_path)
    frames = row["media"]["frames"]  # 5 cams x 6 times = 30 <= 32 anchors, so anchor index == frame index
    v = select_zero_tool_eval_views(mi, str(root), num_views=16)
    picked = [(frames[i][0], frames[i][2]) for i in v["sel"]]
    for cam in ("aria03", "cam01", "cam02", "cam03", "cam04"):
        assert (cam, 58.2) in picked and (cam, 116.2) in picked, (cam, picked)
    labels = ", ".join(f"{j + 1}: {c}@{_fmt_mmss(t)}" for j, (c, t) in enumerate(picked))
    assert v["prompt"].startswith(f"Views (1-indexed): [{labels}]\n") and "Frame indices" not in v["prompt"]
    assert v["prompt"].startswith("Views (1-indexed): [1: aria03@00:58.2, ") and "cam04@01:56.2" in v["prompt"]
    assert v["view_cameras"] == [c for c, _ in picked] and mi["question"] in v["prompt"]
    kw = build_zero_tool_eval_inputs(mi, tokenizer=_tok(), media_root=str(root), num_views=16, grid_hw=(4, 4), return_meta=True)
    assert kw["frame_indices"][0].tolist() == v["sel"] and kw["eval_media_meta"]["view_cameras"] == v["view_cameras"]
    # Dense multi-camera list (> 32 anchors): every camera's first + last time survives anchor and view subsampling.
    take = "synthetic_dense_take"
    dense = [[c, 30 * t, 50.0 + t] for c in ("aria01", "cam01", "cam02") for t in range(20)]
    row2 = {**_egoexo_row(take), "qid": "egoexo4d_2ab:t2a_dense"}
    row2["media"] = {**row2["media"], "frames": dense, "cameras": ["aria01", "cam01", "cam02"]}
    _ego_media(root, row2)
    v2 = select_zero_tool_eval_views(_model_input(row2, tmp_path), str(root), num_views=8)
    assert v2["n_anchor"] == 32 and len(v2["sel"]) == 8
    for cam in ("aria01", "cam01", "cam02"):
        assert f"{cam}@00:50.0" in v2["prompt"] and f"{cam}@01:09.0" in v2["prompt"], v2["prompt"].splitlines()[0]
    # Single-camera benchmarks keep the training frame-index header byte for byte.
    _frames_media(tmp_path / "dsi_media", ["00000000000000ab"], n=40)
    mi_dsi = {"qid": "dsi:std__row_y", "benchmark": "dsi", "question": "How does the camera move?",
              "scene_id": "00000000000000ab", "media": {"dataset": "dsibench"}}
    from spatial_v2.stage2_data import format_frame_index_prompt

    v3 = select_zero_tool_eval_views(mi_dsi, str(tmp_path / "dsi_media"), num_views=16)
    assert v3["prompt"] == format_frame_index_prompt("How does the camera move?", v3["sel"]) and v3["view_cameras"] is None


def test_guard_allows_conda_triplet_and_versioned_cc_only_from_triton(tmp_path):
    for name in ("x86_64-conda-linux-gnu-cc", "x86_64-conda-linux-gnu-gcc", "x86_64-conda-linux-gnu-g++",
                 "x86_64-conda-linux-gnu-ld", "gcc-11", "g++-12", "clang-17", "x86_64-linux-gnu-gcc-11", "gcc", "cc"):
        assert E.NoExternalCallsGuard._is_toolchain_basename(name), name
    for name in ("bash", "sh", "python", "curl", "x86_64-conda-linux-gnu-bash", "gold", "ccache-wrapper", "gcc-evil.sh"):
        assert not E.NoExternalCallsGuard._is_toolchain_basename(name), name
    exe = tmp_path / "bin" / "x86_64-conda-linux-gnu-cc"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\necho cc-ok\n")
    exe.chmod(0o755)
    ver = tmp_path / "bin" / "gcc-11"
    ver.write_text("#!/bin/sh\necho gcc11-ok\n")
    ver.chmod(0o755)
    with E.NoExternalCallsGuard() as guard:
        _call_from_fake_triton([str(exe), "--version"])
        _call_from_fake_triton([str(ver), "--version"])
    assert guard.violations == [] and guard.toolchain_binaries == ["x86_64-conda-linux-gnu-cc", "gcc-11"]
    with E.NoExternalCallsGuard() as guard2:  # same binaries outside a /triton/ frame are still blocked
        with pytest.raises(E.ZeroToolViolation):
            subprocess.Popen([str(exe), "--version"])
    assert guard2.toolchain_calls == [] and len(guard2.violations) == 1


def test_hf_small_image_size_is_not_upscaled_by_qwen_processor(tmp_path):
    from PIL import Image

    src = next((p for p in _QWEN35_PROC if (p / "tokenizer.json").is_file() and (p / "preprocessor_config.json").is_file()), None)
    if src is None:
        pytest.skip("Qwen3.5 processor files not on this node (set SPATIAL_V2_QWEN35_PROCESSOR_DIR)")
    from transformers import AutoTokenizer

    ip = E._load_image_processor(str(src))
    assert E.hf_image_processor_kwargs(ip, (320, 320)) == {}  # default bundle grid: processor defaults untouched
    kw = E.hf_image_processor_kwargs(ip, (128, 128))
    assert kw == {"size": {"shortest_edge": 128 * 128, "longest_edge": 16777216}}
    proc = E.ImageOnlyVLProcessor(AutoTokenizer.from_pretrained(str(src), local_files_only=True), ip)
    imgs = [Image.new("RGB", (128, 128), (i * 40, 10, 200)) for i in range(2)]
    text = ["<|vision_start|><|image_pad|><|vision_end|><|vision_start|><|image_pad|><|vision_end|>hi"]
    assert proc(text=text, images=imgs)["image_grid_thw"].tolist() == [[1, 16, 16]] * 2  # silent 256x256 upscale
    enc = proc(text=text, images=imgs, **kw)
    assert enc["image_grid_thw"].tolist() == [[1, 8, 8]] * 2
    assert int((enc["input_ids"] == proc.image_token_id).sum()) == 2 * 16
    ad = E.HFBaselineAdapter(_StubHFModel(), proc, {"hf_model_id": "x"}, image_hw=(128, 128))
    assert ad.image_kwargs == kw and ad.generation_settings()["image_processor_kwargs"] == kw


# ---------------------------------------------------------------------------------------------------
# Answer-prefilled direct-answer protocol (--hf-prefill-answer) + truncation telemetry
# ---------------------------------------------------------------------------------------------------


class _PieceTok:
    """Decodes ids 1..N to fixed text pieces (id 7 = <|image_pad|> for the mm mask)."""

    def __init__(self, pieces: List[str]) -> None:
        self.pieces = pieces

    def decode(self, ids, skip_special_tokens=True):
        return "".join(self.pieces[int(i) - 1] for i in ids)

    def convert_tokens_to_ids(self, t):
        return 7


class _PieceModelKw:
    """Emits ids 1..len(pieces) (capped at max_new_tokens) and records the generate kwargs."""

    training = False
    dtype = torch.float32

    def __init__(self, n_pieces: int) -> None:
        self.n_pieces = n_pieces
        self.kwargs: List[Dict[str, Any]] = []

    def generate(self, input_ids, do_sample=True, num_beams=1, max_new_tokens=0, **kw):
        self.kwargs.append({"max_new_tokens": max_new_tokens, **kw})
        new = torch.arange(1, min(self.n_pieces, max_new_tokens) + 1).unsqueeze(0)
        return torch.cat([input_ids, new], dim=1)


class _PieceModelStrict:
    """Same output, but `generate` takes no stop_strings / tokenizer (TypeError on them)."""

    training = False
    dtype = torch.float32

    def __init__(self, n_pieces: int) -> None:
        self.n_pieces = n_pieces
        self.calls = 0

    def generate(self, input_ids, attention_mask=None, pixel_values=None, mm_token_type_ids=None, do_sample=True,
                 num_beams=1, max_new_tokens=0):
        self.calls += 1
        new = torch.arange(1, min(self.n_pieces, max_new_tokens) + 1).unsqueeze(0)
        return torch.cat([input_ids, new], dim=1)


def _prefill_adapter(tmp_path, model, pieces, **kw):
    b = _hf_bench(tmp_path)
    proc = _StubProcessor(b["answers"])
    proc.tokenizer = _PieceTok(pieces)
    info = E.describe_hf_baseline(_stub_hf_dir(tmp_path / "hub"))
    ad = E.HFBaselineAdapter(model, proc, info, media_root=str(b["media"]), builder_kwargs={"num_views": 4}, **kw)
    return ad, proc, E.load_items(tmp_path / "bench" / "dsi.jsonl")[0]


def test_hf_prefill_answer_render_chat_and_generation_settings(tmp_path):
    for mode, tail in (("nothink", "<|im_start|>assistant\n<think>\n\n</think>\n\n<answer>"),
                       ("strip", "<|im_start|>assistant\n<answer>")):
        ad, proc, it = _prefill_adapter(tmp_path / mode, _PieceModelKw(1), ["B</answer>"], think_mode=mode,
                                        prefill_answer=True)
        assert ad.render_chat("Q?", 2).endswith(tail), mode
        ad.generate(it.model_input)
        assert ad.last_rendered_text.endswith(tail) and proc.rendered[-1].endswith(tail)
        assert ad.generation_settings()["hf_prefill_answer"] is True
    off, _, _ = _prefill_adapter(tmp_path / "off", _PieceModelKw(1), ["B"])
    assert off.prefill_answer is False and off.generation_settings()["hf_prefill_answer"] is False
    assert off.render_chat("Q?", 1).endswith("<think>\n\n</think>\n\n")


def test_hf_prefill_answer_generate_stop_strings_fallback_and_truncation(tmp_path):
    # Closed answer: stop_strings + tokenizer reach generate, text gets the "<answer>" prefix back.
    m = _PieceModelKw(2)
    ad, proc, it = _prefill_adapter(tmp_path / "a", m, ["B", "</answer>"], prefill_answer=True, max_new_tokens=32)
    r = ad.generate(it.model_input)
    assert m.kwargs[-1]["stop_strings"] == ["</answer>"] and m.kwargs[-1]["tokenizer"] is proc.tokenizer
    assert r.text == "<answer>B</answer>" and r.n_new_tokens == 2 and r.truncated is False
    assert E.parse_mcq_letter(r.text, options=OPTS) == "B"
    # `</answer>` on the last allowed token is not a truncation; case-insensitive.
    ad, _, it = _prefill_adapter(tmp_path / "b", _PieceModelKw(2), ["B", "</ANSWER>"], prefill_answer=True, max_new_tokens=2)
    r = ad.generate(it.model_input)
    assert r.n_new_tokens == 2 and r.truncated is False
    # Cap hit without a closing tag: truncated, and the prose does not parse as a letter.
    ad, _, it = _prefill_adapter(tmp_path / "c", _PieceModelKw(3), ["Based", " on the", " images"], prefill_answer=True,
                                 max_new_tokens=3)
    r = ad.generate(it.model_input)
    assert r.text == "<answer>Based on the images" and r.n_new_tokens == 3 and r.truncated is True
    assert E.parse_mcq_letter(r.text, options=OPTS) is None
    # EOS before the cap without a closing tag: not truncated, payload still parses.
    ad, _, it = _prefill_adapter(tmp_path / "d", _PieceModelKw(1), ["C"], prefill_answer=True, max_new_tokens=32)
    r = ad.generate(it.model_input)
    assert r.text == "<answer>C" and r.truncated is False and E.parse_mcq_letter(r.text, options=OPTS) == "C"
    # generate without stop_strings/tokenizer: one clean fallback call, same result.
    strict = _PieceModelStrict(2)
    ad, _, it = _prefill_adapter(tmp_path / "e", strict, ["B", "</answer>"], prefill_answer=True, max_new_tokens=32)
    r = ad.generate(it.model_input)
    assert strict.calls == 1 and r.text == "<answer>B</answer>" and r.truncated is False
    # prefill off: no stop_strings, no prefix, cap rule unchanged.
    m = _PieceModelKw(2)
    ad, _, it = _prefill_adapter(tmp_path / "f", m, ["B", "</answer>"], max_new_tokens=2)
    r = ad.generate(it.model_input)
    assert "stop_strings" not in m.kwargs[-1] and "tokenizer" not in m.kwargs[-1]
    assert r.text == "B</answer>" and r.truncated is True


def test_answer_segment_prefilled_and_cot_parsing():
    assert E._answer_segment("<answer>B</answer>") == "B"
    assert E._answer_segment("<answer>B") == "B" and E._answer_segment("  <MCQ_answer> C ") == "C"
    assert E._answer_segment("<answer>1.5") == "1.5"
    assert E._answer_segment("<think>x</think><answer>A</answer>") == "A"
    assert E._answer_segment("plain B") == "plain B"  # untagged text unchanged
    assert E.parse_mcq_letter("<answer>B</answer>", options=OPTS) == "B"
    assert E.parse_mcq_letter("<answer>B", options=OPTS) == "B"
    assert E.parse_mcq_letter("<answer>b", options=OPTS) == "B"
    assert E.parse_number("<answer>1.5") == 1.5 and E.parse_number("<answer>1.5</answer>") == 1.5
    assert E.parse_label("<answer>mug", ["whiteboard", "mug"]) == "mug"
    assert E.parse_label("<answer>mug</answer>", ["whiteboard", "mug"]) == "mug"
    cot = ("Based on the provided images, the chair is left of the table.\n\nStep 2: the table is near the door.\n\n"
           "So the closest option is C.\n<answer>C</answer>")
    assert E.parse_mcq_letter(cot, options=OPTS) == "C"
    assert E.parse_number("First I estimate 3 m.\n\nThen 4 m.\n<answer>2.5</answer>") == 2.5
    for bad in ("<answer>Based on the images, I see", "<answer>Based on the provided images, the camera",
                "<answer>A chair is next to", "<answer>"):
        assert E.parse_mcq_letter(bad, options=OPTS) is None, bad
    assert E.parse_number("<answer>") is None and E.parse_label("<answer>", ["mug"]) is None


def test_resolve_max_new_tokens_prefill_defaults_and_cli(tmp_path):
    base = ["run", "--hf-baseline-dir", str(tmp_path), "--benchmarks", "dsi", "--data-root", str(tmp_path),
            "--out-dir", str(tmp_path / "o")]
    ns = E.build_parser().parse_args(base)
    assert ns.hf_prefill_answer is False and E._resolve_max_new_tokens(ns, hf=True) == 128
    ns = E.build_parser().parse_args(base + ["--hf-prefill-answer"])
    assert ns.hf_prefill_answer is True and E._resolve_max_new_tokens(ns, hf=True) == E.BUNDLE_DEFAULT_MAX_NEW_TOKENS == 32
    ns = E.build_parser().parse_args(base + ["--hf-prefill-answer", "--max-new-tokens", "64"])
    assert E._resolve_max_new_tokens(ns, hf=True) == 64
    ns = E.build_parser().parse_args(base + ["--no-hf-prefill-answer", "--max-new-tokens", "512"])
    assert ns.hf_prefill_answer is False and E._resolve_max_new_tokens(ns, hf=True) == 512
    ns = E.build_parser().parse_args(base + ["--no-hf-prefill-answer"])
    assert E._resolve_max_new_tokens(ns, hf=True) == 128 and E._resolve_max_new_tokens(ns, hf=False) == 32


def test_hf_prefill_answer_cmd_run_merge_receipts(tmp_path, monkeypatch):
    b = _hf_bench(tmp_path)
    hf_dir = _stub_hf_dir(tmp_path / "hub")
    seen: List[Any] = []

    def _fake_load(d, dtype, device, impl="auto"):
        m = _StubHFModel()
        seen.append(m)
        return m, _StubProcessor({q: a.replace("<answer>", "").replace("</answer>", "") + "</answer>"
                                  for q, a in b["answers"].items()})

    monkeypatch.setattr(E, "load_hf_baseline", _fake_load)
    data = tmp_path / "bench"
    assert _hf_run(tmp_path, hf_dir, data, b["media"], tmp_path / "pf", 0, 1, ["--hf-prefill-answer"]) == 0
    assert E.main(["merge", "--out-dir", str(tmp_path / "pf"), "--num-shards", "1"]) == 0
    m = json.loads((tmp_path / "pf" / "merged_receipt.json").read_text())
    assert m["hf_generation"]["hf_prefill_answer"] is True and m["hf_generation"]["max_new_tokens"] == 32
    assert m["hf_generation"]["stop_strings"] == ["</answer>"]
    assert m["hf_stop_strings"] == {"stop_strings": ["</answer>"], "requested_count": 6, "fallback_count": 0,
                                    "stop_strings_used": True}
    assert m["truncated_count"] == 0 and m["non_truncated_count"] == 6 and m["truncation_rate"] == 0.0
    assert m["output_health"]["per_benchmark"]["dsi"]["truncation_rate"] == 0.0
    _, rows = E.read_pred_jsonl(tmp_path / "pf" / "merged_preds.jsonl")
    assert all(r["pred_text"].startswith("<answer>") for r in rows)
    gold = {r["qid"]: r for r in b["rows"]}
    for r in rows:
        g = gold[r["qid"]]
        assert r["score"] == E.score_prediction(g["answer_type"], r["pred_text"], g["gold"], g.get("options"))[0]
    assert m["tables"]["dsi"]["per_category"]["cat0"]["score_pct"] == 100.0


def _run_eval_launcher(tmp_path: Path, env_extra: Dict[str, str]) -> subprocess.CompletedProcess:
    import os

    gsrc = tmp_path / "gcloud_src"
    gsrc.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HF_", "GCS_", "MAX_NEW_TOKENS", "EXPECTED_",
                                                                     "SLURM_", "CLOUDSDK_", "ORCH_"))}
    env.update({"WORK_ROOT": str(tmp_path / "work"), "ORCH_GCLOUD_SRC": str(gsrc), "ORCH_LOG_MIRROR": "0",
                "PYTHON_BIN": str(tmp_path / "no_such_python"), "ORCH_LOG_OUT": "", "ORCH_LOG_ERR": "", **env_extra})
    return subprocess.run(["bash", str(SPATIAL_V2_DIR / "orchard_eval_qa_launch.sh")], capture_output=True, text=True,
                          env=env, timeout=60)


def test_orchard_eval_launcher_hf_prefill_answer_guards(tmp_path):
    sh = SPATIAL_V2_DIR / "orchard_eval_qa_launch.sh"
    assert subprocess.run(["bash", "-n", str(sh)], capture_output=True).returncode == 0
    txt = sh.read_text()
    assert 'HF_PREFILL_ANSWER="${HF_PREFILL_ANSWER:-0}"' in txt and "MODEL_ARGS+=(--hf-prefill-answer)" in txt
    assert "MODEL_ARGS+=(--no-hf-prefill-answer)" in txt and "hf_prefill_answer=${HF_PREFILL_ANSWER}" in txt
    hf = tmp_path / "hfdir"
    hf.mkdir()
    (hf / "config.json").write_text("{}")
    # Bundle mode + prefill: fail closed before any staging.
    r = _run_eval_launcher(tmp_path / "b1", {"GCS_BUNDLE_URI": "gs://x/bundle", "EXPECTED_BUNDLE_SHA256": "a" * 64,
                                              "HF_PREFILL_ANSWER": "1"})
    assert r.returncode != 0 and "HF_PREFILL_ANSWER applies to HF baseline modes only" in r.stderr, r.stderr
    # HF mode + prefill: guards pass, banner logs prefill=1 and the 32-token default; stops at the pinned-python check.
    r = _run_eval_launcher(tmp_path / "h1", {"HF_BASELINE_DIR": str(hf), "HF_PREFILL_ANSWER": "1"})
    assert r.returncode != 0 and "Pinned Python not executable" in r.stderr, r.stderr
    assert "hf_prefill_answer=1 max_new_tokens=32" in r.stdout, r.stdout
    r = _run_eval_launcher(tmp_path / "h2", {"HF_BASELINE_DIR": str(hf), "HF_PREFILL_ANSWER": "1", "MAX_NEW_TOKENS": "64"})
    assert "hf_prefill_answer=1 max_new_tokens=64" in r.stdout, r.stdout
    r = _run_eval_launcher(tmp_path / "h0", {"HF_BASELINE_DIR": str(hf)})
    assert "Pinned Python not executable" in r.stderr and "hf_prefill_answer=0 max_new_tokens=128" in r.stdout, r.stdout
    r = _run_eval_launcher(tmp_path / "hx", {"HF_BASELINE_DIR": str(hf), "HF_PREFILL_ANSWER": "yes"})
    assert r.returncode != 0 and "HF_PREFILL_ANSWER must be 0 or 1" in r.stderr, r.stderr


def test_hf_prefill_answer_tiny_qwen35_real_generate_accepts_stop_strings(tmp_path, monkeypatch):
    """Real transformers `generate` takes `stop_strings` + `tokenizer` (no TypeError fallback) on the tiny Qwen3.5."""
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    hf_dir = _tiny_qwen35_dir(tmp_path / "hub")
    b = _hf_bench(tmp_path)
    model, proc = E.load_hf_baseline(str(hf_dir), torch.float32, torch.device("cpu"))
    calls: List[Dict[str, Any]] = []
    real = model.generate

    def _spy(*a, **kw):
        calls.append(dict(kw))
        return real(*a, **kw)

    outs: List[Any] = []

    def _spy_out(*a, **kw):
        o = _spy(*a, **kw)
        outs.append(o)
        return o

    monkeypatch.setattr(model, "generate", _spy_out)
    ad = E.HFBaselineAdapter(model, proc, E.describe_hf_baseline(hf_dir), media_root=str(b["media"]),
                             builder_kwargs={"num_views": 2}, max_new_tokens=4, prefill_answer=True)
    it = E.load_items(tmp_path / "bench" / "dsi.jsonl")[0]
    r = ad.generate(it.model_input)
    assert len(calls) == 1 and calls[0]["stop_strings"] == ["</answer>"] and calls[0]["tokenizer"] is proc.tokenizer
    assert ad.last_rendered_text.endswith("<|im_start|>assistant\n<think>\n\n</think>\n\n<answer>")
    assert r.text.startswith("<answer>") and 1 <= r.n_new_tokens <= 4
    seq = outs[0].sequences if hasattr(outs[0], "sequences") else outs[0]
    eos = E._eos_token_ids(proc.tokenizer, getattr(model, "generation_config", None))
    on_eos = int(seq[0, -1]) in eos
    assert r.truncated is ("</answer>" not in r.text[len("<answer>"):].lower() and not on_eos and r.n_new_tokens >= 4)
    assert ad.stop_strings_receipt() == {"stop_strings": ["</answer>"], "requested_count": 1, "fallback_count": 0,
                                         "stop_strings_used": True}



# ---------------------------------------------------------------------------------------------------
# Neon audit #3: repeated / cut answer tags, CLI guard, stop-string and EOS truncation telemetry
# ---------------------------------------------------------------------------------------------------


def test_repeated_answer_tags_parse_innermost_last_payload():
    # P0: prefilled "<answer>" + the model's own "<answer>B</answer>".
    assert E._answer_segment("<answer><answer>B</answer>") == "B"
    assert E.parse_mcq_letter("<answer><answer>B</answer>") == "B"
    assert E.parse_mcq_letter("<answer><answer>B</answer>", options=OPTS) == "B"
    assert E.parse_mcq_letter("<answer>Preamble <answer>C</answer>") == "C"
    assert E.parse_mcq_letter("<answer>Preamble <answer>C</answer>", options=OPTS) == "C"
    assert E.parse_mcq_letter("<answer>\n<MCQ_answer> D </MCQ_answer>", options=OPTS) == "D"
    assert E.parse_mcq_letter("<answer>A</answer> then <answer>B</answer>", options=OPTS) == "B"  # last tag wins
    assert E.parse_number("<answer><answer>2.5</answer>") == 2.5
    assert E.parse_label("<answer><answer>mug</answer>", ["whiteboard", "mug"]) == "mug"
    # Unclosed prefill with repeated openers: "<answer><answer>B" / "<answer>Preamble <answer>C".
    assert E.parse_mcq_letter("<answer><answer>B", options=OPTS) == "B"
    assert E.parse_mcq_letter("<answer> <answer> <answer>B", options=OPTS) == "B"
    assert E.parse_mcq_letter("<answer>Preamble <answer>C", options=OPTS) == "C"


def test_cut_closing_tag_at_token_cap_parses():
    for cut in ("<", "</", "</a", "</an", "</ans", "</answ", "</answe", "</answer", "</ANS", "</MCQ", "</MCQ_a",
                "</mcq_answer", " </ans"):
        assert E._answer_segment("<answer>B" + cut) == "B", cut
        assert E.parse_mcq_letter("<answer>B" + cut, options=OPTS) == "B", cut
    assert E.parse_mcq_letter("<answer><answer>B</ans", options=OPTS) == "B"
    assert E.parse_number("<answer>1.5</answ") == 1.5
    assert E.parse_label("<answer>mug</an", ["whiteboard", "mug"]) == "mug"
    assert E.parse_label("<answer>mug</an") == "mug"  # open-label fallback
    # Prose after the prefill still fails; untagged text is untouched (no tag stripping, no cut-tag stripping).
    for bad in ("<answer>Based on the images...", "<answer>Based on the images</ans", "<answer></ans"):
        assert E.parse_mcq_letter(bad, options=OPTS) is None, bad
    assert E._answer_segment("plain B</ans") == "plain B</ans"
    assert E._answer_segment("  x < y  ") == "x < y"
    assert E._answer_segment("The answer is B") == "The answer is B"
    assert E.parse_mcq_letter("The answer is B", options=OPTS) == "B"


def test_hf_prefill_answer_with_bundle_dir_fails_closed(tmp_path):
    base = ["run", "--bundle-dir", str(tmp_path), "--benchmarks", "dsi", "--data-root", str(tmp_path),
            "--out-dir", str(tmp_path / "o")]
    ns = E.build_parser().parse_args(base + ["--hf-prefill-answer"])
    with pytest.raises(ValueError, match="--hf-prefill-answer applies only to --hf-baseline-dir"):
        E._validate_model_args(ns)
    assert E._validate_model_args(E.build_parser().parse_args(base)) is False
    assert E._validate_model_args(E.build_parser().parse_args(base + ["--no-hf-prefill-answer"])) is False
    hf = ["run", "--hf-baseline-dir", str(tmp_path), "--benchmarks", "dsi", "--data-root", str(tmp_path),
          "--out-dir", str(tmp_path / "o"), "--hf-prefill-answer"]
    assert E._validate_model_args(E.build_parser().parse_args(hf)) is True


def test_hf_stop_strings_fallback_is_counted_in_receipt(tmp_path, capsys):
    strict = _PieceModelStrict(2)
    ad, _, it = _prefill_adapter(tmp_path / "s", strict, ["B", "</answer>"], prefill_answer=True, max_new_tokens=32)
    ad.generate(it.model_input)
    ad.generate(it.model_input)
    assert ad.stop_strings_receipt() == {"stop_strings": ["</answer>"], "requested_count": 2, "fallback_count": 2,
                                         "stop_strings_used": False}
    assert capsys.readouterr().err.count("rejected stop_strings") == 1  # one warning per adapter
    assert ad.generation_settings()["stop_strings"] == ["</answer>"]
    ok, _, it = _prefill_adapter(tmp_path / "k", _PieceModelKw(2), ["B", "</answer>"], prefill_answer=True)
    ok.generate(it.model_input)
    assert ok.stop_strings_receipt()["stop_strings_used"] is True and ok.stop_strings_receipt()["fallback_count"] == 0
    off, _, it = _prefill_adapter(tmp_path / "o", _PieceModelKw(1), ["B"])
    off.generate(it.model_input)
    assert off.stop_strings_receipt() == {"stop_strings": [], "requested_count": 0, "fallback_count": 0,
                                          "stop_strings_used": False}
    assert off.generation_settings()["stop_strings"] == []
    merged = E._merge_stop_strings([ad.stop_strings_receipt(), ok.stop_strings_receipt()])
    assert merged["requested_count"] == 3 and merged["fallback_count"] == 2 and merged["stop_strings_used"] is False
    assert E._merge_stop_strings([ok.stop_strings_receipt(), None]) is None


class _EosPieceTok(_PieceTok):
    def __init__(self, pieces: List[str], eos) -> None:
        super().__init__(pieces)
        self.eos_token_id = eos


def test_hf_eos_on_last_token_is_not_truncation(tmp_path):
    # ids 1..2 -> "B", "" (id 2 = EOS); cap 2 lands exactly on the EOS token.
    for k, eos in enumerate((2, [2, 99], (98, 2))):
        ad, proc, it = _prefill_adapter(tmp_path / f"eos{k}", _PieceModelKw(2), ["B", ""], max_new_tokens=2)
        proc.tokenizer = _EosPieceTok(["B", ""], eos)
        r = ad.generate(it.model_input)
        assert r.n_new_tokens == 2 and r.text == "B" and r.truncated is False, eos
    # Same output without an EOS id: the cap rule still marks it truncated.
    ad, proc, it = _prefill_adapter(tmp_path / "none", _PieceModelKw(2), ["B", ""], max_new_tokens=2)
    r = ad.generate(it.model_input)
    assert r.truncated is True
    # Last token is not EOS: truncated.
    ad, proc, it = _prefill_adapter(tmp_path / "other", _PieceModelKw(2), ["B", "x"], max_new_tokens=2)
    proc.tokenizer = _EosPieceTok(["B", "x"], 5)
    assert ad.generate(it.model_input).truncated is True
    # EOS id from model.generation_config (tokenizer has none); prefill path without a closing tag.
    m = _PieceModelKw(2)
    m.generation_config = type("GC", (), {"eos_token_id": [2]})()
    ad, proc, it = _prefill_adapter(tmp_path / "gc", m, ["B", ""], prefill_answer=True, max_new_tokens=2)
    r = ad.generate(it.model_input)
    assert r.text == "<answer>B" and r.truncated is False
    assert E._eos_token_ids(type("T", (), {"eos_token_id": True})(), None) == set()  # bools are not ids


class _FinishedModel:
    training = False
    is_mock = True

    def __init__(self, n: int, finished) -> None:
        self.n, self.finished = n, finished

    def generate_zero_tool(self, prompt_text: str, model_input: Dict[str, Any], max_new_tokens: int = 32, **_: Any):
        out = {"generated_ids": torch.arange(1, self.n + 1).unsqueeze(0), "texts": ["B"], "prefill_ms": 1.0,
               "decode_ms": 1.0}
        if self.finished is not None:
            out["finished"] = self.finished
        return out


def test_zero_tool_adapter_respects_finished_and_reports_max_new_tokens():
    mi = {"qid": "q0", "question": "Q?", "options": list(OPTS)}
    cases = [
        (4, torch.tensor([True]), False),  # EOS on token max_new_tokens
        (4, torch.tensor([False]), True),
        (4, None, True),  # no flag: cap rule
        (2, torch.tensor([False]), False),
        (4, True, False),
        (4, [True], False),
        (4, np.array([True]), False),
    ]
    for n, fin, want in cases:
        ad = E.ZeroToolAdapter(_FinishedModel(n, fin), max_new_tokens=4, runtime_guard=False)
        r = ad.generate(mi)
        assert r.n_new_tokens == n and r.truncated is want, (n, fin)
    gs = E.ZeroToolAdapter(_FinishedModel(1, None), max_new_tokens=7, runtime_guard=False).generation_settings()
    assert gs["max_new_tokens"] == 7 and gs["temperature"] == 0.0


def test_bundle_shard_and_merged_receipts_record_bundle_generation(tmp_path):
    data = tmp_path / "bench"
    answers = _bench_root(data)
    (tmp_path / "lineage.json").write_text(json.dumps({"resti_clean": {"qids": ["resti_clean:5"], "scene_ids": ["scene0004"]}}))
    b = make_bundle(tmp_path, answers={"none": answers})
    for s in (0, 1):
        assert _run_7b(tmp_path, b, data, tmp_path / "two", s, 2) == 0
    rec = json.loads((tmp_path / "two" / "receipt_shard00of02.json").read_text())
    assert rec["bundle_generation"]["max_new_tokens"] == E.BUNDLE_DEFAULT_MAX_NEW_TOKENS
    assert "hf_stop_strings" not in rec
    assert E.main(["merge", "--out-dir", str(tmp_path / "two"), "--num-shards", "2"]) == 0
    m = json.loads((tmp_path / "two" / "merged_receipt.json").read_text())
    assert m["bundle_generation"] == rec["bundle_generation"]
    # Shards with different decode settings refuse to merge.
    p1 = tmp_path / "two" / "receipt_shard01of02.json"
    r1 = json.loads(p1.read_text())
    r1["bundle_generation"]["max_new_tokens"] = 64
    p1.write_text(json.dumps(r1))
    with pytest.raises(ValueError, match="different generation settings"):
        E.main(["merge", "--out-dir", str(tmp_path / "two"), "--num-shards", "2"])
