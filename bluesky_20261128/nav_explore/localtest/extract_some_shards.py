"""Stream the training shard tar from stdin; write index.json filtered to the named episode ids and their npz files."""
import io, json, sys, tarfile
from pathlib import Path
out = Path(sys.argv[1]); want = set(sys.argv[2].split(","))
index = None
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as tf:
    for m in tf:
        if not m.isfile():
            continue
        base = m.name.rsplit("/", 1)[-1]
        if base == "index.json":
            index = json.loads(tf.extractfile(m).read().decode())
        elif base == "DONE.json":
            (out / "DONE.json").write_bytes(tf.extractfile(m).read())
        elif base.startswith("ep_") and base[3:-4] in want:
            (out / "episodes" / base).write_bytes(tf.extractfile(m).read())
index["episodes"] = [e for e in index["episodes"] if str(e["episode_id"]) in want]
(out / "index.json").write_text(json.dumps(index, indent=1))
print("kept", [e["episode_id"] for e in index["episodes"]])
