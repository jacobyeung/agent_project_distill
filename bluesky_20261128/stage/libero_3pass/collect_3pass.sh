#!/usr/bin/env bash
# Collect the K-path (B0/B1) passes of the three-pass LIBERO protocol from GCS and write the analysis manifest.
# usage: bash stage/libero_3pass/collect_3pass.sh <out_dir>   (run on trinity-2-18 from bluesky_20261128/)
# For every line of logs/libero_3pass/pass_submissions.txt it downloads <out>/eval and <out>/logs/{client_seed.txt,
# final_counts.txt} (small files, about 1 MB per pass) into <out_dir>/<tag>/ and writes <out_dir>/manifest_k.json with one
# entry per (arm, suite, seed): the attempt whose final_counts.txt shows the full cell (376/376 rows or 500/500 rows).
# N passes (adapter or S route) are appended to the manifest by their own collector before analyze_3pass.py --mode final.
# Read-only on GCS; writes only under <out_dir>.
set -uo pipefail
cd /scratch/jjyeung/orch_home_distill/bluesky_20261128 || exit 2
D="${1:?out dir}"
# a fresh directory only: stale files from an earlier collection must never mix with this one
if [ -e "${D}" ] && [ -n "$(ls -A "${D}" 2>/dev/null)" ]; then echo "COLLECT_FAIL ${D} exists and is not empty; use a new directory"; exit 2; fi
mkdir -p "${D}"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
grep -oE 'tag=[a-z0-9_]+ job=[0-9]+ .* out=[^ ]+' logs/libero_3pass/pass_submissions.txt | while read -r t j _rest; do
  tag=${t#tag=}; out=$(printf '%s\n' "${_rest}" | grep -oE 'out=[^ ]+' | sed 's/^out=//')
  [ -n "${out}" ] || continue
  mkdir -p "${D}/${tag}/logs"
  "${G}" storage cp -r "${out}/eval" "${D}/${tag}/" > "${D}/${tag}/cp_eval.log" 2>&1 || echo "COLLECT_WARN ${tag}: no eval/ under ${out}"
  for f in client_seed.txt final_counts.txt; do "${G}" storage cp "${out}/logs/${f}" "${D}/${tag}/logs/" > /dev/null 2>&1 || echo "COLLECT_WARN ${tag}: no logs/${f} under ${out}"; done
done
"${PY}" -B -I - "${D}" <<'PY'
import glob, json, os, re, sys
D = sys.argv[1]
best, notes, dups = {}, [], []
for tagdir in sorted(glob.glob(os.path.join(D, "b[01]_s*_*_a*"))):
    tag = os.path.basename(tagdir)
    m = re.fullmatch(r"(b[01])_s(\d+)_(plus|spatial)_a(\d+)", tag)
    if not m:
        continue
    arm, seed, suite, att = m.group(1).upper(), int(m.group(2)), m.group(3), int(m.group(4))
    cell = "step_10000_plus/plus_camera_libero_spatial" if suite == "plus" else "step_10000/libero_spatial"
    n_exp = 376 if suite == "plus" else 500
    fc = os.path.join(tagdir, "logs", "final_counts.txt")
    txt = open(fc).read() if os.path.exists(fc) else ""
    mm = re.search(r"(\d+)/(\d+)", txt)
    full = bool(mm) and int(mm.group(2)) == n_exp and len(glob.glob(os.path.join(tagdir, "eval", cell, "w*.jsonl"))) > 0
    rows = sum(1 for f in glob.glob(os.path.join(tagdir, "eval", cell, "w*.jsonl")) for l in open(f) if l.strip())
    notes.append(f"{tag}: final_counts={txt.strip()!r} rows={rows} full={full and rows == n_exp}")
    if full and rows == n_exp:
        key = (arm, suite, seed)
        if key in best:
            dups.append(f"TWO complete attempts for {key}: {best[key]['dir']} and {tag}")
        best[key] = {"arm": arm, "suite": suite, "seed": seed, "dir": os.path.join(tagdir, "eval", cell),
                     "seed_file": os.path.join(tagdir, "logs", "client_seed.txt")}
print("\n".join(notes))
if dups:
    print("COLLECT_FAIL " + "; ".join(dups) + " (protocol: one complete attempt per arm, suite and seed; resolve before analysis)")
    sys.exit(2)
json.dump(list(best.values()), open(os.path.join(D, "manifest_k.json"), "w"), indent=1)
print(f"COLLECT_DONE {len(best)} complete K passes -> {os.path.join(D, 'manifest_k.json')}")
PY
