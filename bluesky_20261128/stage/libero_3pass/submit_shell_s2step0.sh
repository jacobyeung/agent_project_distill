#!/usr/bin/env bash
# Matched-baseline STARTING bundle for the LIBERO fine-tune: the Spatial-V2 model exactly as the Stage-2 run s2_v12_lm
# (job 178405, the parent of s3_v12b_cov) built it at step 0, exported after ZERO optimizer steps. Lane
# spatial_v2_v11/libero_ft_harden_and_matched_arms, 2026-12-01. Run on trinity-2-18 from
# /scratch/jjyeung/orch_home_distill/bluesky_20261128/:
#
#   bash stage/libero_3pass/submit_shell_s2step0.sh b0 dry      # never submits
#   bash stage/libero_3pass/submit_shell_s2step0.sh b0 submit   # ONE held job on advanced (orchestrator only)
#
# Why: train_spatial_v2_libero.py only loads a Spatial-V2 bundle. The plain Qwen3.5-9B backbone becomes such a bundle
# when the Stage-2 trainer builds its model from it (INIT_CKPT = the pinned HF snapshot c2022362, Arm C v5 front-end
# b79d4eee, QMG warm start 4cf2282b, fresh slots/heads under seed 17, vision LoRA B = 0) and exports it without training.
# That is N's own Stage-2 starting point, so the LIBERO arms then differ only in the Stage-2 + Stage-3 training that
# produced s3_v12b_cov. Every setting below equals stage/s2_v12_prep/submit_s2_v12_lm.sh (which ran 178405) except
# STEPS=0, RUN_ID, the output and live-log prefixes, the job name and the time limit; the code tar is pinned to the
# sha256 that 178405 used (f22c174e..., spatial_v2_code_v11.tar.zst).
# Arm b1: INIT_CKPT = m544. m544 exists only as a 4-part training-export tar without config.json, so the job stages it
# with the verified m544 staging block (orchard_submit_gcs_m544.sh 688d689b..., used by job 178017; ARM=N1 enables it),
# extracts the 5 shards + index (re-hashed against the staging receipt) and adds the pinned base config/tokenizer files
# (helper orchard_submit_gcs_shell_m544.sh, M544_SHELL_HF=1). Both arms use that helper; without the M544 variables it is
# byte-for-byte orchard_submit_gcs_ft.sh's behaviour.
set -uo pipefail
cd /scratch/jjyeung/orch_home_distill/bluesky_20261128 || exit 2
ARM="${1:?b0}"; MODE="${2:?dry|submit}"
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
HELPER=stage/libero_3pass/orchard_submit_gcs_shell_m544.sh
HELPER_SHA_EXPECT=$(sha256sum "${HELPER}" | awk '{print $1}')
L=logs/libero_3pass
mkdir -p "${L}"
S2_TAR_SHA=f22c174eeef273070134e4a19a2e1eb451942ee4035eb773a24f0b0f8442d7b6
die() { echo "SHELL_CHECK_FAIL $*"; exit 1; }
ok() { echo "SHELL_CHECK_OK $*"; }
case "${MODE}" in dry|submit) ;; *) die "mode must be dry or submit";; esac
M544_PREFIX=gs://cmu-gpucloud-jjyeung/q8/8865619b/469ddece_mstop.tar
case "${ARM}" in
  b0) INIT_LINE="# INIT_CKPT unset: launcher default B0_HF_DIR = pinned Qwen3.5-9B snapshot c202236235762e1c871ad0ccb60c8ee5ba337b9a"
      TIME_LIMIT="${TIME_LIMIT:-02:00:00}"; WANT_M544="<unset>|<unset>|<unset>";;
  b1) INIT_LINE="export ARM=N1 M544_GCS_PREFIX=${M544_PREFIX} M544_SHELL_HF=1"
      TIME_LIMIT="${TIME_LIMIT:-03:00:00}"; WANT_M544="N1|${M544_PREFIX}|1";;
  *) die "arm must be b0 or b1";;
esac
RUN_ID="lb_shell_${ARM}_s2step0"
OUT="gs://cmu-gpucloud-jjyeung/spatial_v2/${RUN_ID}"
LIVE="gs://cmu-gpucloud-jjyeung/orchard_live_logs/${RUN_ID}"
JOB_NAME="a15_lbsh_${ARM}"
TAG="shell_${ARM}_${MODE}_$(date -u +%Y%m%dT%H%M%SZ)"
echo "SHELL_PLAN arm=${ARM} run_id=${RUN_ID} out=${OUT} live=${LIVE} job=${JOB_NAME} steps=0 time=${TIME_LIMIT} mode=${MODE}"

# 1. output prefix must be new
LS_OUT=$("${G}" storage ls "${OUT}/" 2>&1); LS_RC=$?
[ "${LS_RC}" -ne 0 ] || die "output prefix ${OUT}/ is not empty"
printf '%s\n' "${LS_OUT}" | grep -q "matched no objects" || die "cannot tell whether ${OUT}/ is empty: ${LS_OUT}"
ok "output prefix ${OUT}/ is empty"
# 2. the pinned Stage-2 code tar is still the one 178405 ran
CUR=$("${G}" storage cat gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst.sha256 2>/dev/null | awk '{print $1}')
[ "${CUR}" = "${S2_TAR_SHA}" ] || die "GCS sidecar of spatial_v2_code_v11.tar.zst is ${CUR}, not ${S2_TAR_SHA}"
ok "Stage-2 code tar sidecar = ${S2_TAR_SHA} (the job also hashes the tar against this pin)"
if [ "${ARM}" = b1 ]; then
  NP=$("${G}" storage ls "${M544_PREFIX}.part0*-of-04" 2>/dev/null | grep -c 'part0[0-3]-of-04$')
  [ "${NP}" = 4 ] || die "m544 parts: ${NP} of 4 listed under ${M544_PREFIX}.part0*-of-04"
  ok "m544 tar parts 4/4 listed (the job checks sizes, MD5s, members and the sha256 chain)"
fi

# 3. remote scripts (helper inline; nothing written on Orchard)
[ "$(sha256sum "${HELPER}" | awk '{print $1}')" = "${HELPER_SHA_EXPECT}" ] || die "helper changed during the run"
ENVBLOCK="set -uo pipefail
unset ARM_C_ATTENTION_MODE ARM_C_CKPT ARM_C_TRUNK_MODE B0_HF_DIR BATCH_SIZE CANONICAL_CONTACT CODE_ROOT DA3_CKPT \\
  DA3_DEPS_DIR DA3_SRC_DIR DYN4D_DIR DYN4D_MIX_PROB DYN4D_SHARDS E05_JSONL E_SV EXCL_DIR EXPECTED_QMG_SHA256 \\
  EXPECTED_V5_SHA256 FAST_DELTANET_BACKEND FRAMES_ROOT FREEZE_QWEN_VISION FRONTEND FRONTEND_LR GCS_ARM_C_URI \\
  GCS_BUCKET_PREFIX GCS_CODE_TAR GCS_DA3_DEPS_TAR GCS_DA3_SRC_TAR GCS_DA3_URI GCS_DATA_BASE GCS_DYN4D_INPUTS_BASE \\
  GCS_DYN4D_TEACHERS_BASE GCS_DYN4D_URI GCS_E05_URI GCS_EXTRA_CODE_TAR GCS_HAB_MULTIFOV_URI GCS_K1_TAR \\
  GCS_LIVE_LOG_URI GCS_OUT_URI GCS_QMG_URI GCS_STAGE1B_MASK_URI GRAD_ACCUM GRID_H GRID_W GT_ROOT HAB_MIX_PROB \\
  HAB_MULTIFOV_DIR HEAD_LR INIT_CKPT LM_LR MANIFEST_PATH MAX_GRAD_NORM NGPUS NUM_VIEWS OMP_NUM_THREADS ORCH_BUCKET \\
  ORCH_GCLOUD_SRC ORCH_LOG_ERR ORCH_LOG_MIRROR ORCH_LOG_OUT ORCH_MAIN_PID ORCH_MIRROR_DIR ORCH_MIRROR_PID \\
  ORCH_SUBMIT_DRY_RUN ORCH_REL ORCH_LOG_NAME PRESET PYTHON_BIN PYTHONPATH QMG_CKPT QMG_GROUNDER_ONLY QMG_LOSS_WEIGHT \\
  RUN_ID RUN_TAG SAVE_EVERY SBATCH_EXTRA SEED SEQ_LEN SHARDING SKIP_FINAL_SAVE SKIP_GCS_UPLOAD SKIP_TMP_SPACE_CHECK \\
  SLOT_GATE_INIT STAGE1A_CKPT STAGE1B_MASK_DIR STEPS SYNTHETIC_SMOKE TOKENIZER_PATH USE_GAUGE_TWINS USE_VLA_AUX \\
  VISION_LORA_RANK VLA_HEAD_MODE WARMUP_STEPS WEIGHT_DECAY WHOLE_VIS_MASK_PROB WORK_ROOT ZHI_LOSS_WEIGHT \\
  STAGE2_SAVE_BARRIER_TIMEOUT_S DA3_SRC_STAGE TMPDIR_OVERRIDE \\
  EXPECT_CODE_TAR_SHA256 EXPECT_EXTRA_CODE_TAR_SHA256 EXPECT_SEALED_WEIGHTS_SHA256 GCS_SEALED_BUNDLE SEALED_BUNDLE_DIR \\
  ARM M544_GCS_PREFIX M544_SHELL_HF M544_STAGE_DIR M544_GCS_NPARTS M544_PART_BYTES M544_PART_MD5S M544_EXPECT_ART_SHA \\
  M544_EXPECT_FW_SHA M544_EXPECT_MEMBERS M544_EXPECT_MEMBER_SHAS M544_MIN_FREE_AFTER_GIB M544_TAR M544_PRE M544_ART M544_ART_SHA
# s2_v12_lm (job 178405) exports, unchanged except STEPS=0:
export STEPS=0 SAVE_EVERY=250 FREEZE_QWEN_VISION=1 USE_GAUGE_TWINS=0
export GCS_E05_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/e05_v3n_r2_s2_nodt.jsonl
${INIT_LINE}
export RUN_ID=${RUN_ID} GCS_OUT_URI=${OUT} GCS_LIVE_LOG_URI=${LIVE} EXPECT_CODE_TAR_SHA256=${S2_TAR_SHA}
export SBATCH_EXTRA=\"-J ${JOB_NAME} --time=${TIME_LIMIT} --hold --no-requeue\""
TESTONLY="sbatch --test-only --job-name=a15_cot_aps2v2 --partition=advanced --qos=adv_4gpu_qos --nodes=1 --ntasks=1 --mem=512G --gpus-per-node=4 --cpus-per-task=32 --time=18:00:00 -J ${JOB_NAME} --time=${TIME_LIMIT} --hold --no-requeue --wrap true"
{
  printf '%s\n' "${ENVBLOCK}"
  echo "before=\"\$(squeue -u jjyeung -h -o '%i' | sort -n | tr '\n' ' ')\""
  echo "ORCH_SUBMIT_DRY_RUN=1 bash -s stage2 <<'HELPER_EOF'"
  cat "${HELPER}"
  echo "HELPER_EOF"
  echo 'echo "HELPER_DRY_RC=$?"'
  echo 'echo "ENV STEPS=${STEPS} RUN_ID=${RUN_ID} GCS_OUT_URI=${GCS_OUT_URI} EXPECT_CODE_TAR_SHA256=${EXPECT_CODE_TAR_SHA256} INIT_CKPT=${INIT_CKPT:-<unset>} B0_HF_DIR=${B0_HF_DIR:-<unset>} SEED=${SEED:-<unset>} GCS_E05_URI=${GCS_E05_URI} FREEZE_QWEN_VISION=${FREEZE_QWEN_VISION} USE_GAUGE_TWINS=${USE_GAUGE_TWINS} M544=${ARM:-<unset>}|${M544_GCS_PREFIX:-<unset>}|${M544_SHELL_HF:-<unset>}"'
  echo "echo \"B0SNAP \$(ls /project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a/config.json 2>&1)\""
  echo "echo \"TESTONLY \$(${TESTONLY} 2>&1 | tr '\n' ' ')\""
  echo "after=\"\$(squeue -u jjyeung -h -o '%i' | sort -n | tr '\n' ' ')\""
  echo 'echo "SQUEUE_BEFORE ${before}"; echo "SQUEUE_AFTER ${after}"'
} > "${L}/${TAG}_dry_remote.sh"
{
  printf '%s\n' "${ENVBLOCK}"
  echo "bash -s stage2 <<'HELPER_EOF'"
  cat "${HELPER}"
  echo "HELPER_EOF"
  echo 'echo "SUBMIT_RC=$?"'
  echo "squeue -u jjyeung -h -o '%i %P %j %T %R %l' | grep -F ${JOB_NAME}"
} > "${L}/${TAG}_submit_remote.sh"

# 4. self-checking dry run
timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < "${L}/${TAG}_dry_remote.sh" > "${L}/${TAG}_dry.out" 2>&1; RC=$?
echo "SHELL_DRY ssh rc=${RC} output ${L}/${TAG}_dry.out"
[ "${RC}" -eq 0 ] || die "dry-run ssh failed (rc ${RC})"
"${PY}" -B -I - "${L}/${TAG}_dry.out" "${JOB_NAME}" "${TIME_LIMIT}" "${RUN_ID}" "${OUT}" "${S2_TAR_SHA}" "${WANT_M544}" <<'PY' || die "dry-run self-check failed (see ${L}/${TAG}_dry.out)"
import re, sys
txt = open(sys.argv[1]).read().splitlines()
name, tl, rid, out, s2sha, want_m544 = sys.argv[2:8]
noise = re.compile(r"^(WARNING:|To increase the performance|please see https|\s*$)")
lines = [l for l in txt if not noise.match(l)]
fails = []
if not lines or lines[0] != "DRY RUN (not submitted):": fails.append(f"first non-warning line is {lines[0] if lines else None!r}")
cmd = " ".join(next((l for l in lines if l.lstrip().startswith("sbatch")), "").split())
for want in ["--partition=advanced", "--qos=adv_4gpu_qos", "--gpus-per-node=4", "--mem=512G", "--hold", "--no-requeue", f"-J {name}"]:
    if want not in cmd: fails.append(f"missing {want}")
last_t = (re.findall(r"--time=(\S+)", cmd) or [None])[-1]
if last_t != tl: fails.append(f"last --time is {last_t}, not {tl}")
if "--job-name=a15_cot_aps2v2" not in cmd: fails.append("sbatch line is not the helper's stage2 launcher key (job-name a15_cot_aps2v2)")
rc = [l for l in lines if l.startswith("HELPER_DRY_RC=")]
if rc != ["HELPER_DRY_RC=0"]: fails.append(f"helper rc {rc}")
to = next((l for l in lines if l.startswith("TESTONLY")), "")
if "to start at" not in to or "error" in to.lower() or "partition advanced" not in to: fails.append(f"--test-only not accepted: {to}")
env = next((l for l in lines if l.startswith("ENV ")), "")
got = dict(kv.split("=", 1) for kv in env.split()[1:] if "=" in kv)
want_env = {"STEPS": "0", "RUN_ID": rid, "GCS_OUT_URI": out, "EXPECT_CODE_TAR_SHA256": s2sha, "INIT_CKPT": "<unset>",
            "B0_HF_DIR": "<unset>", "SEED": "<unset>", "FREEZE_QWEN_VISION": "1", "USE_GAUGE_TWINS": "0",
            "GCS_E05_URI": "gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/e05_v3n_r2_s2_nodt.jsonl", "M544": want_m544}
if "M544_SHELL_HF_OK" not in "\n".join(lines) or "m544_stage_from_gcs \"$@\"" not in "\n".join(lines): fails.append("payload lacks the m544 staging / HF blocks")
for k, v in want_env.items():
    if got.get(k) != v: fails.append(f"env {k}={got.get(k)!r}, want {v!r}")
b0 = next((l for l in lines if l.startswith("B0SNAP")), "")
if not b0.rstrip().endswith("/config.json") or "No such" in b0: fails.append(f"B0 snapshot not readable on the login node: {b0}")
b = set(next((l for l in lines if l.startswith("SQUEUE_BEFORE")), "SQUEUE_BEFORE").split()[1:])
a = set(next((l for l in lines if l.startswith("SQUEUE_AFTER")), "SQUEUE_AFTER").split()[1:])
if not any(l.startswith("SQUEUE_AFTER") for l in lines): fails.append("missing squeue snapshot")
if a - b: fails.append(f"new job ids during the dry run: {sorted(a - b)}")
print(f"  last --time={last_t}; test-only: {to[:160]}")
print("  DRYRUN_CHECK", "PASS" if not fails else "FAIL " + "; ".join(fails))
sys.exit(1 if fails else 0)
PY
ok "dry run: first line 'DRY RUN (not submitted):', Stage-2 launcher, STEPS=0, pinned code, --test-only accepted, no new job"
if [ "${MODE}" = dry ]; then echo "SHELL_DRY_DONE (nothing submitted); remote submit script prepared at ${L}/${TAG}_submit_remote.sh"; exit 0; fi

# 5. one real submission
timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < "${L}/${TAG}_submit_remote.sh" > "${L}/${TAG}_submit.out" 2>&1; RC=$?
echo "SHELL_SUBMIT ssh rc=${RC} output ${L}/${TAG}_submit.out"
JOB=$(grep -E '^[0-9]+$' "${L}/${TAG}_submit.out" | head -1)
grep -E 'SUBMIT_RC|PENDING|RUNNING' "${L}/${TAG}_submit.out"
echo "$(TZ=America/New_York date '+%F %T %Z') job=${JOB:-NONE} name=${JOB_NAME} run_id=${RUN_ID} out=${OUT} live=${LIVE}" >> "${L}/shell_submissions.txt"
[ -n "${JOB}" ] || die "no job id in the submit output; check squeue before any retry"
echo "SHELL_SUBMITTED job=${JOB} (held). Release: timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release ${JOB}'. Then the bundle is ${OUT}/consolidated_bundle; its sha256 is in model_consolidated.safetensors.sha256."
