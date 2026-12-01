# --- B1' export GCS staging (b1prime eval wrapper). Defines b1p_stage_from_gcs; runs nothing on its own. ---
# Called inside the Orchard job after the code tar is verified and before the unchanged launcher starts.
# Active only when B1P_EXPORT_URI is set (gs://.../b1prime_hf.tar written by stage/b1prime/b1prime/train_b1prime.py).
# Copies the tar and its .sha256 sidecar to B1P_STAGE_DIR (job-local /tmp), requires
#   sha256(tar) == sidecar == B1P_EXPORT_SHA256 (pinned per arm; the evaluator's identity hash covers names and sizes
#   only, so this pin is what tells the two learning-rate arms apart),
#   sha256(verified GCS_CODE_TAR copy) == B1P_EXPECT_CODE_SHA256,
#   members == export/, export/model.safetensors.index.json, export/model-NNNNN-of-NNNNN.safetensors only,
# then leaves HF_BASELINE_TAR=${B1P_STAGE_DIR}/b1prime_hf.tar for the launcher's own HF-tar staging
# (HF_BASELINE_TAR_SUBDIR=export, metadata borrowed from HF_BASELINE_CONFIG_DIR). Any mismatch exits 5.
b1p_stage_from_gcs() {
  [ -n "${B1P_EXPORT_URI:-}" ] || return 0
  local dir="${B1P_STAGE_DIR:-/tmp/b1p_eval}" pin="${B1P_EXPORT_SHA256:-}" code_pin="${B1P_EXPECT_CODE_SHA256:-}"
  local out t0 got want code_got bad n_w
  out="${dir}/b1prime_hf.tar"
  t0=$(date +%s)
  b1p_die() { echo "B1P_STAGE_REFUSED: $*" >&2; exit 5; }
  echo "[b1p_stage] $(date -u +%FT%TZ) export=${B1P_EXPORT_URI} dest=${out}"
  [[ "${pin}" =~ ^[0-9a-f]{64}$ ]] || b1p_die "B1P_EXPORT_SHA256 is not a 64-hex sha256 (placeholder unfilled?): ${pin}"
  [[ "${code_pin}" =~ ^[0-9a-f]{64}$ ]] || b1p_die "B1P_EXPECT_CODE_SHA256 is not a 64-hex sha256: ${code_pin}"
  [ "${HF_BASELINE_TAR:-}" = "${out}" ] || b1p_die "HF_BASELINE_TAR=${HF_BASELINE_TAR:-<unset>} must be ${out}"
  [ "${HF_BASELINE_TAR_SUBDIR:-}" = "export" ] || b1p_die "HF_BASELINE_TAR_SUBDIR=${HF_BASELINE_TAR_SUBDIR:-<unset>} must be export"
  code_got=$(sha256sum "${W}/stage/$(basename "${GCS_CODE_TAR}")" | awk '{print $1}')
  echo "[b1p_stage] code tar $(basename "${GCS_CODE_TAR}") sha256=${code_got} pinned=${code_pin}"
  [ "${code_got}" = "${code_pin}" ] || b1p_die "code tar sha256 ${code_got} != pinned ${code_pin}"
  mkdir -p "${dir}"
  [ ! -e "${out}" ] || b1p_die "${out} already exists; refusing to reuse it"
  gcloud storage cp "${B1P_EXPORT_URI}" "${out}" || b1p_die "copy of ${B1P_EXPORT_URI} failed"
  gcloud storage cp "${B1P_EXPORT_URI}.sha256" "${out}.sha256" || b1p_die "copy of ${B1P_EXPORT_URI}.sha256 failed"
  want=$(awk '{print $1}' "${out}.sha256")
  got=$(sha256sum "${out}" | awk '{print $1}')
  echo "[b1p_stage] b1prime_hf.tar bytes=$(stat -c %s "${out}") sha256=${got} sidecar=${want} pinned=${pin}"
  [ "${got}" = "${want}" ] || b1p_die "tar sha256 ${got} != sidecar ${want}"
  [ "${got}" = "${pin}" ] || b1p_die "tar sha256 ${got} != pinned ${pin}"
  tar -tf "${out}" > "${dir}/members.txt" || b1p_die "tar -tf failed"
  bad=$(grep -v -E '^export/$|^export/model\.safetensors\.index\.json$|^export/model-[0-9]{5}-of-[0-9]{5}\.safetensors$' "${dir}/members.txt" || true)
  [ -z "${bad}" ] || b1p_die "unexpected tar members: $(printf '%s' "${bad}" | head -5 | tr '\n' ' ')"
  grep -qx 'export/model.safetensors.index.json' "${dir}/members.txt" || b1p_die "tar lacks export/model.safetensors.index.json"
  n_w=$(grep -c -E '^export/model-[0-9]{5}-of-[0-9]{5}\.safetensors$' "${dir}/members.txt" || true)
  [ "${n_w:-0}" -ge 1 ] || b1p_die "tar has no weight shards"
  echo "B1P_STAGE_OK $(date -u +%FT%TZ) elapsed_s=$(( $(date +%s) - t0 )) sha256=${got} shards=${n_w} HF_BASELINE_TAR=${HF_BASELINE_TAR} subdir=${HF_BASELINE_TAR_SUBDIR}"
}
# --- end B1' export GCS staging ---
