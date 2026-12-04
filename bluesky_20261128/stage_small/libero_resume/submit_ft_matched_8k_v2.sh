#!/usr/bin/env bash
# Recipe-matched LIBERO baseline fine-tune (B0m; B1m once its start bundle exists), 4 GPUs on `advanced`, HELD,
# --no-requeue, 8,000 steps. Lane spatial_v2_v11/libero_ft_harden_and_matched_arms, 2026-12-01. Run on trinity-2-18 from
# /scratch/jjyeung/orch_home_distill/bluesky_20261128/:
#
#   bash stage/libero_3pass/submit_ft_matched_8k.sh b0 <start_bundle_uri> <weights_sha256> dry      # never submits
#   bash stage/libero_3pass/submit_ft_matched_8k.sh b0 <start_bundle_uri> <weights_sha256> submit
#
# Copy of submit_ft_newckpt_8k.sh (the new checkpoint's arm). Same helper (orchard_submit_gcs_ft.sh), same code pins,
# same remote environment block (SUBSET d5_s0, STEPS 8000, WARMUP 300, SEED 17, RUN_EVAL 0, launcher defaults), same
# sbatch request. It differs only in: the start bundle (gs://.../spatial_v2/lb_shell_<arm>_s2step0/consolidated_bundle,
# built by submit_shell_s2step0.sh: the Spatial-V2 model at Stage-2 step 0), the identity check (the bundle must record
# optimizer_steps 0 and no trained subsystem, instead of the gate's ACCEPT_PASS line), the job name a15_lbft_<arm>m, and
# the output prefix. STEPS is fixed at 8000 here (no override) so the arms cannot drift apart.
# Dry runs before the start bundle exists: ALLOW_STANDIN=1 (dry mode only) accepts another spatial_v2 consolidated bundle
# and skips the step-0 check.
#
# CODE V2 COPY (lane spatial_v2_v11/libero_trainer_resume, 2026-12-04). Differences from the v1 launcher above, only:
#   - code tar v2 (vla_libero_s2_code_v2.tar.zst, pinned sha256): v1 plus periodic atomic training checkpoints and an
#     explicit resume; with CKPT_EVERY=0 and RESUME=0 the trainer runs exactly as v1 (proofs in reports/libero_trainer_resume.md);
#   - CKPT_EVERY (default 1000 steps), CKPT_KEEP (default 2), RESUME (default 0) reach the in-job launcher;
#   - pre-flight lists the run id's existing checkpoints (gs://.../<run_id>/ckpt/step_K/manifest.json); RESUME=0 still
#     needs an empty output prefix; RESUME=1 needs at least one checkpoint and no exported bundle (dry runs only warn);
#   - RESUME=1 jobs are named a15_lbft_<arm>mr and budget only the remaining steps; outputs under logs/libero_resume.
#   bash stage/libero_resume/submit_ft_matched_8k_v2.sh b0 <start_bundle_uri> <weights_sha256> dry|submit
#   RESUME=1 bash stage/libero_resume/submit_ft_matched_8k_v2.sh b0 <start_bundle_uri> <weights_sha256> dry|submit
set -uo pipefail
cd /scratch/jjyeung/orch_home_distill/bluesky_20261128 || exit 2
ARM="${1:?b0|b1}"; URI="${2:?bundle uri}"; WSHA="${3:?weights sha256}"; MODE="${4:?dry|submit}"
URI="${URI%/}"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
HELPER=stage/libero_3pass/orchard_submit_gcs_ft.sh
HELPER_SHA_EXPECT=$(sha256sum "${HELPER}" | awk '{print $1}')
L=logs/libero_resume
mkdir -p "${L}"
STEPS=8000
TIME_LIMIT="${TIME_LIMIT:-1-00:00:00}"
VLA_TAR_URI=gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v2.tar.zst
VLA_TAR_SHA=64aaab9cff47605f1fd3ac0362ee4134e51a8c9dc3c0ad9bd9fe7cafc3f109bb
CKPT_EVERY="${CKPT_EVERY:-1000}"
CKPT_KEEP="${CKPT_KEEP:-2}"
RESUME="${RESUME:-0}"
S3_TAR_SHA=159e269ea92bfb5940f50d97210cb3a9f966d334e0dfffce0a9dd7912324ef0b

die() { echo "FT_CHECK_FAIL $*"; exit 1; }
ok() { echo "FT_CHECK_OK $*"; }

case "${MODE}" in dry|submit) ;; *) die "mode must be dry or submit";; esac
case "${ARM}" in b0|b1) ;; *) die "arm must be b0 or b1";; esac
case "${RESUME}" in 0|1) ;; *) die "RESUME must be 0 or 1";; esac
[[ "${CKPT_EVERY}" =~ ^[1-9][0-9]*$ ]] || die "CKPT_EVERY=${CKPT_EVERY} must be a positive step count"
[[ "${CKPT_KEEP}" =~ ^[1-9][0-9]*$ ]] || die "CKPT_KEEP=${CKPT_KEEP}"
[[ "${VLA_TAR_SHA}" =~ ^[0-9a-f]{64}$ ]] || die "code tar v2 sha256 not pinned"
STANDIN=0
if [[ "${URI}" =~ ^gs://cmu-gpucloud-jjyeung/spatial_v2/(lb_shell_${ARM}_s2step0)/consolidated_bundle$ ]]; then
  RUNDIR="${BASH_REMATCH[1]}"
elif [ "${MODE}" = dry ] && [ "${ALLOW_STANDIN:-0}" = 1 ] && [[ "${URI}" =~ ^gs://cmu-gpucloud-jjyeung/spatial_v2/([A-Za-z0-9_.-]+)/consolidated_bundle$ ]]; then
  RUNDIR="standin_${BASH_REMATCH[1]}"; STANDIN=1
  echo "FT_CHECK_WARN stand-in start bundle ${URI} (dry run only)"
else
  die "bundle uri ${URI} is not gs://cmu-gpucloud-jjyeung/spatial_v2/lb_shell_${ARM}_s2step0/consolidated_bundle"
fi
[[ "${WSHA}" =~ ^[0-9a-f]{64}$ ]] || die "weights sha256 must be 64 lower-case hex"
[[ "${STEPS}" =~ ^[1-9][0-9]*$ ]] || die "STEPS=${STEPS}"
S8="${WSHA:0:8}"
RUN_ID="s4_lb_${RUNDIR}_${S8}_d5_s0_s17_k$((STEPS / 1000))"
[ $((STEPS % 1000)) -eq 0 ] || RUN_ID="s4_lb_${RUNDIR}_${S8}_d5_s0_s17_n${STEPS}"
OUT="gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/${RUN_ID}"
LIVE="gs://cmu-gpucloud-jjyeung/orchard_live_logs/${RUN_ID}"
JOB_NAME="a15_lbft_${ARM}m"
[ "${RESUME}" = 1 ] && JOB_NAME="a15_lbft_${ARM}mr"
TAG="ftm_${ARM}_${S8}_${MODE}_$(date -u +%Y%m%dT%H%M%SZ)"
echo "FT_PLAN uri=${URI} sha=${WSHA} run_id=${RUN_ID} out=${OUT} live=${LIVE} job=${JOB_NAME} steps=${STEPS} time=${TIME_LIMIT} mode=${MODE} code=${VLA_TAR_URI} ckpt_every=${CKPT_EVERY} ckpt_keep=${CKPT_KEEP} resume=${RESUME}"

# --- 1. bundle identity (small files) ---
# A Stage-2 export has no manifest.json (Codex cross-check finding 2); its independent sha record is the launcher's
# cold_reload_receipt.json one directory above the bundle (status PASS, weights_sha256). A stand-in Stage-3 bundle has
# manifest.json instead; it is accepted only in dry mode with ALLOW_STANDIN=1.
TMPD=$(mktemp -d "${L}/ftchk.XXXXXX")
for f in dtype_manifest.json model_consolidated.safetensors.sha256 model_config.json; do
  "${G}" storage cp "${URI}/${f}" "${TMPD}/${f}" > "${TMPD}/cp_${f}.log" 2>&1 || die "cannot read ${URI}/${f} (see ${TMPD}/cp_${f}.log)"
done
if [ "${STANDIN}" = 1 ] && "${G}" storage cp "${URI}/manifest.json" "${TMPD}/third.json" > "${TMPD}/cp_third.log" 2>&1; then
  echo "FT_CHECK_WARN stand-in: third sha record is manifest.json"
else
  STANDIN_RCPT=1
  "${G}" storage cp "${URI%/consolidated_bundle}/cold_reload_receipt.json" "${TMPD}/third.json" > "${TMPD}/cp_third.log" 2>&1 || die "cannot read ${URI%/consolidated_bundle}/cold_reload_receipt.json"
fi
"${PY}" -B -I - "${TMPD}" "${WSHA}" "$([ "${STANDIN_RCPT:-0}" = 1 ] && echo 0 || echo "${STANDIN}")" <<'PY' || die "bundle files do not all record weights_sha256=${WSHA}"
import json, os, sys
d, want, standin = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
dm = json.load(open(os.path.join(d, "dtype_manifest.json"))).get("weights_sha256")
th = json.load(open(os.path.join(d, "third.json")))
sc = open(os.path.join(d, "model_consolidated.safetensors.sha256")).read().split()[0]
ok_status = standin or th.get("status") == "PASS"
print(f"  dtype_manifest={dm} {'manifest' if standin else 'cold_reload_receipt'}={th.get('weights_sha256')} status={th.get('status')} sidecar={sc}")
sys.exit(0 if dm == th.get("weights_sha256") == sc == want and ok_status else 1)
PY
ok "dtype_manifest.json, the .sha256 sidecar and the cold-reload receipt (stand-in: manifest.json) record ${WSHA}"
"${G}" storage ls -l "${URI}/model_consolidated.safetensors" 2>/dev/null | grep -q 'model_consolidated.safetensors' || die "weights object missing"
ok "weights object present: $("${G}" storage ls -l "${URI}/model_consolidated.safetensors" 2>/dev/null | head -1 | awk '{print $1" B"}')"
BLS=$("${G}" storage ls "${URI}/" 2>/dev/null) || die "cannot list ${URI}/"
printf '%s\n' "${BLS}" | grep -q -E '/(bundle_config\.json|model\.safetensors)$' && die "bundle holds unified-format files the loader would prefer over model_consolidated.safetensors"
ok "bundle has no unified-format files ($(printf '%s\n' "${BLS}" | grep -c .) objects listed)"

# --- 2. the start bundle is the Stage-2 step-0 model (no training) ---
"${PY}" -B -I - "${TMPD}/model_config.json" <<'PY' > "${TMPD}/step0.txt" 2>&1; S0RC=$?
import json, sys
c = json.load(open(sys.argv[1]))
steps, ts = c.get("optimizer_steps"), c.get("trained_subsystems") or {}
print(f"  optimizer_steps={steps} trained_subsystems={ts} vla_head_mode={c.get('vla_head_mode')} whole_vis_mask_prob={c.get('whole_vis_mask_prob')} slot_gate_init={c.get('slot_gate_init')}")
sys.exit(0 if steps == 0 and not any(ts.values()) and c.get("vla_head_mode") == "none" else 1)
PY
cat "${TMPD}/step0.txt"
if [ "${S0RC}" -eq 0 ]; then ok "start bundle records optimizer_steps 0, no trained subsystem, vla_head_mode none"
elif [ "${STANDIN}" = 1 ]; then echo "FT_CHECK_WARN stand-in is not a step-0 bundle (dry run only)"
else die "start bundle is not an untrained Stage-2 step-0 export"; fi

# --- 3. output prefix and existing checkpoints of this run id ---
"${G}" storage ls -l "${VLA_TAR_URI}" 2>/dev/null | grep -q 'vla_libero_s2_code_v2.tar.zst$' || die "code tar ${VLA_TAR_URI} not found"
"${G}" storage cat "${VLA_TAR_URI}.sha256" 2>/dev/null | grep -q "^${VLA_TAR_SHA} " || die "${VLA_TAR_URI}.sha256 does not record ${VLA_TAR_SHA}"
ok "code tar v2 ${VLA_TAR_URI} present, sidecar records ${VLA_TAR_SHA}"
CKPTS=$("${G}" storage ls "${OUT}/ckpt/*/manifest.json" 2>/dev/null | sed -n 's#^.*/\(step_[0-9]\{6\}\)/manifest\.json$#\1#p' | sort)
NEWEST=$(printf '%s\n' "${CKPTS}" | grep . | tail -n 1)
echo "FT_CKPT_LIST run_id=${RUN_ID} checkpoints with a manifest: [$(printf '%s\n' "${CKPTS}" | grep . | tr '\n' ' ')] newest=${NEWEST:-none}"
K_DONE=0
if [ "${RESUME}" = 0 ]; then
  LS_OUT=$("${G}" storage ls "${OUT}/" 2>&1); LS_RC=$?
  if [ "${LS_RC}" -eq 0 ]; then die "output prefix ${OUT}/ is not empty (RESUME=1 continues a run that left checkpoints)"; fi
  printf '%s\n' "${LS_OUT}" | grep -q "matched no objects" || die "cannot tell whether ${OUT}/ is empty: ${LS_OUT}"
  ok "output prefix ${OUT}/ is empty"
else
  "${G}" storage ls "${OUT}/vla_consolidated_bundle/" >/dev/null 2>&1 && die "${OUT}/vla_consolidated_bundle/ exists: the run finished, nothing to resume"
  if [ -n "${NEWEST}" ]; then
    K_DONE=$((10#${NEWEST#step_}))
    ok "RESUME=1: the job resumes from the newest checkpoint that verifies (${NEWEST}, step ${K_DONE}; older: fallback)"
  elif [ "${MODE}" = dry ]; then
    echo "FT_CHECK_WARN RESUME=1 but ${OUT}/ckpt/ holds no checkpoint yet (dry run only; a submission is refused)"
  else
    die "RESUME=1 but ${OUT}/ckpt/ holds no checkpoint with a manifest"
  fi
fi

# --- 4. time budget ---
TL_S=$("${PY}" -B -I -c '
import sys
t = sys.argv[1]; d = 0
if "-" in t: d, t = t.split("-"); d = int(d)
p = [int(x) for x in t.split(":")]
while len(p) < 3: p.insert(0, 0)
print(d * 86400 + p[0] * 3600 + p[1] * 60 + p[2])' "${TIME_LIMIT}")
# Code v2: remaining steps only on a resume, plus 180 s per checkpoint written and 900 s to download checkpoints.
read -r NEED_LO NEED_HI NEED_PESS <<< "$("${PY}" -B -I -c '
import sys
n, k, e, r = (int(x) for x in sys.argv[1:5])
left = n - k
extra = 180 * len([s for s in range(k + 1, n) if s % e == 0]) + (900 if r else 0)
print(round(left*8.01+381+extra), round(left*8.56+381+extra), round(left*9.84+381+extra))' "${STEPS}" "${K_DONE}" "${CKPT_EVERY}" "${RESUME}")"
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
  RUN_EVAL RUN_ID CKPT_EVERY CKPT_KEEP RESUME TEST_KILL_AFTER_STEP SEALED_BUNDLE_DIR SEED SHARDING SKIP_GCS_UPLOAD SKIP_IMPORT_PREFLIGHT SKIP_TMP_SPACE_CHECK STEPS SUBSET SUBSET_JSON \\
  SYNTHETIC_SMOKE TOKENIZER_PATH WARMUP_STEPS WORK_ROOT GCS_CODE_TAR GCS_EXTRA_CODE_TAR SBATCH_EXTRA ORCH_SUBMIT_DRY_RUN ORCH_BUCKET \\
  EXPECT_CODE_TAR_SHA256 EXPECT_EXTRA_CODE_TAR_SHA256 EXPECT_SEALED_WEIGHTS_SHA256 PYTHONPATH
export RUN_ID=${RUN_ID} SUBSET=d5_s0 STEPS=${STEPS} WARMUP_STEPS=300 SEED=17 RUN_EVAL=0 \\
  GCS_SEALED_BUNDLE=${URI} EXPECT_SEALED_WEIGHTS_SHA256=${WSHA} \\
  GCS_OUT_PREFIX=${OUT} GCS_LIVE_LOG_URI=${LIVE} \\
  GCS_CODE_TAR=${VLA_TAR_URI} EXPECT_CODE_TAR_SHA256=${VLA_TAR_SHA} EXPECT_EXTRA_CODE_TAR_SHA256=${S3_TAR_SHA} \\
  CKPT_EVERY=${CKPT_EVERY} CKPT_KEEP=${CKPT_KEEP} RESUME=${RESUME} \\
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
  echo 'echo "ENV EXPECT_SEALED_WEIGHTS_SHA256=${EXPECT_SEALED_WEIGHTS_SHA256} GCS_SEALED_BUNDLE=${GCS_SEALED_BUNDLE} GCS_OUT_PREFIX=${GCS_OUT_PREFIX} STEPS=${STEPS} SEED=${SEED} RUN_EVAL=${RUN_EVAL} SUBSET=${SUBSET} WARMUP_STEPS=${WARMUP_STEPS} EXPECT_CODE_TAR_SHA256=${EXPECT_CODE_TAR_SHA256} EXPECT_EXTRA_CODE_TAR_SHA256=${EXPECT_EXTRA_CODE_TAR_SHA256} GCS_CODE_TAR=${GCS_CODE_TAR} CKPT_EVERY=${CKPT_EVERY} CKPT_KEEP=${CKPT_KEEP} RESUME=${RESUME}"'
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
"${PY}" -B -I - "${L}/${TAG}_dry.out" "${JOB_NAME}" "${TIME_LIMIT}" "${WSHA}" "${URI}" "${OUT}" "${STEPS}" "${VLA_TAR_SHA}" "${S3_TAR_SHA}" "${VLA_TAR_URI}" "${CKPT_EVERY}" "${CKPT_KEEP}" "${RESUME}" <<'PY' || die "dry-run self-check failed (see ${L}/${TAG}_dry.out)"
import re, sys
txt = open(sys.argv[1]).read().splitlines()
name, tl, wsha, uri, out, steps, vsha, s3sha, vuri, cke, ckk, res = sys.argv[2:15]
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
            "RUN_EVAL": "0", "SUBSET": "d5_s0", "WARMUP_STEPS": "300", "EXPECT_CODE_TAR_SHA256": vsha, "EXPECT_EXTRA_CODE_TAR_SHA256": s3sha,
            "GCS_CODE_TAR": vuri, "CKPT_EVERY": cke, "CKPT_KEEP": ckk, "RESUME": res}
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
echo "FT_WATCH start now: setsid nohup bash stage/libero_resume/watch_ft8k_v2.sh ${JOB} ${RUN_ID} ${ARM} > ${L}/watch_ft8k_v2_${JOB}.nohup 2>&1 < /dev/null &"
