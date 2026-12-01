# Keeps only row_id, canonical_scene, canonical_room from E05 rows (stdin -> argv[1]).
import json, sys, hashlib
h = hashlib.sha256(); n = 0
with open(sys.argv[1], "w") as f:
    for line in sys.stdin.buffer:
        h.update(line)
        if not line.strip(): continue
        r = json.loads(line); n += 1
        f.write(json.dumps({k: r.get(k) for k in ("row_id", "canonical_scene", "canonical_room")}) + "\n")
print(sys.argv[1], n, h.hexdigest())
