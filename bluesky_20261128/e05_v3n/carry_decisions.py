#!/usr/bin/env python3
"""Carry run1 decisions into run2 only where the re-mined row has the identical referent set (instance-0 fix)."""
import json, sys
from pathlib import Path
old_run, new_run, cands_dirs = Path(sys.argv[1]), Path(sys.argv[2]), [Path(p) for p in sys.argv[3:]]
sig = {}
for d in cands_dirs:
    for f in d.glob("cands_*.jsonl"):
        for l in f.read_text().splitlines():
            if l.strip():
                r = json.loads(l)
                sig[r["row_id"]] = sorted((x["instance_id"], x["best_frame"]) for x in r["referents"])
old_sig = {}
for d in (Path("mine_c24"), Path("mine_chiral")):
    for f in d.glob("cands_*.jsonl"):
        for l in f.read_text().splitlines():
            if l.strip():
                r = json.loads(l)
                old_sig[r["row_id"]] = sorted((x["instance_id"], x["best_frame"]) for x in r["referents"])
new_run.mkdir(parents=True, exist_ok=True)
kept = dropped = 0
with (new_run / "decisions.jsonl").open("w") as fh:
    for l in (old_run / "decisions.jsonl").read_text().splitlines():
        if not l.strip():
            continue
        d = json.loads(l)
        if d["row_id"] in sig and sig[d["row_id"]] == old_sig.get(d["row_id"]):
            fh.write(l + "\n"); kept += 1
        else:
            dropped += 1
(new_run / "vis_results.jsonl").write_bytes((old_run / "vis_results.jsonl").read_bytes())
print({"carried": kept, "not_carried": dropped})
