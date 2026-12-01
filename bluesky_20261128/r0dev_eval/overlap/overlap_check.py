import hashlib, json, re, sys
from pathlib import Path
excl, k1man, e05, scenes_f, out = sys.argv[1:6]
scenes = [l.strip() for l in open(scenes_f) if l.strip()]          # scannetpp/<id>
ids = [s.split("/", 1)[1] for s in scenes]
rep = {}
# 1. guard's exclusion dir digest (same recipe as Stage2RoomExclusionGuard._compute_excl_dir_sha256)
h = hashlib.sha256()
for f in ("R0_ROOMS.txt", "dev_scene_exclusions.json", "benchmark_scene_exclusions.json", "WITHHELD_ROOMS_80.json", "K1_SPLIT.json"):
    h.update(f"{f}:{hashlib.sha256(Path(excl, f).read_bytes()).hexdigest()}\n".encode())
rep["excl_dir_sha256"] = h.hexdigest()
rep["excl_dir_matches_CANONICAL_K1_EXCL_DIR_SHA256"] = rep["excl_dir_sha256"] == "0285de23c752026222724bf8c61a356a33ef55054ab0d91a7e5b10d83fd305b8"
r0 = {l.strip() for l in Path(excl, "R0_ROOMS.txt").read_text().splitlines() if l.strip()}
rep["R0_ROOMS_n"] = len(r0)
rep["r0dev_scenes_in_R0_ROOMS"] = sum(1 for s, i in zip(scenes, ids) if s in r0 or i in r0)
# R0-dev vs the other guard lists (would mean R0-dev overlaps dev-S1 / benchmarks / withheld / K1-heldout)
for f in ("dev_scene_exclusions.json", "benchmark_scene_exclusions.json", "WITHHELD_ROOMS_80.json", "K1_SPLIT.json"):
    txt = Path(excl, f).read_text()
    rep[f"r0dev_ids_found_in_{f}"] = sorted(i for i in ids if i in txt)
# 2. K1 manifest a40fbc19 (Stage-2/3 geometry + QA capture join): raw-text search for each room id
t = Path(k1man).read_text()
rep["k1_manifest_sha256"] = hashlib.sha256(t.encode()).hexdigest()
rep["r0dev_ids_found_in_k1_manifest"] = sorted(i for i in ids if i in t)
# 3. E05 v2 QA rows (Stage-2/3 QA stream)
t = Path(e05).read_text()
rep["e05_v2_sha256"] = hashlib.sha256(t.encode()).hexdigest()
rep["e05_v2_rows"] = t.count("\n")
rep["r0dev_ids_found_in_e05_v2"] = sorted(i for i in ids if i in t)
json.dump(rep, open(out, "w"), indent=1)
print(json.dumps(rep))
