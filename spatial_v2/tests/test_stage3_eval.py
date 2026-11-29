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
