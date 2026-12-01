"""Convert R0-dev questions (r0gen-v2, sha b4e278f2...) to the eval_7bench_qa normalized manifest `r0_dev.jsonl`.

Media: 32 explicit frame paths per item, relative to the launcher's media root, as packed in r0_dev_frames.tar
(`r0_dev_frames/scannetpp/<scene>/<frame:06d>.png`), with per-anchor timestamps in seconds (frame_index / fps).
Gold goes only to `gold`; `gt` (instance ids) and other generator fields are dropped.
"""
import collections, hashlib, json, sys

SRC_SHA = "b4e278f242e143d8ee66fa527449c7e02fad753bbbb528bd0c31fb9e47aea181"
src, dst = sys.argv[1], sys.argv[2]
raw = open(src, "rb").read()
assert hashlib.sha256(raw).hexdigest() == SRC_SHA, "source sha mismatch"
rows = [json.loads(l) for l in raw.decode().splitlines() if l.strip()]
assert len(rows) == 2169
dup = {q for q, n in collections.Counter(r["qid"] for r in rows).items() if n > 1}
seen = collections.Counter()
out = []
for r in rows:
    assert r["r0_split"] == "R0-dev" and r["dataset"] == "scannetpp" and r["num_frames"] == 32 and len(r["frame_indices"]) == 32
    q = r["qid"]
    if q in dup:  # two appearance-order qids occur twice with different option orders: suffix by occurrence
        seen[q] += 1
        q = f"{q}.{seen[q]}"
    fps = float(r["fps"])
    opts = list(r["options"]) or None
    out.append({
        "qid": f"r0_dev:{q}",
        "benchmark": "r0_dev",
        "category": r["question_type"],
        "answer_type": "mcq" if opts else "numeric",
        "gold": str(r["answer"]),
        "options": opts,
        "label_set": None,
        "question": r["question"],
        "scene_id": f"scannetpp/{r['scene']}",
        "media": {
            "dataset": "scannetpp",
            "fps": fps,
            "frame_paths": [f"r0_dev_frames/scannetpp/{r['scene']}/{f:06d}.png" for f in r["frame_indices"]],
            "timestamps": [round(f / fps, 6) for f in r["frame_indices"]],
        },
    })
assert len({o["qid"] for o in out}) == 2169
with open(dst, "w", encoding="utf-8") as f:
    for o in out:
        f.write(json.dumps(o, sort_keys=True) + "\n")
print(json.dumps({"n": len(out), "dup_qids_suffixed": sorted(dup), "categories": dict(collections.Counter(o["category"] for o in out)),
                  "answer_types": dict(collections.Counter(o["answer_type"] for o in out))}))
