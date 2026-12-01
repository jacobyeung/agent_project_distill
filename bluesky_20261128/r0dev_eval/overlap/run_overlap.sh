mkdir -p /scratch/jjyeung/r0dev_l2/overlap && cd /scratch/jjyeung/r0dev_l2/overlap
cat > overlap_check.py <<"PY_EOF"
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
PY_EOF
cat > r0dev_98_scenes.txt <<"S_EOF"
scannetpp/04d0dc245b
scannetpp/062e5a23a6
scannetpp/06bc6d1b24
scannetpp/06bd2cf800
scannetpp/0796447f4b
scannetpp/0a5c013435
scannetpp/0a7cc12c0e
scannetpp/0f25f24a4f
scannetpp/0fa1fdd47b
scannetpp/104acbf7d2
scannetpp/193672f661
scannetpp/1cefb55d50
scannetpp/25bde9e167
scannetpp/281bc17764
scannetpp/2ab7bea148
scannetpp/30966f4c6e
scannetpp/324d07a5b3
scannetpp/33f78338cd
scannetpp/35050f41c5
scannetpp/3549335582
scannetpp/37ea1c52f0
scannetpp/39705fbdf1
scannetpp/39e6ee46df
scannetpp/3e7e4b07c4
scannetpp/3ee9d33aef
scannetpp/4318f8bb3c
scannetpp/4423a61d09
scannetpp/45ba9ea301
scannetpp/4610b2104c
scannetpp/46638cfd0f
scannetpp/49789448b8
scannetpp/49fe768553
scannetpp/4ea827f5a1
scannetpp/4f341f3af0
scannetpp/504cf57907
scannetpp/50809ea0d8
scannetpp/511061232
scannetpp/523657b4d0
scannetpp/54b6127146
scannetpp/61adeff7d5
scannetpp/6248c6742d
scannetpp/64672b5bf5
scannetpp/646af5e14b
scannetpp/69e56cf0f8
scannetpp/6b19334aeb
scannetpp/7104910700000
scannetpp/712b9ae775
scannetpp/736536044
scannetpp/755c495a31
scannetpp/77b40ce601
scannetpp/781f5de0a8
scannetpp/7efa3f6b1b
scannetpp/85dc2702b7
scannetpp/8d563fc2cc
scannetpp/8de35c04a3
scannetpp/928c9da20c
scannetpp/95450f0c4e
scannetpp/99010a8938
scannetpp/9cfea269dd
scannetpp/a05ee63164
scannetpp/a31b2ef388
scannetpp/aad55d46ad
scannetpp/ab046f8faf
scannetpp/ab61802aec
scannetpp/ac250f0ead
scannetpp/b0fe0c610f
scannetpp/ba3f266e19
scannetpp/bb0ad8a081
scannetpp/bd9305480d
scannetpp/c085ff3df4
scannetpp/c0da8f4a4d
scannetpp/c0f5742640
scannetpp/c4aaedcfd1
scannetpp/c601466b77
scannetpp/c8d099ecd8
scannetpp/c8f2218ee2
scannetpp/cbd4b3055e
scannetpp/cc5ea8026c
scannetpp/cd0b6082d2
scannetpp/ce12db9e81
scannetpp/cec8312f4e
scannetpp/d054227009
scannetpp/d1f82299d0
scannetpp/d551dac194
scannetpp/d61691f945
scannetpp/da1df716a5
scannetpp/dbd2a5961f
scannetpp/defd3457db
scannetpp/e3ecd49e2b
scannetpp/e4fb2a623b
scannetpp/eab5494dca
scannetpp/ef18cf0708
scannetpp/ef25276c25
scannetpp/f1efd25854
scannetpp/f25f5e6f63
scannetpp/f847086d15
scannetpp/faec2f0468
scannetpp/fe5fe0a8a4
S_EOF
[ -f e05_v2_all_verified.jsonl ] || { /scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage cp gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/e05_v2_all_verified.jsonl gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/e05_v2_all_verified.jsonl.sha256 . 2>&1 | tail -1; }; sha256sum -c e05_v2_all_verified.jsonl.sha256
python3 -I overlap_check.py /scratch/jjyeung/orch_n30/nvkey1/work/excl /scratch/jjyeung/orch_n30/k1_ops3/work/manifest_v2/a40fbc19.json e05_v2_all_verified.jsonl r0dev_98_scenes.txt overlap.json
