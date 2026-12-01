# Prints only key names (and nested media key names) of a jsonl stream; never values.
import json, sys, collections
top = collections.Counter(); med = collections.Counter(); n = 0
for line in sys.stdin:
    if not line.strip(): continue
    r = json.loads(line); n += 1
    top.update(r.keys())
    m = r.get("media")
    if isinstance(m, dict): med.update(m.keys())
print(json.dumps({"rows": n, "top_keys": dict(top), "media_keys": dict(med)}))
