#!/bin/bash
# Lane debug_libero_env_shift, job A (CPU-only, preempt): does the rebuilt simulator reproduce the original environment's
# physics and pixels, and does restoring the original renderer (conda-forge mesalib 24.0.7 OSMesa) or the original cv2
# flavour change that? Writes only under /tmp and GCS_OUT / LIVE. Reads /project read-only. Never touches /home.
#   usage: job_render_parity.sh CODE_DIR GCS_OUT LIVE_URI
set -uo pipefail
CODE=$1 GCS_OUT=$2 LIVE=$3
J=/tmp/dbg_${SLURM_JOB_ID:-local$$}; VR=/project/community/jjyeung/45e92888780e
K=$CODE/kit D=$CODE/dbg REF=$CODE/ref O=$J/out
mkdir -p $O $J/{home,tmp,run,cache/{xdg,mpl,uv,mesa,pkgs},logs/vla,ovl,mm}
export HOME=$J/home TMPDIR=$J/tmp XDG_CACHE_HOME=$J/cache/xdg MPLCONFIGDIR=$J/cache/mpl UV_CACHE_DIR=$J/cache/uv PIP_CACHE_DIR=$J/cache/uv
export MESA_SHADER_CACHE_DIR=$J/cache/mesa PYTHONDONTWRITEBYTECODE=1 UV_PYTHON_DOWNLOADS=never UV_NO_PROGRESS=1 UV_HTTP_TIMEOUT=60
export CONDA_PKGS_DIRS=$J/cache/pkgs MAMBA_ROOT_PREFIX=$J/mamba TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1 PYTHONNOUSERSITE=1
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 WANDB_MODE=disabled TOKENIZERS_PARALLELISM=false VLA_LOG_DIR=$J/logs/vla
export NUMBA_CACHE_DIR=$J/cache/numba   # robosuite's numba cache would otherwise land beside its source on /project
unset PYTHONPATH PYTHONHOME MUJOCO_GL PYOPENGL_PLATFORM LIBERO_CONFIG_PATH LIBERO_HOME
LOG=$O/job.log
log() { echo "$(TZ=America/New_York date +%H:%M:%S) $*" | tee -a $LOG; }
push_live() { gcloud storage cp $LOG $LIVE >/dev/null 2>&1 || true; }
( while true; do sleep 60; push_live; done ) >/dev/null 2>&1 & LIVEPID=$!
final() {
  log "FINAL upload to $GCS_OUT"
  kill $LIVEPID 2>/dev/null
  gcloud storage cp -r $O $GCS_OUT/ > $J/upload.log 2>&1 && log "UPLOAD_OK" || { log "UPLOAD_FAIL"; tail -5 $J/upload.log | tee -a $LOG; }
  push_live
}
trap final EXIT
trap 'log "SIGTERM (preempted or time limit)"; exit 143' TERM

R25=$VR/osmesa/lib            # rebuilt runtime: mesalib 25.0.5 (osmesa/env_m250) + mixed links
R24=$J/osm24/lib              # original kit recipe: micromamba create -c conda-forge mesalib=24.0.7
C=$J/ovl/cv2h                 # opencv-python-headless 4.8.1.78 overlay (the original e_lb's active cv2 build, [I])
sim() {  # sim <libero|plus> <render lib dir> [python overlay dir]  -- kit/vl_env.sh sim_env with V=VR
  local t=$1 lib=$2 ovl=${3:-}
  export LIBERO_CONFIG_PATH=$VR/cfg/$t
  if [ "$t" = plus ]; then export LIBERO_HOME=$VR/src/LIBERO-plus-main; else export LIBERO_HOME=$VR/src/LIBERO-master; fi
  export PYTHONPATH=${ovl:+$ovl:}$VR/kit/shims:$LIBERO_HOME:$K PATH=$VR/envs/e_lb/bin:$VR/bin:/usr/local/bin:/usr/bin:/bin
  export LD_LIBRARY_PATH=$lib MUJOCO_GL=osmesa PYOPENGL_PLATFORM=osmesa
}
log "JOB_START host=$(hostname -s) cpus=$(nproc) job=${SLURM_JOB_ID:-} code=$CODE"
lscpu | grep -E 'Model name|^CPU\(s\)|Flags' | cut -c1-200 > $O/host_cpu.txt
cat $VR/st/gl > $O/st_gl.txt 2>&1; ls -la $VR/osmesa/lib > $O/r25_osmesa_lib_ls.txt 2>&1
readlink -f $VR/osmesa/lib/libOSMesa.so.8 >> $O/r25_osmesa_lib_ls.txt 2>&1

# ---- background builds: mesalib 24.0.7 (original recipe) and the cv2-headless overlay ----
(
  set -o pipefail
  curl -sSfL --max-time 180 https://micro.mamba.pm/api/micromamba/linux-64/latest | tar -xj -C $J/mm --strip-components=1 bin/micromamba \
    && timeout 1200 $J/mm/micromamba create -y -r $J/mamba -p $J/osm24 -c conda-forge mesalib=24.0.7 > $O/osm24_create.log 2>&1 \
    && $J/mm/micromamba list -r $J/mamba -p $J/osm24 > $O/osm24_list.txt 2>&1 \
    && ls -la $J/osm24/lib | grep -E 'OSMesa|LLVM|glapi|gallium|libGL' > $O/osm24_libs.txt \
    && [ -f $J/osm24/lib/libOSMesa.so.8 ] && touch $J/osm24.ok
) > $O/osm24_build.log 2>&1 &
P_OSM=$!
( timeout 300 $VR/bin/uv venv -q -p $VR/envs/e_lb/bin/python $J/venv_tmp \
  && timeout 600 $VR/bin/uv pip install -p $J/venv_tmp/bin/python --no-deps --target $C opencv-python-headless==4.8.1.78 \
  && touch $J/cv2h.ok ) > $O/cv2h_build.log 2>&1 &
P_CV=$!
# ---- parity extract (LeRobot frame 0 + state of the 10 replay-spec demos), rebuilt e_sv (av, pyarrow) ----
( cd $J/run && PYTHONPATH=$K timeout 900 $VR/envs/e_sv/bin/python -B $K/parity_check.py extract $REF/replay_spec.json $VR/data/lerobot $O/parity.npz ) > $O/parity_extract.log 2>&1 &
P_EX=$!

# ---- physics: open-loop replay of the 10 demos (rebuilt runtime as run) ----
PIDS=(); PIDS_RP=()
for w in 0 1; do
  ( sim libero $R25; cd $J/run && timeout 1800 python -B $D/replay_physics.py $REF/replay_spec.json $w 2 $O/replay_R25_w$w.jsonl ) > $O/replay_R25_w$w.log 2>&1 &
  PIDS_RP+=($!)
done
# ---- R25: original render_check and first-frame probes ----
rc() {  # rc <label> <lib> [ovl]
  mkdir -p $O/rc_$1
  ( sim libero $2 ${3:-}; export VLA_LOG_DIR=$O/rc_$1; cd $O/rc_$1 && timeout 600 python -B $K/render_check.py libero_spatial 0 20 ) > $O/render_check_$1.log 2>&1
  log "render_check $1: $(grep -E 'agentview|sec/step' $O/render_check_$1.log | tr '\n' ' ' | sed 's/.*\.\.\. //' | cut -c1-200)"
}
probe() {  # probe <label> <lib> [ovl] : 3 plus shards + 2 libero shards, in background; pids appended to PIDS (same shell)
  local lab=$1 lib=$2 ovl=${3:-} i=0 pp
  while read -r pp; do [ -z "$pp" ] && continue
    ( sim plus $lib $ovl; cd $J/run && timeout 1800 python -B $D/render_probe.py $O/probe_${lab}_plus_s$i.npz 7 10 "$pp" ) > $O/probe_${lab}_plus_s$i.log 2>&1 &
    PIDS+=($!); i=$((i + 1))
  done < $REF/plus_pairs.txt
  i=0
  while read -r pp; do [ -z "$pp" ] && continue
    ( sim libero $lib $ovl; cd $J/run && timeout 1800 python -B $D/render_probe.py $O/probe_${lab}_libero_s$i.npz 7 10 "$pp" ) > $O/probe_${lab}_libero_s$i.log 2>&1 &
    PIDS+=($!); i=$((i + 1))
  done < $REF/libero_pairs.txt
  log "$lab probes started (${#PIDS[@]} probe processes so far)"
}
rc R25 $R25
probe R25 $R25

wait $P_CV; if [ -f $J/cv2h.ok ]; then
  log "cv2h overlay ready: $(ls $C | tr '\n' ' ' | cut -c1-150)"
  rc C25 $R25 $C
  probe C25 $R25 $C
else log "cv2h overlay FAILED: $(tail -3 $O/cv2h_build.log | tr '\n' ' ')"; fi

wait $P_OSM; if [ -f $J/osm24.ok ]; then
  log "mesalib 24.0.7 ready: $(grep -E '^ *(mesalib|libllvm[0-9]*|llvm)' $O/osm24_list.txt | tr -s ' ' | tr '\n' ';' | cut -c1-250)"
  rc R24 $R24
  rc C24 $R24 $C
  probe R24 $R24
else log "mesalib 24.0.7 build FAILED: $(tail -5 $O/osm24_create.log $O/osm24_build.log 2>/dev/null | tr '\n' ' ' | cut -c1-400)"; fi

wait $P_EX; if [ -s $O/parity.npz ]; then
  log "parity extract ok"
  for v in R25 R24 C25; do
    case $v in R25) lib=$R25 ovl= ;; R24) lib=$R24 ovl= ;; C25) lib=$R25 ovl=$C ;; esac
    [ $v = R24 ] && [ ! -f $J/osm24.ok ] && continue
    [ $v = C25 ] && [ ! -f $J/cv2h.ok ] && continue
    ( sim libero $lib $ovl; cd $K && timeout 900 python -B $K/parity_check.py compare $O/parity.npz $REF/replay_spec.json $O/parity_$v.json ) > $O/parity_$v.log 2>&1
    log "parity $v: $(python3 -c "import json,sys; r=json.load(open(sys.argv[1])); print('agent', r['orientation']['agent']['both (eval client)'], 'wrist', r['orientation']['wrist']['both (eval client)'], 'state_wait10_max', r['verdict']['state_wait10_max'])" $O/parity_$v.json 2>&1)"
  done
else log "parity extract FAILED: $(tail -5 $O/parity_extract.log | tr '\n' ' ' | cut -c1-300)"; fi

for p in "${PIDS[@]}"; do wait $p; done
log "all probes finished: $(grep -h RENDER_PROBE_DONE $O/probe_*.log | wc -l) of ${#PIDS[@]} shards done"
for p in "${PIDS_RP[@]}"; do wait $p; done
log "replay R25: $(cat $O/replay_R25_w0.jsonl $O/replay_R25_w1.jsonl 2>/dev/null | python3 -c "import sys,json; print([ (r['task_id'], r['trial'], r['success'], r['steps']) for r in map(json.loads, sys.stdin)])")"
log "reference : w0 80 77 87 107 116 | w1 71 78 113 149 123 (all success)"

# ---- merge shards and compare ----
( export PATH=$VR/envs/e_lb/bin:/usr/bin:/bin; unset PYTHONPATH; cd $J/run && python -B - $O <<'PY'
import glob, json, sys
import numpy as np
O = sys.argv[1]
for lab in ("R25", "C25", "R24"):
    for su in ("plus", "libero"):
        fs = sorted(glob.glob(f"{O}/probe_{lab}_{su}_s*.npz"))
        if not fs:
            continue
        zs = [np.load(f) for f in fs]
        info = [json.loads(str(z["info"])) for z in zs]
        merged = {k: np.concatenate([z[k] for z in zs]) for k in ("agent0", "agent", "wrist", "keys")}
        inf = dict(info[0]); inf["fingerprints"] = [fp for i in info for fp in i["fingerprints"]]
        np.savez_compressed(f"{O}/probe_{lab}_{su}.npz", info=np.array(json.dumps(inf)), **merged)
        print("merged", lab, su, len(merged["keys"]), "libs", [l for l in inf["libs"] if "OSMesa" in l or "LLVM" in l or "libGL" in l or "Qt5Gui" in l], "gl", inf["gl"])
PY
) >> $LOG 2>&1
for su in plus libero; do
  for pair in "R25 R24" "R25 C25"; do set -- $pair
    [ -f $O/probe_$1_$su.npz ] && [ -f $O/probe_$2_$su.npz ] || continue
    ( export PATH=$VR/envs/e_lb/bin:/usr/bin:/bin; unset PYTHONPATH; cd $J/run && python -B $D/compare_renders.py $O/probe_$1_$su.npz $O/probe_$2_$su.npz $1_$su $2_$su $O/cmp 6 ) > $O/cmp_$1_$2_$su.log 2>&1
    log "compare $1 vs $2 ($su): $(python3 -c "import json,sys; s=json.load(open(sys.argv[1]))['summary']; print({v: {k: s[v][k] for k in ('identical','episodes','mae_mean','max_abs','frac_px_gt8_mean','mean_signed_rgb')} for v in ('agent','wrist')}, 'fp_equal', s['fingerprints_all_equal'])" $O/cmp/compare_$1_${su}_vs_$2_${su}.json 2>&1 | cut -c1-600)"
  done
done
log "JOB_DONE"
