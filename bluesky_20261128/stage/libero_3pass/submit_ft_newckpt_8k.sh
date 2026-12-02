#!/usr/bin/env bash
# LIBERO fine-tune (Stage-4a, train_spatial_v2_libero.py) of a sealed Spatial-V2 Stage-3 bundle, 4 GPUs on `advanced`,
# submitted HELD and --no-requeue, 8,000 STEPS (orchestrator ruling 2026-12-01: every arm trained with this trainer uses
# 8,000 steps). Copy of submit_ft_newckpt.sh (lane libero_three_pass_protocol) made by lane
# spatial_v2_v11/libero_ft_harden_and_matched_arms, 2026-12-01; changes: STEPS default 8000, the time budget adds the
# orchestrator's pessimistic 9.84 s/step and refuses (no ACK override) when that estimate + 30 min exceeds the limit,
# the watchdog is watch_ft8k.sh (alarm when the projected end passes 23 h). Run on trinity-2-18 from
# /scratch/jjyeung/orch_home_distill/bluesky_20261128/:
#
#   bash stage/libero_3pass/submit_ft_newckpt_8k.sh <bundle_uri> <weights_sha256> dry      # never submits
#   bash stage/libero_3pass/submit_ft_newckpt_8k.sh <bundle_uri> <weights_sha256> submit
#
# Schedule at 8,000 steps (cosine_lr_multiplier(step-1, STEPS, WARMUP), spatial_v2/train_stage2.py): warm-up 300 steps
# unchanged, cosine from step 300 to STEPS, floor 0.05 x base LR, so the decay is spread over 7,700 instead of 9,700
# steps. Nothing else in train_spatial_v2_libero.py reads the step count (RUN_EVAL=0; logging every 10 steps; one export
# at the last step).
#
# submit = every check below, then a self-checking dry run (helper with ORCH_SUBMIT_DRY_RUN=1 + `sbatch --test-only`,
# squeue unchanged), then ONE real submission in a second ssh session. Release with `scontrol release <jobid>`.
#
# Recipe = brief_orchard_vla_libero_s2_full10k.md: SUBSET=d5_s0 STEPS=10000 WARMUP_STEPS=300 SEED=17 RUN_EVAL=0,
# launcher defaults otherwise (BATCH_SIZE 4 x GRAD_ACCUM 4 x 4 GPUs = global batch 64, as B0/B1). Code: the GCS
# vla_libero_s2_code_v1.tar.zst pinned to a89f2e0f... + spatial_v2_code_s3_v11.tar.zst pinned to 159e269e... (the
# code that produced s3_v12b_cov). The job checks both pins and that ${URI}/dtype_manifest.json records the given
# weights_sha256; the trainer then hashes the downloaded weights against that file and fails closed on a mismatch.
#
# Checks on Trinity before anything reaches Orchard (small GCS files only, no weight download):
#   argument formats; dtype_manifest.json, manifest.json and the .sha256 sidecar all record <weights_sha256>;
#   the weights object exists; the gate lane's status file has `ACCEPT_PASS weights_sha256=<sha>` (override for
#   dry-run stand-ins only: ALLOW_NO_ACCEPT_LINE=1, refused in submit mode); the output prefix is empty;
#   the time budget (below).
# Time budget (measured, job 177320 = smoke r5, 4x H100, same launcher and recipe, full-size 40 GiB bundle export):
#   step 1 24.57 s, step 10 8.56 s, step 20 8.01 s; job elapsed 538 s for 20 steps => fixed overhead (setup, load,
#   step 1, export, upload) = 538 - 19 x 8.285 = 381 s. STEPS x {8.01, 8.56} + 381 s against TIME_LIMIT_S.
#   Refuses if even the low estimate + 30 min exceeds the limit; in submit mode requires ACK_TIME_RISK=1 when the
#   high estimate + 30 min exceeds it. The `advanced` partition MaxTime is 1-00:00:00 (scontrol, 2026-12-01), and a
#   running job's limit cannot be raised, and the trainer has no intermediate checkpoint or resume.
set -uo pipefail
cd /scratch/jjyeung/orch_home_distill/bluesky_20261128 || exit 2
URI="${1:?bundle uri}"; WSHA="${2:?weights sha256}"; MODE="${3:?dry|submit}"
URI="${URI%/}"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
HELPER=stage/libero_3pass/orchard_submit_gcs_ft.sh
HELPER_SHA_EXPECT=$(sha256sum "${HELPER}" | awk '{print $1}')
L=logs/libero_3pass
mkdir -p "${L}"
STEPS=8000   # fixed (orchestrator ruling; Codex finding 6: no env override, so N and the matched arms cannot drift)
TIME_LIMIT="${TIME_LIMIT:-1-00:00:00}"
VLA_TAR_SHA=a89f2e0f7a40b8c7c3e1df35841a30d567dcdeebbc15fdf154a768eac19a9a62
S3_TAR_SHA=159e269ea92bfb5940f50d97210cb3a9f966d334e0dfffce0a9dd7912324ef0b
STATUS_FILE=logs/gate_v2/v12b_lane_status.txt   # another lane's file: read only

die() { echo "FT_CHECK_FAIL $*"; exit 1; }
ok() { echo "FT_CHECK_OK $*"; }

case "${MODE}" in dry|submit) ;; *) die "mode must be dry or submit";; esac
[[ "${URI}" =~ ^gs://cmu-gpucloud-jjyeung/spatial_v2/([A-Za-z0-9_.-]+)/consolidated_bundle$ ]] || die "bundle uri ${URI} is not gs://cmu-gpucloud-jjyeung/spatial_v2/<run>/consolidated_bundle"
RUNDIR="${BASH_REMATCH[1]}"
[[ "${WSHA}" =~ ^[0-9a-f]{64}$ ]] || die "weights sha256 must be 64 lower-case hex"
[[ "${STEPS}" =~ ^[1-9][0-9]*$ ]] || die "STEPS=${STEPS}"
S8="${WSHA:0:8}"
RUN_ID="s4_lb_${RUNDIR}_${S8}_d5_s0_s17_k$((STEPS / 1000))"
[ $((STEPS % 1000)) -eq 0 ] || RUN_ID="s4_lb_${RUNDIR}_${S8}_d5_s0_s17_n${STEPS}"
OUT="gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/${RUN_ID}"
LIVE="gs://cmu-gpucloud-jjyeung/orchard_live_logs/${RUN_ID}"
JOB_NAME="${JOB_NAME:-a15_lbft_${S8}}"
TAG="ft_${S8}_${MODE}_$(date -u +%Y%m%dT%H%M%SZ)"
echo "FT_PLAN uri=${URI} sha=${WSHA} run_id=${RUN_ID} out=${OUT} live=${LIVE} job=${JOB_NAME} steps=${STEPS} time=${TIME_LIMIT} mode=${MODE}"

# --- 1. bundle identity (small files) ---
TMPD=$(mktemp -d "${L}/ftchk.XXXXXX")
for f in dtype_manifest.json manifest.json model_consolidated.safetensors.sha256; do
  "${G}" storage cp "${URI}/${f}" "${TMPD}/${f}" > "${TMPD}/cp_${f}.log" 2>&1 || die "cannot read ${URI}/${f} (see ${TMPD}/cp_${f}.log)"
done
"${PY}" -B -I - "${TMPD}" "${WSHA}" <<'PY' || die "bundle files do not all record weights_sha256=${WSHA}"
import json, os, sys
d, want = sys.argv[1], sys.argv[2]
dm = json.load(open(os.path.join(d, "dtype_manifest.json"))).get("weights_sha256")
mf = json.load(open(os.path.join(d, "manifest.json"))).get("weights_sha256")
sc = open(os.path.join(d, "model_consolidated.safetensors.sha256")).read().split()[0]
print(f"  dtype_manifest={dm} manifest={mf} sidecar={sc}")
sys.exit(0 if dm == mf == sc == want else 1)
PY
ok "dtype_manifest.json, manifest.json and the .sha256 sidecar record ${WSHA}"
"${G}" storage ls -l "${URI}/model_consolidated.safetensors" 2>/dev/null | grep -q 'model_consolidated.safetensors' || die "weights object missing"
ok "weights object present: $("${G}" storage ls -l "${URI}/model_consolidated.safetensors" 2>/dev/null | head -1 | awk '{print $1" B"}')"
BLS=$("${G}" storage ls "${URI}/" 2>/dev/null) || die "cannot list ${URI}/"
printf '%s\n' "${BLS}" | grep -q -E '/(bundle_config\.json|model\.safetensors)$' && die "bundle holds unified-format files the loader would prefer over model_consolidated.safetensors"
ok "bundle has no unified-format files ($(printf '%s\n' "${BLS}" | grep -c .) objects listed)"

# --- 2. gate lane's acceptance line (read only) ---
if grep -q "ACCEPT_PASS weights_sha256=${WSHA}" "${STATUS_FILE}" 2>/dev/null; then
  ok "gate lane status has ACCEPT_PASS weights_sha256=${WSHA}"
elif [ "${MODE}" = dry ] && [ "${ALLOW_NO_ACCEPT_LINE:-0}" = 1 ]; then
  echo "FT_CHECK_WARN no ACCEPT_PASS line for ${WSHA} in ${STATUS_FILE} (allowed for a dry-run stand-in only)"
else
  die "no 'ACCEPT_PASS weights_sha256=${WSHA}' line in ${STATUS_FILE}"
fi
V=$(ls -d logs/gate_v2/verdict_v2_1_*"${S8}"*/*/verdict.md 2>/dev/null | tail -1)
if [ -n "${V}" ]; then echo "FT_INFO gate verdict file ${V}: $(grep -m1 -i 'OUTCOME' "${V}")"; else echo "FT_INFO no gate verdict file for ${S8} yet (the orchestrator decides)"; fi

# --- 3. output prefix must be new ---
LS_OUT=$("${G}" storage ls "${OUT}/" 2>&1); LS_RC=$?
if [ "${LS_RC}" -eq 0 ]; then die "output prefix ${OUT}/ is not empty"; fi
printf '%s\n' "${LS_OUT}" | grep -q "matched no objects" || die "cannot tell whether ${OUT}/ is empty: ${LS_OUT}"
ok "output prefix ${OUT}/ is empty"

# --- 4. time budget ---
TL_S=$("${PY}" -B -I -c '
import sys
t = sys.argv[1]; d = 0
if "-" in t: d, t = t.split("-"); d = int(d)
p = [int(x) for x in t.split(":")]
while len(p) < 3: p.insert(0, 0)
print(d * 86400 + p[0] * 3600 + p[1] * 60 + p[2])' "${TIME_LIMIT}")
read -r NEED_LO NEED_HI NEED_PESS <<< "$("${PY}" -B -I -c 'import sys; n=int(sys.argv[1]); print(round(n*8.01+381), round(n*8.56+381), round(n*9.84+381))' "${STEPS}")"
echo "FT_TIME steps=${STEPS} need=$((NEED_LO / 60))-$((NEED_HI / 60)) min at 8.01-8.56 s/step (smoke 177320), $((NEED_PESS / 60)) min at 9.84 s/step (+15%), + 381 s overhead; limit=$((TL_S / 60)) min; margin $(((TL_S - NEED_PESS) / 60)) min at 9.84 s/step, $(((TL_S - NEED_HI) / 60)) min at 8.56; break-even $(( (TL_S - 381) * 100 / STEPS )) cs/step"
[ "${TL_S}" -le 86400 ] || die "TIME_LIMIT ${TIME_LIMIT} exceeds the advanced MaxTime 1-00:00:00"
[ $((NEED_PESS + 1800)) -le "${TL_S}" ] || die "9.84 s/step + 381 s + 30 min margin does not fit ${TIME_LIMIT}; lower STEPS"
ok "time budget: ${STEPS} steps fit at 9.84 s/step with $(((TL_S - NEED_PESS) / 60)) min to spare"

# --- 5. remote scripts (helper inline; nothing written on Orchard) ---
[ "$(sha256sum "${HELPER}" | awk '{print $1}')" = "${HELPER_SHA_EXPECT}" ] || die "helper changed during the run"
ENVBLOCK="set -uo pipefail
unset ACTION_EXIT_LAYER BATCH_SIZE CODE_ROOT DA3_DEPS_DIR DA3_SIZE DA3_SRC_DIR E_LB E_SV EVAL_CELLS EVAL_GPUS EVAL_KIT_SHIMS \\
  EVAL_MAX_EPISODES_PER_TASK EVAL_MAX_TASKS EVAL_ONLY_BUNDLE_GCS EVAL_PYTHON_BIN EVAL_WORKERS FAST_DELTANET_BACKEND FREEZE_QWEN_VISION \\
  FRONTEND_LR GCS_DA3_DEPS_TAR GCS_DA3_SRC_TAR GCS_DATA_BASE GCS_LIBERO_TAR GCS_LIVE_LOG_URI GCS_OUT_PREFIX GCS_SEALED_BUNDLE GRAD_ACCUM \\
  HEAD_LR LAMBDA_CONTACT LAMBDA_PAIR LIBERO_DATA_DIR LM_LR MIN_TMP_GIB NGPUS ORCHARD_LIBERO_ROOT ORCHARD_PROJECT PYTHON_BIN QWEN_SIZE \\
  RUN_EVAL RUN_ID SEALED_BUNDLE_DIR SEED SHARDING SKIP_GCS_UPLOAD SKIP_IMPORT_PREFLIGHT SKIP_TMP_SPACE_CHECK STEPS SUBSET SUBSET_JSON \\
  SYNTHETIC_SMOKE TOKENIZER_PATH WARMUP_STEPS WORK_ROOT GCS_CODE_TAR GCS_EXTRA_CODE_TAR SBATCH_EXTRA ORCH_SUBMIT_DRY_RUN ORCH_BUCKET \\
  EXPECT_CODE_TAR_SHA256 EXPECT_EXTRA_CODE_TAR_SHA256 EXPECT_SEALED_WEIGHTS_SHA256 PYTHONPATH
export RUN_ID=${RUN_ID} SUBSET=d5_s0 STEPS=${STEPS} WARMUP_STEPS=300 SEED=17 RUN_EVAL=0 \\
  GCS_SEALED_BUNDLE=${URI} EXPECT_SEALED_WEIGHTS_SHA256=${WSHA} \\
  GCS_OUT_PREFIX=${OUT} GCS_LIVE_LOG_URI=${LIVE} \\
  EXPECT_CODE_TAR_SHA256=${VLA_TAR_SHA} EXPECT_EXTRA_CODE_TAR_SHA256=${S3_TAR_SHA} \\
  SBATCH_EXTRA=\"-J ${JOB_NAME} --time=${TIME_LIMIT} --no-requeue --hold\""
# --test-only with the helper's full flag sequence: base, the vla_libero_s2 key's RES, then SBATCH_EXTRA (last value wins)
TESTONLY="sbatch --test-only --job-name=a15_cot_apvla2 --partition=advanced --qos=adv_4gpu_qos --nodes=1 --ntasks=1 --mem=512G --gpus-per-node=4 --cpus-per-task=32 --time=18:00:00 -J ${JOB_NAME} --time=${TIME_LIMIT} --no-requeue --hold --wrap true"
{
  printf '%s\n' "${ENVBLOCK}"
  echo "before=\"\$(squeue -u jjyeung -h -o '%i' | sort -n | tr '\n' ' ')\""
  echo "ORCH_SUBMIT_DRY_RUN=1 bash -s vla_libero_s2 <<'HELPER_EOF'"
  cat "${HELPER}"
  echo "HELPER_EOF"
  echo 'echo "HELPER_DRY_RC=$?"'
  echo 'echo "ENV EXPECT_SEALED_WEIGHTS_SHA256=${EXPECT_SEALED_WEIGHTS_SHA256} GCS_SEALED_BUNDLE=${GCS_SEALED_BUNDLE} GCS_OUT_PREFIX=${GCS_OUT_PREFIX} STEPS=${STEPS} SEED=${SEED} RUN_EVAL=${RUN_EVAL} SUBSET=${SUBSET} WARMUP_STEPS=${WARMUP_STEPS} EXPECT_CODE_TAR_SHA256=${EXPECT_CODE_TAR_SHA256} EXPECT_EXTRA_CODE_TAR_SHA256=${EXPECT_EXTRA_CODE_TAR_SHA256}"'
  echo "echo \"TESTONLY \$(${TESTONLY} 2>&1 | tr '\n' ' ')\""
  echo "after=\"\$(squeue -u jjyeung -h -o '%i' | sort -n | tr '\n' ' ')\""
  echo 'echo "SQUEUE_BEFORE ${before}"; echo "SQUEUE_AFTER ${after}"'
} > "${L}/${TAG}_dry_remote.sh"
{
  printf '%s\n' "${ENVBLOCK}"
  echo "bash -s vla_libero_s2 <<'HELPER_EOF'"
  cat "${HELPER}"
  echo "HELPER_EOF"
  echo 'echo "SUBMIT_RC=$?"'
  echo "squeue -u jjyeung -h -o '%i %P %j %T %R %l' | grep -F ${JOB_NAME}"
} > "${L}/${TAG}_submit_remote.sh"

# --- 6. self-checking dry run ---
timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < "${L}/${TAG}_dry_remote.sh" > "${L}/${TAG}_dry.out" 2>&1; RC=$?
echo "FT_DRY ssh rc=${RC} output ${L}/${TAG}_dry.out"
[ "${RC}" -eq 0 ] || die "dry-run ssh failed (rc ${RC})"
"${PY}" -B -I - "${L}/${TAG}_dry.out" "${JOB_NAME}" "${TIME_LIMIT}" "${WSHA}" "${URI}" "${OUT}" "${STEPS}" "${VLA_TAR_SHA}" "${S3_TAR_SHA}" <<'PY' || die "dry-run self-check failed (see ${L}/${TAG}_dry.out)"
import re, sys
txt = open(sys.argv[1]).read().splitlines()
name, tl, wsha, uri, out, steps, vsha, s3sha = sys.argv[2:11]
noise = re.compile(r"^(WARNING:|To increase the performance|please see https|\s*$)")
lines = [l for l in txt if not noise.match(l)]
fails = []
if not lines or lines[0] != "DRY RUN (not submitted):": fails.append(f"first non-warning line is {lines[0] if lines else None!r}")
cmd = " ".join(next((l for l in lines if l.lstrip().startswith("sbatch")), "").split())
for want in ["--partition=advanced", "--qos=adv_4gpu_qos", "--gpus-per-node=4", "--mem=512G", "--hold", "--no-requeue", f"--job-name={name}"]:
    if want not in cmd and not (want.startswith("--job-name") and f"-J {name}" in cmd): fails.append(f"missing {want}")
tpos = [m.start() for m in re.finditer(r"--time=\S+", cmd)]
last_t = re.findall(r"--time=(\S+)", cmd)[-1] if tpos else None
if last_t != tl: fails.append(f"last --time is {last_t}, not {tl}")
if "EXPECT_SEALED_WEIGHTS_SHA256" not in "\n".join(lines): fails.append("payload lacks the sealed-weights check")
rc = [l for l in lines if l.startswith("HELPER_DRY_RC=")]
if rc != ["HELPER_DRY_RC=0"]: fails.append(f"helper rc {rc}")
to = next((l for l in lines if l.startswith("TESTONLY")), "")
if "to start at" not in to or "error" in to.lower() or "partition advanced" not in to: fails.append(f"--test-only not accepted: {to}")
env = next((l for l in lines if l.startswith("ENV ")), "")
want_env = {"EXPECT_SEALED_WEIGHTS_SHA256": wsha, "GCS_SEALED_BUNDLE": uri, "GCS_OUT_PREFIX": out, "STEPS": steps, "SEED": "17",
            "RUN_EVAL": "0", "SUBSET": "d5_s0", "WARMUP_STEPS": "300", "EXPECT_CODE_TAR_SHA256": vsha, "EXPECT_EXTRA_CODE_TAR_SHA256": s3sha}
got_env = dict(kv.split("=", 1) for kv in env.split()[1:] if "=" in kv)
for k, v in want_env.items():
    if got_env.get(k) != v: fails.append(f"env {k}={got_env.get(k)!r}, want {v!r}")
if not any(l.startswith("SQUEUE_BEFORE ") for l in lines) or not any(l.startswith("SQUEUE_AFTER ") for l in lines): fails.append("missing squeue snapshot")
b = set(next((l for l in lines if l.startswith("SQUEUE_BEFORE")), "SQUEUE_BEFORE").split()[1:])
a = set(next((l for l in lines if l.startswith("SQUEUE_AFTER")), "SQUEUE_AFTER").split()[1:])
if a - b: fails.append(f"new job ids during the dry run: {sorted(a - b)}")
print(f"  last --time={last_t}; test-only: {to[:160]}")
print("  DRYRUN_CHECK", "PASS" if not fails else "FAIL " + "; ".join(fails))
sys.exit(1 if fails else 0)
PY
ok "dry run: first line 'DRY RUN (not submitted):', flags in effect, --test-only accepted, no new job"
if [ "${MODE}" = dry ]; then echo "FT_DRY_DONE (nothing submitted); remote submit script prepared at ${L}/${TAG}_submit_remote.sh"; exit 0; fi

# --- 7. one real submission ---
timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < "${L}/${TAG}_submit_remote.sh" > "${L}/${TAG}_submit.out" 2>&1; RC=$?
echo "FT_SUBMIT ssh rc=${RC} output ${L}/${TAG}_submit.out"
JOB=$(grep -E '^[0-9]+$' "${L}/${TAG}_submit.out" | head -1)
grep -E 'SUBMIT_RC|PENDING|RUNNING' "${L}/${TAG}_submit.out"
echo "$(TZ=America/New_York date '+%F %T %Z') job=${JOB:-NONE} name=${JOB_NAME} run_id=${RUN_ID} uri=${URI} sha=${WSHA} out=${OUT} live=${LIVE}" >> "${L}/ft_submissions.txt"
[ -n "${JOB}" ] || die "no job id in the submit output; check squeue before any retry"
echo "FT_SUBMITTED job=${JOB} (held). Release: timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release ${JOB}'"
echo "FT_WATCH start now: setsid nohup bash stage/libero_3pass/watch_ft8k.sh ${JOB} ${RUN_ID} > ${L}/watch_ft8k_${JOB}.nohup 2>&1 < /dev/null &"
