"""G1 slice builder (lane debug_s3_qa_gap): fixed, answer-blind slice of vsi5130 + full dsi for the Stage-2 parent eval.

Selection never reads gold: within each vsi5130 category the items are ordered by
sha256("debug_s3_qa_gap slice v1|" + qid) and the first K are kept (K per category below, fixed before any run).
Lines are copied byte-for-byte from the official normalized manifests (sha256 = GCS sidecars), so the official
scorer scores them exactly as in the full runs. dsi is copied whole (1,000 items).
Outputs: manifests/vsi5130.jsonl, manifests/dsi.jsonl, *.sha256 sidecars (`<sha>  <name>`, the form the eval
launcher checks with `sha256sum -c`), slice_qids.json.
"""
import hashlib
import json
from collections import defaultdict
from pathlib import Path

SRC = Path("/scratch/jjyeung/stage3_eval_assets")
OUT = Path(__file__).resolve().parent / "manifests"
SRC_SHA = {"vsi5130": "83302918eadb9ce668516efa81bd67c056aa59ef32420a0abb9ce520edee2465",
           "dsi": "ccc9e0f2d9922597194cd307fb2d0764786b214877bf97ffd738b5ee7dd0a08a"}
K_VSI = {
    "object_counting": 200,
    "room_size_estimation": 150,
    "object_size_estimation": 200,
    "object_abs_distance": 150,
    "object_rel_distance": 150,
    "obj_appearance_order": 120,
    "object_rel_direction_easy": 80,
    "object_rel_direction_medium": 100,
    "object_rel_direction_hard": 100,
    "route_planning": 80,
}
SALT = "debug_s3_qa_gap slice v1|"


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    summary = {"salt": SALT, "k_vsi5130": K_VSI, "files": {}}
    for bm in ("vsi5130", "dsi"):
        raw = (SRC / f"{bm}.jsonl").read_bytes()
        assert sha256_bytes(raw) == SRC_SHA[bm], f"{bm} source manifest changed"
        lines = [l for l in raw.decode("utf-8").splitlines() if l.strip()]
        if bm == "dsi":
            keep = lines
        else:
            by_cat = defaultdict(list)
            for l in lines:
                d = json.loads(l)
                by_cat[d["category"]].append((sha256_bytes((SALT + d["qid"]).encode()), d["qid"], l))
            assert set(by_cat) == set(K_VSI), sorted(by_cat)
            keep = []
            for c, k in K_VSI.items():
                keep.extend(l for _, _, l in sorted(by_cat[c])[:k])
        body = ("\n".join(keep) + "\n").encode("utf-8")
        (OUT / f"{bm}.jsonl").write_bytes(body)
        sha = sha256_bytes(body)
        (OUT / f"{bm}.jsonl.sha256").write_text(f"{sha}  {bm}.jsonl\n")
        qids = [json.loads(l)["qid"] for l in keep]
        summary["files"][bm] = {"n": len(keep), "sha256": sha, "qids": qids}
        print(bm, len(keep), sha)
    (OUT.parent / "slice_qids.json").write_text(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
