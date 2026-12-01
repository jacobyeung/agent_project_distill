"""Build the fixed 1,000-item R0-dev subset for the T4(iv) slot-use check, and an empty dev_twins file.

Rule (design_s3_redo_v2.md section 5.5 (iv)): "the items with the lowest sha256("slot subset v1|" + qid)".
qid = the `qid` field of the evaluation manifest `r0_dev.jsonl` (form `r0_dev:r0_<hex>`, duplicates suffixed `.1`/`.2`),
i.e. the key eval_7bench_qa.py and eval_g3_gate.py use for every prediction row. The rule reads item ids only,
never answers. Rows keep manifest order (eval_g3_gate.py evaluates items in file order).

Usage: python3 -B -I make_slot_subset.py <r0_dev.jsonl> <out_dir>
Writes <out_dir>/slot_subset_v1.jsonl (+ .sha256), slot_subset_v1_qids.txt, dev_twins_empty.jsonl (+ .sha256).
"""
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

SUBSET_SALT = "slot subset v1|"  # design 5.5 (iv)
SUBSET_N = 1000                  # design 5.5 (iv): "a fixed 1,000-item R0-dev subset"


def key(qid: str) -> str:
    return hashlib.sha256((SUBSET_SALT + qid).encode("utf-8")).hexdigest()


def main() -> None:
    src, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    lines = [l for l in src.read_text(encoding="utf-8").splitlines() if l.strip()]
    rows = [json.loads(l) for l in lines]
    qids = [str(r["qid"]) for r in rows]
    assert len(qids) == len(set(qids)) == 2169, (len(qids), len(set(qids)))
    chosen = set(sorted(qids, key=key)[:SUBSET_N])
    sub_lines = [l for l, q in zip(lines, qids) if q in chosen]
    assert len(sub_lines) == SUBSET_N
    p = out / "slot_subset_v1.jsonl"
    for path, text in ((p, "".join(l + "\n" for l in sub_lines)), (out / "dev_twins_empty.jsonl", "")):
        if path.exists():
            assert path.read_text(encoding="utf-8") == text, f"{path} exists with different content"
        else:
            path.write_text(text, encoding="utf-8")
        h = hashlib.sha256(path.read_bytes()).hexdigest()
        (out / (path.name + ".sha256")).write_text(f"{h}  {path.name}\n")
        print(path.name, h)
    (out / "slot_subset_v1_qids.txt").write_text("".join(q + "\n" for q in sorted(chosen)))
    cats = Counter(json.loads(l)["category"] for l in sub_lines)
    print("source_sha256", hashlib.sha256(src.read_bytes()).hexdigest())
    print("per_category", dict(sorted(cats.items())))
    print("lettered", sum(1 for l in sub_lines if json.loads(l).get("options")))
    print("max_key_in_subset", max(key(q) for q in chosen))


if __name__ == "__main__":
    main()
