#!/bin/bash
#SBATCH --account=mt01
#SBATCH --partition=advanced
#SBATCH --qos=adv_4gpu_qos
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --gres=gpu:4
#SBATCH --cpus-per-task=64
#SBATCH --mem=480G
#SBATCH --time=1-00:00:00
#SBATCH --no-requeue
#SBATCH --output=/project/community/jjyeung/45e92888780e/logs/j_%j.out
# U1 (explicit 3D WHERE_CACHE VLA) bound to step-544 export (artifact 1d6eeb28f51688c4..., heads dropped) + untouched
# sealed-kit Python files, matched to B0/B1: per_device_batch_size=8 x gradient_accumulation_steps=2 x 4 GPUs = global
# batch 64 + GCS export before /tmp teardown.
# Exports BOTH WHERE_CACHE (for train_arm.sh admission) and VLL_WHERE_CACHE (for vl_data_patch.py loader).
set -uo pipefail
ARM=${1:-U1}
SUB=${2:-d5_s0}
STEPS=${3:-1000}
SEED=${4:-17}
[ "$ARM" = U1 ] || { echo "REFUSED: this wrapper binds arm U1 only"; exit 4; }
M544_TAR=${M544_TAR:-/project/community/jjyeung/okh7/i_bb09a77d/m.tar}
PRE=${M544_PRE:-ap/8865619b/runs/469ddece/m544}
ART=${M544_ART:-ap/93ccadab/m544/artifact.json}
WANT_ART=${M544_ART_SHA:-1d6eeb28f51688c414cfe069d3d9da2f9308a4d8cc7b80261b14a5973c5f15ef}
WHERE_TAR=${WHERE_TAR:-/project/community/jjyeung/45e92888780e/dl/where_cache_d5_s0.tar.gz}

X="${TMPDIR_U1:-/tmp}/u1_m544_${SLURM_JOB_ID:-local}"
mkdir -p "$X"
tar xf "$M544_TAR" -C "$X" "$PRE/full_weights" "$ART"
got=$(sha256sum "$X/$ART" | cut -d' ' -f1)
[ "$got" = "$WANT_ART" ] || { echo "REFUSED: artifact sha $got != $WANT_ART"; exit 4; }
[ ! -e "$X/$PRE/heads.pt" ] || { echo "REFUSED: heads.pt extracted"; exit 4; }
cp "$X/$ART" "$X/$PRE/full_weights/student_artifact.json"
echo "U1_BIND m544 artifact=$got files=$(ls "$X/$PRE/full_weights" | tr '\n' ' ')"

# Stage WHERE_CACHE on node-local /tmp (zero /project read contention)
if [ -n "${WHERE_CACHE_DIR:-}" ] && [ -f "$WHERE_CACHE_DIR/DONE.json" ]; then
  export WHERE_CACHE="$WHERE_CACHE_DIR"
else
  [ -f "$WHERE_TAR" ] || { echo "REFUSED: missing WHERE_TAR=$WHERE_TAR"; exit 4; }
  tar xzf "$WHERE_TAR" -C "$X"
  export WHERE_CACHE="$X/where_cache_d5_s0"
fi
[ -f "$WHERE_CACHE/MANIFEST.json" ] && [ -f "$WHERE_CACHE/DONE.json" ] || { echo "REFUSED: incomplete WHERE_CACHE=$WHERE_CACHE"; exit 4; }
export VLL_WHERE_CACHE="$WHERE_CACHE"
echo "U1_WHERE_CACHE=$WHERE_CACHE $(cat "$WHERE_CACHE/DONE.json")"

export B1_SRC="dir:$X/$PRE/full_weights"
export KEEP_FINAL=0
export COPY_STATE=0
export EVAL_IN_JOB=${EVAL_IN_JOB:-0}
export PYTORCH_CUDA_ALLOC_CONF=${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}

cp -r /project/community/jjyeung/45e92888780e/kit "$X/kit"
python3 - "$X/kit/ds_z2.json" <<'PY'
import json, sys
p = sys.argv[1]
d = json.load(open(p))
d["gradient_accumulation_steps"] = 2
json.dump(d, open(p, "w"), indent=2)
PY
export K="$X/kit"
export VLL_EXTRA="datasets.vla_data.per_device_batch_size=8 trainer.gradient_accumulation_steps=2 ${VLL_EXTRA:-}"

id=${ARM}_sp${SUB}_s${SEED}_k$((STEPS / 1000))
bash "${KIT_TRAIN_ARM:-/project/community/jjyeung/45e92888780e/kit/train_arm.sh}" "$ARM" "$SUB" "$STEPS" "$SEED"
rc=$?
RD="/tmp/vll_${SLURM_JOB_ID:-local}/runs/${id}"
if [ -f "$RD/TRAIN_COMPLETE" ] && [ -f "$RD/final_model/pytorch_model.pt" ]; then
  DST="gs://cmu-gpucloud-jjyeung/vla_libero/${id}_j${SLURM_JOB_ID:-local}"
  echo "$(date -u +%FT%TZ) GCS_UPLOAD_START $DST"
  CLOUDSDK_CONFIG=/project/community/jjyeung/gcloud gcloud storage cp \
    "$RD/final_model/pytorch_model.pt" \
    "$RD/config.yaml" "$RD/action_norm.json" "$RD/proprio_norm.json" \
    "$RD/dataset_statistics.json" "$RD/prompt_template.json" \
    "$RD/trace.jsonl" "$RD/metrics.jsonl" "$RD/summary.jsonl" \
    "$DST/" && echo "$(date -u +%FT%TZ) GCS_UPLOAD_DONE $DST" || echo "$(date -u +%FT%TZ) GCS_UPLOAD_FAIL $DST"
fi
exit $rc
