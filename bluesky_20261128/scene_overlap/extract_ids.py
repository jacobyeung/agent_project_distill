# Reads a benchmark manifest jsonl on stdin; writes ONLY identifier fields, counted per scene.
# Fields read: scene_id, media.dataset, media.canonical_scene, media.take_uid, media.take_name.
# question/options/gold/answer fields are never accessed.
import json, sys, collections
out = sys.argv[1]
cnt = collections.Counter()
for line in sys.stdin:
    if not line.strip(): continue
    r = json.loads(line)
    m = r.get("media") or {}
    key = (str(r.get("scene_id", "")), str(m.get("dataset", "")), str(m.get("canonical_scene", "")),
           str(m.get("take_uid", "")), str(m.get("take_name", "")))
    cnt[key] += 1
with open(out, "w") as f:
    f.write("scene_id\tdataset\tcanonical_scene\ttake_uid\ttake_name\tn_items\n")
    for k, n in sorted(cnt.items()):
        f.write("\t".join(k) + f"\t{n}\n")
print(out, len(cnt), sum(cnt.values()))
