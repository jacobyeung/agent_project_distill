"""G1 self-checking dry run (CPU only, Trinity). Exit 0 only if every check passes.

Checks:
  1. Slice manifests: sidecar hashes, per-category counts, every line byte-identical to a line of the official
     manifest, unique qids, every qid present in the stored NEW / B0 / B1 predictions (for paired reads).
  2. The official loader (`eval_7bench_qa.load_items`, code tar sha256 159e269e) parses both files, splits gold
     out of `model_input`, and the subset needs `--allow-count-mismatch` (vsi5130 only).
  3. Stage-2 parent bundle on GCS: sidecar == dtype_manifest weights_sha256 == expected 5529a5a3...; the static
     checks of `verify_sealed_bundle` (weights_file name, da3_metric flags, teacher files, external tools, GDN count
     72) on the real metadata; the safetensors header (GCS range read, no weights download) has all 72 protected
     GatedDeltaNet tensors in F32 and no `da3_metric` key; tokenizer/ present.
  4. Uploaded slice manifests (if `--check-gcs-manifests`) match the local sidecars byte for byte.
"""
import argparse
import hashlib
import importlib.util
import json
import struct
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128")
CODE = W / "logs/s3_v11_final_codecheck/x/spatial_v2"
SRC = Path("/scratch/jjyeung/stage3_eval_assets")
G = "/scratch/jjyeung/gcloud_local/gcloud_orchard.sh"
S2_URI = "gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final/consolidated_bundle"
S2_SHA = "5529a5a3cf663e956210cb0927dbcc86b27595812e64df3537e83b9716f07385"
MANI_URI = "gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/debug_s3_qa_gap/g1_manifests_v1"
PRED = {
    "NEW": W / "logs/s3_v11_final_eval6/tar_x/out/merged_preds.jsonl",
    "B0b": W / "logs/b0_eval6_prefill_v1/receipts_tar/ex/out/merged_preds.jsonl",
    "B1b": W / "logs/b1_m544_eval6/receipts_tar/out/merged_preds.jsonl",
}
FAIL = []


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAIL.append(msg)


def gcs(*args, binary=False):
    r = subprocess.run([G, "storage", *args], capture_output=True, timeout=300)
    if r.returncode != 0:
        raise RuntimeError(f"gcloud storage {' '.join(args)} failed: {r.stderr.decode()[-400:]}")
    return r.stdout if binary else r.stdout.decode()


def load_eval_module():
    spec = importlib.util.spec_from_file_location("eval7_standalone", CODE / "eval_7bench_qa.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # @dataclass resolves its module through sys.modules
    spec.loader.exec_module(mod)  # top level imports only stdlib + numpy; relative imports live inside functions
    return mod


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check-gcs-manifests", action="store_true")
    args = ap.parse_args()
    summ = json.loads((HERE / "slice_qids.json").read_text())
    ev = load_eval_module()
    preds = {}
    for a, p in PRED.items():
        preds[a] = {json.loads(l)["qid"] for l in p.read_text().splitlines() if l.strip() and "_header" not in l}
    for bm in ("vsi5130", "dsi"):
        f = HERE / "manifests" / f"{bm}.jsonl"
        body = f.read_bytes()
        sha = hashlib.sha256(body).hexdigest()
        side = (HERE / "manifests" / f"{bm}.jsonl.sha256").read_text().split()
        check(side == [sha, f"{bm}.jsonl"], f"{bm}: sidecar matches file ({sha[:12]})")
        src_lines = set(l for l in (SRC / f"{bm}.jsonl").read_text().splitlines() if l.strip())
        lines = [l for l in body.decode().splitlines() if l.strip()]
        check(all(l in src_lines for l in lines), f"{bm}: all {len(lines)} lines byte-identical to official manifest lines")
        qids = [json.loads(l)["qid"] for l in lines]
        check(len(set(qids)) == len(qids), f"{bm}: qids unique")
        for a in PRED:
            check(set(qids) <= preds[a], f"{bm}: all slice qids present in stored {a} predictions")
        items = ev.load_items(f, benchmark=bm)
        check(len(items) == len(lines), f"{bm}: official load_items parsed {len(items)} items")
        leak = [it.qid for it in items if any(k in ev.GOLD_KEYS for k in it.model_input)]
        check(not leak, f"{bm}: no gold key in model_input")
        cats = Counter(it.category for it in items)
        print(f"     {bm} categories: {dict(sorted(cats.items()))}")
        if bm == "vsi5130":
            check(dict(cats) == summ["k_vsi5130"], "vsi5130: per-category counts equal the fixed K table")
            check(len(items) != ev.BENCHMARKS[bm]["expected_count"], "vsi5130: subset -> run needs --allow-count-mismatch (set in EVAL_EXTRA_ARGS)")
        else:
            check(len(items) == ev.BENCHMARKS[bm]["expected_count"], "dsi: full 1,000 items")
    # Stage-2 bundle metadata
    # Kept, never removed (no deletions in this project): each run writes its fetched metadata to a new dir.
    run_dir = HERE / "dry_check_runs" / time.strftime("%Y%m%dT%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=False)
    if True:
        td = run_dir
        for name in ("dtype_manifest.json", "model_config.json", "model_consolidated.safetensors.sha256"):
            (td / name).write_bytes(gcs("cat", f"{S2_URI}/{name}", binary=True))
        man = json.loads((td / "dtype_manifest.json").read_text())
        cfg = json.loads((td / "model_config.json").read_text())
        side = (td / "model_consolidated.safetensors.sha256").read_text().split()[0]
        check(man.get("weights_sha256") == S2_SHA and side == S2_SHA, f"S2 bundle: dtype_manifest + sidecar sha == {S2_SHA[:12]}")
        check(man.get("weights_file") == "model_consolidated.safetensors", "S2 bundle: weights_file name")
        bad_flags = [s for s in (man, man.get("extra_metadata") or {}, man.get("metrics") or {}, cfg, cfg.get("extra_metadata") or {})
                     if isinstance(s, dict) and s.get("da3_metric_exported") not in (None, False)]
        check(not bad_flags, "S2 bundle: da3_metric_exported is False/absent everywhere")
        check(cfg.get("requires_teacher_files") in (None, False) and man.get("requires_teacher_files") in (None, False), "S2 bundle: no teacher files at inference")
        check(cfg.get("external_tool_calls_at_inference") in (None, False), "S2 bundle: no external tool calls declared")
        gdn = dict(man.get("gated_deltanet_fp32_tensors") or {})
        check(int(man.get("gated_deltanet_fp32_count", -1)) == len(gdn) == 72 and not cfg.get("tiny", False), f"S2 bundle: GDN fp32 count 72 (manifest {len(gdn)})")
        head8 = gcs("cat", "-r", "0-7", f"{S2_URI}/model_consolidated.safetensors", binary=True)
        n = struct.unpack("<Q", head8)[0]
        check(0 < n < 64 * 1024 * 1024, f"S2 bundle: safetensors header length {n}")
        hdr = json.loads(gcs("cat", "-r", f"8-{8 + n - 1}", f"{S2_URI}/model_consolidated.safetensors", binary=True).decode())
        keys = [k for k in hdr if k != "__metadata__"]
        check(not [k for k in keys if "da3_metric" in k], f"S2 bundle: no da3_metric tensor among {len(keys)}")
        non_f32 = [k for k in gdn if k in hdr and hdr[k].get("dtype") != "F32"]
        missing = [k for k in gdn if k not in hdr]
        check(not non_f32 and not missing, "S2 bundle: all 72 protected GDN tensors present and F32 in the weights header")
        tok = gcs("ls", f"{S2_URI}/tokenizer/")
        check(("tokenizer.json" in tok) or ("tokenizer_config.json" in tok), "S2 bundle: tokenizer/ present")
    if args.check_gcs_manifests:
        if True:
            for name in ("vsi5130.jsonl", "vsi5130.jsonl.sha256", "dsi.jsonl", "dsi.jsonl.sha256"):
                b = gcs("cat", f"{MANI_URI}/{name}", binary=True)
                check(b == (HERE / "manifests" / name).read_bytes(), f"GCS {MANI_URI}/{name} == local")
    print(f"\nexpected eval time on 1 H100 at 0.63-0.66 s/item: {(1330 + 1000) * 0.63 / 60:.0f}-{(1330 + 1000) * 0.66 / 60:.0f} min "
          f"(+ ~8 min staging/load, ~1 min merge/upload) -> fits --time=01:00:00")
    print("RESULT:", "ALL CHECKS PASS" if not FAIL else f"{len(FAIL)} FAILED: {FAIL}")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
