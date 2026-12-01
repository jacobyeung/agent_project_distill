#!/usr/bin/env bash
# Lane spatial_v2_v11/nav_v5_onpolicy_test: builds the 56-training-scene asset tar on trinity-2-28 local /scratch
# (CPU only) and uploads it, throttled to 7 MB/s, to a NEW GCS object. Run as: ssh trinity-2-28 'bash -s' < this file.
# Contains: navrun code + configs, the train_10pct_s0 list, raw R2R-CE train episodes, and the 56 training scenes
# (train_10pct_s0 scenes minus the 5 held-out train_cal_dev scenes). No val_unseen / test scene, no train_cal_dev scene.
# No deletion of any kind. Refuses to overwrite an existing GCS object.
set -euo pipefail
export CUDA_VISIBLE_DEVICES="" PYTHONDONTWRITEBYTECODE=1
export CLOUDSDK_STORAGE_PROCESS_COUNT=1 CLOUDSDK_STORAGE_THREAD_COUNT=1 CLOUDSDK_STORAGE_PARALLEL_COMPOSITE_UPLOAD_ENABLED=False
OUT=/scratch/jjyeung/nav_v5_assets_20261201
mkdir -p "$OUT"
B=/scratch/jjyeung/preserved_20261128/b15_vla
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
DST=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_v5/assets
F=r2rce_train56_onpolicy_assets_v5.tar.zst
T="$OUT/$F"
SC="17DRP5sb8fy 1pXnuDYAj8r 29hnd4uzFmX 2n8kARJN3HM 5LpN3gDmAk7 759xd9YjKW5 82sE5b5pLXE 8WUmhLawc2A B6ByNegPMKs D7G3Y4RVNrH D7N2EKCX4Sj E9uDoFAP3SH EDJbREhghzL GdvgFV5R1Z5 HxpKQynjfin JF19kD82Mey JeFG25nYj2p JmbYfDe2QKZ PX4nDJXEHrG Pm6F8kyY3z2 PuKPg4mmafe S9hNv5qa7GM SN83YJsR3w2 ULsKaCPVFJR Uxmj2M2itWa V2XKFyX4ASd VVfe2KiqLaN Vvot9Ly1tCj VzqfbhrpDEA XcA2TqTSSAj YmJkqBEsHnH ZMojNkEp431 aayBHfsNo7d ac26ZMwG7aT b8cTxDM8gDG cV4RVeZvu5T dhjEzFoUFzH e9zR4mvMWw7 gTV8FGcVJC9 gZ6f7yhEvPG i5noydFURQK jh4fc5c5qoQ kEZ7cmS4wCh mJXqzFtmKg4 p5wJjkQkbXX pRbA3pwrgk9 qoiz87JEwZ2 r1Q1Z4BcV1o r47D5H71a5s rPc6DW4iMge s8pcmisQ38h sKLMLpTHeUy sT4fr6TAbpF uNb9QFRL6hY ur6pFq6Qu1A vyrNrziPKCB"
N=0; SA=""
for s in $SC; do
  case " 1LXtFkjw3qL 5q7pvUzZiYa 7y3sRwLe3Va VFuaQ6m2Qom VLzqgDo317F " in *" $s "*) echo "FATAL train_cal_dev scene $s" >&2; exit 2;; esac
  [ -f "$B/navrun_inputs/scenes/mp3d/$s/$s.glb" ] && [ -f "$B/navrun_inputs/scenes/mp3d/$s/$s.navmesh" ] || { echo "FATAL missing scene $s" >&2; exit 2; }
  SA+=" navrun_inputs/scenes/mp3d/$s"; N=$((N + 1))
done
[ "$N" -eq 56 ] || { echo "FATAL scene count $N" >&2; exit 2; }
if $G storage ls "$DST/$F" >/dev/null 2>&1; then echo "FATAL $DST/$F exists" >&2; exit 3; fi
echo "[build] $(date -u +%FT%TZ) start"
tar -cf - -C "$B" --numeric-owner --owner=0 --group=0 --exclude=__pycache__ --exclude='*.pyc' \
  navrun/navrun navrun/configs navrun/pyproject.toml navrun/README.md \
  navrun/out/lists/train_10pct_s0.json \
  navrun_inputs/refs/r2r_vlnce/R2R_VLNCE_v1-3/train/train.json.gz $SA \
  | zstd -T8 -3 -q -f -o "$T"
cd "$OUT"
sha256sum "$F" > "$F.sha256"
zstd -dc "$F" | tar -tf - > "$F.list"; echo "list rc=${PIPESTATUS[*]}"
echo "[build] entries=$(wc -l < "$F.list") bytes=$(stat -c %s "$F") scenes=$(grep -cE 'scenes/mp3d/[^/]+/$' "$F.list")"
cat "$F.sha256"
echo "[upload] $(date -u +%FT%TZ) start (7 MB/s)"
pv -q -L 7m "$F" | $G storage cp - "$DST/$F"
$G storage cp "$F.sha256" "$DST/$F.sha256"
echo "BYTES local=$(stat -c %s "$F") remote=$($G storage ls -l "$DST/$F" | awk 'NR==1{print $1}')"
echo "[upload] $(date -u +%FT%TZ) DONE"
