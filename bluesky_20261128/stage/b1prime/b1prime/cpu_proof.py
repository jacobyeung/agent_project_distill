"""CPU proofs for B1' that need no GPU (run inside the Orchard `preempt` CPU job after `schedule.py`).

`examples`: build the B1' training example (16 images through the processor, evaluator-rendered prompt, target ids)
for every distinct row of the phase-2 schedule (= every row of the file) and a sample of phase-1 entries, in worker
processes; every example must pass `check_example`, carry the Spatial-V2 training prompt verbatim, and tokenise its
target exactly as Spatial-V2's `encode_e05_student_qa` does.
`b0keys`: instantiate the B0 architecture on the meta device from the B0 config and compare its tensor names with the
B0 checkpoint header (the export writes these names), and count the LM-trainable parameters under B1's scope and
Spatial-V2's weight-decay rule.
`tinymodel`: write a tiny random Qwen3.5 (the `tests/test_stage3_eval.py` recipe) with B0's tokenizer, processor and
chat template, for the end-to-end trainer test.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import random
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import torch

_B = None


def _init(tok_dir: str, data_root: str) -> None:
    global _B
    from spatial_v2 import eval_7bench_qa as E

    from b1prime.data import ExampleBuilder

    torch.set_num_threads(1)
    from b1prime.train_b1prime import HF_PROCESSOR_IMPL

    _B = ExampleBuilder(E.load_hf_processor(tok_dir, HF_PROCESSOR_IMPL), data_root)


def _one(entry: Dict[str, Any]) -> Dict[str, Any]:
    from spatial_v2.stage2_data import encode_e05_student_qa

    from b1prime.data import check_example

    assert _B is not None
    try:
        ex = _B.build(entry)
        chk = check_example(ex, _B.tok, entry["answer"])
        chk["prompt_verbatim"] = entry["prompt"] in ex["meta"]["prefix_text"]
        ref = encode_e05_student_qa(prompt=entry["prompt"], canonical_answer=entry["answer"], tokenizer=_B.tok,
                                    max_seq_len=512, allow_surrogate_tokenizer=False, reject_truncated_answer=True)
        sup = [int(t) for t, l in zip(ref.input_ids.tolist(), ref.labels.tolist()) if l != -100]
        chk["target_ids_equal_spatial_v2"] = sup == ex["answer_ids"].tolist()
        return {"row_id": entry["row_id"], "ok": all(chk.values()), "chk": chk,
                "len": int(ex["inputs"]["input_ids"].shape[1]), "A": int(ex["meta"]["n_answer_tokens"])}
    except Exception as exc:  # noqa: BLE001
        return {"row_id": entry.get("row_id"), "ok": False, "err": f"{type(exc).__name__}: {str(exc)[:200]}"}


def cmd_examples(a: argparse.Namespace) -> int:
    p2 = [json.loads(l) for l in open(Path(a.schedule_dir) / "schedule_p2.jsonl", encoding="utf-8") if l.strip()]
    p1 = [json.loads(l) for l in open(Path(a.schedule_dir) / "schedule_p1.jsonl", encoding="utf-8") if l.strip()]
    first: Dict[str, Dict[str, Any]] = {}
    for e in p2:
        first.setdefault(e["row_id"], e)
    rng = random.Random(20261201)
    sample1 = rng.sample(p1, min(a.phase1_sample, len(p1)))
    todo = list(first.values()) + sample1
    with mp.get_context("fork").Pool(a.procs, initializer=_init, initargs=(a.tokenizer_dir, a.data_root)) as pool:
        res = pool.map(_one, todo, chunksize=16)
    bad = [r for r in res if not r["ok"]]
    # Processor parity: B1' uses B0's evaluated implementation (image_only); compare with `auto` on a sample.
    par: Dict[str, Any] = {"checked": 0}
    try:
        from spatial_v2 import eval_7bench_qa as E

        from b1prime.data import ExampleBuilder

        b_img = ExampleBuilder(E.load_hf_processor(a.tokenizer_dir, "image_only"), a.data_root)
        b_auto = ExampleBuilder(E.load_hf_processor(a.tokenizer_dir, "auto"), a.data_root)
        same_ids = same_px = same_grid = 0
        maxpx = 0.0
        for e in todo[:24]:
            x, y = b_img.build(e)["inputs"], b_auto.build(e)["inputs"]
            same_ids += int(torch.equal(x["input_ids"], y["input_ids"]))
            same_grid += int(torch.equal(x["image_grid_thw"], y["image_grid_thw"]))
            if x["pixel_values"].shape == y["pixel_values"].shape:
                d = float((x["pixel_values"].float() - y["pixel_values"].float()).abs().max())
                maxpx = max(maxpx, d)
                same_px += int(d == 0.0)
        par = {"checked": 24, "auto_impl": type(b_auto.processor).__name__, "image_only_impl": type(b_img.processor).__name__,
               "same_input_ids": same_ids, "same_grid": same_grid, "same_pixels": same_px, "max_abs_pixel_diff": maxpx}
    except Exception as exc:  # noqa: BLE001
        par = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    print(f"B1PRIME_PROCESSOR_PARITY {json.dumps(par)}", flush=True)
    n_rows = len(first)
    lens = [r["len"] for r in res if "len" in r]
    print(f"B1PRIME_EXAMPLES distinct_rows={n_rows} phase1_sample={len(sample1)} built={len(res) - len(bad)} bad={len(bad)} "
          f"max_seq={max(lens) if lens else None} min_seq={min(lens) if lens else None} bad_examples={json.dumps(bad[:5])}",
          flush=True)
    ok = (not bad) and n_rows == a.expect_rows
    print(f"B1PRIME_EXAMPLES_{'OK' if ok else 'FAIL'} rows={n_rows}", flush=True)
    return 0 if ok else 3


def cmd_validviews(a: argparse.Namespace) -> int:
    """Scheduled samples whose 16 selected anchors include a view with invalid pose/depth (Spatial-V2 zeroes and
    attention-masks such views through `view_mask`; B1' would show them). Informational: prints the counts."""
    from b1prime.schedule import build_stage2_k1, valid_joint_flags

    k1 = build_stage2_k1(Path(a.data_root), Path(a.rows), Path(a.tokenizer_dir))
    rec_by = {r.canonical: r for r in k1.records}
    vj: Dict[str, Any] = {}
    out: Dict[str, Any] = {}
    for ph in (1, 2):
        n = n_bad = n_views_bad = 0
        ex: List[Any] = []
        for l in open(Path(a.schedule_dir) / f"schedule_p{ph}.jsonl", encoding="utf-8"):
            if not l.strip():
                continue
            e = json.loads(l)
            c = e["canonical"]
            if c not in vj:
                vj[c] = valid_joint_flags(rec_by[c])
            inval = [f for f in e["frame_ids"] if not bool(vj[c][f])]
            n += 1
            if inval:
                n_bad += 1
                n_views_bad += len(inval)
                if len(ex) < 5:
                    ex.append((e["row_id"], e["step"], inval))
        out[str(ph)] = {"samples": n, "samples_with_invalid_view": n_bad, "invalid_views": n_views_bad, "examples": ex}
    print(f"B1PRIME_VALIDVIEWS {json.dumps(out)}", flush=True)
    return 0


def cmd_b0keys(a: argparse.Namespace) -> int:
    from transformers import AutoConfig, AutoModelForImageTextToText

    from spatial_v2 import eval_7bench_qa as E

    from b1prime.train_b1prime import LM_TRAINABLE_EXPECTED, lm_param_groups, ref_dtypes

    b0 = Path(a.b0_dir)
    cfg = AutoConfig.from_pretrained(str(b0), local_files_only=True)
    with torch.device("meta"):
        m = AutoModelForImageTextToText.from_config(cfg)
    names = set(m.state_dict().keys())
    ref = ref_dtypes(b0)
    missing_in_ref = sorted(names - set(ref))
    ref_only = sorted(set(ref) - names)
    for p in m.parameters():
        p.requires_grad_(True)
    for p in m.model.visual.parameters():
        p.requires_grad_(False)
    n_tr = sum(p.numel() for p in m.parameters() if p.requires_grad)
    groups = lm_param_groups(m, 2e-6, 0.01)
    gs = {g["name"]: sum(p.numel() for p in g["params"]) for g in groups}
    dts: Dict[str, int] = {}
    for k in names & set(ref):
        dts[ref[k]] = dts.get(ref[k], 0) + 1
    print(f"B1PRIME_B0KEYS class={type(m).__name__} model_tensors={len(names)} ref_tensors={len(ref)} "
          f"model_not_in_ref={len(missing_in_ref)} {missing_in_ref[:5]} ref_only={len(ref_only)} {ref_only[:3]} "
          f"ref_dtypes={json.dumps(dts)}", flush=True)
    print(f"B1PRIME_B0TRAINABLE lm_trainable={n_tr} expected={LM_TRAINABLE_EXPECTED} groups={json.dumps(gs)}", flush=True)
    ok = not missing_in_ref and n_tr == LM_TRAINABLE_EXPECTED
    print(f"B1PRIME_B0KEYS_{'OK' if ok else 'FAIL'}", flush=True)
    return 0 if ok else 3


def cmd_tinymodel(a: argparse.Namespace) -> int:
    import shutil

    from transformers import AutoConfig, Qwen3_5ForConditionalGeneration

    src, d = Path(a.b0_dir), Path(a.out)
    d.mkdir(parents=True, exist_ok=True)
    for n in ("preprocessor_config.json", "video_preprocessor_config.json", "tokenizer.json", "tokenizer_config.json",
              "chat_template.jinja", "vocab.json", "merges.txt", "generation_config.json"):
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
    print(f"B1PRIME_TINY dir={d} files={sorted(p.name for p in d.iterdir())}", flush=True)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("examples")
    e.add_argument("--schedule-dir", required=True)
    e.add_argument("--data-root", required=True)
    e.add_argument("--tokenizer-dir", required=True)
    e.add_argument("--procs", type=int, default=14)
    e.add_argument("--phase1-sample", type=int, default=200)
    e.add_argument("--expect-rows", type=int, default=7289)
    v = sub.add_parser("validviews")
    v.add_argument("--schedule-dir", required=True)
    v.add_argument("--data-root", required=True)
    v.add_argument("--rows", required=True)
    v.add_argument("--tokenizer-dir", required=True)
    k = sub.add_parser("b0keys")
    k.add_argument("--b0-dir", required=True)
    t = sub.add_parser("tinymodel")
    t.add_argument("--b0-dir", required=True)
    t.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    return {"examples": cmd_examples, "validviews": cmd_validviews, "b0keys": cmd_b0keys, "tinymodel": cmd_tinymodel}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
