#!/usr/bin/env bash
# Lane nav_explore_1201: package a staged code tree as a code tar (same layout as the debug tars: work_nav_e2e_vla/ at
# the root, owner root), write its sha256 file, and keep two diffs: vs the corrected-frame debug build (code_dbg3) and
# vs the repository copy restricted to the staged files. Writes only under stage/nav_explore/. No deletion.
# Usage: build_tar.sh <code_dir_name e.g. code_x1> <tar_basename e.g. nav_e2e_code_v4_navx1>
set -euo pipefail
S=/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_explore
CODE="$1"; NAME="$2"
R=/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla
B=/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/debug_nav_v4/code_dbg3/work_nav_e2e_vla
cd "${S}/${CODE}"
# refuse stray bytecode or editor files in the tree
if find work_nav_e2e_vla -name '__pycache__' -o -name '*.pyc' -o -name '*~' | grep -q .; then echo "stray files in tree" >&2; exit 2; fi
diff -ruN "${B}" work_nav_e2e_vla > "${S}/${NAME}_vs_dbg3.diff" || true
: > "${S}/${NAME}_vs_repo.diff"
for f in $(cd work_nav_e2e_vla && find . -type f | sort); do
  diff -uN "${R}/${f#./}" "work_nav_e2e_vla/${f#./}" >> "${S}/${NAME}_vs_repo.diff" || true
done
tar --owner=root --group=root --sort=name -cf - work_nav_e2e_vla | zstd -q -19 -o "${S}/${NAME}.tar.zst" -f
( cd "${S}" && sha256sum "${NAME}.tar.zst" > "${NAME}.tar.zst.sha256" )
cat "${S}/${NAME}.tar.zst.sha256"
echo "files: $(zstd -dc "${S}/${NAME}.tar.zst" | tar -tf - | wc -l); diff vs dbg3: $(grep -c '^diff ' "${S}/${NAME}_vs_dbg3.diff") files, $(wc -l < "${S}/${NAME}_vs_dbg3.diff") lines; vs repo: $(wc -l < "${S}/${NAME}_vs_repo.diff") lines"
