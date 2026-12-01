#!/usr/bin/env bash
# Acceptance check of a finished Orchard Stage-2 or Stage-3 run from small files only (no weight download).
#   bash accept_bundle.sh s2 <job_id> <run_id> <gcs_out_prefix> <live_log_prefix> <expect_steps> <expect_qa_rows> [expect_parent_sha]
#   bash accept_bundle.sh s3 <job_id> <run_id> <gcs_out_prefix> <live_log_prefix> <expect_steps> <expect_qa_rows> <expect_parent_sha>
# Copies the receipts into logs/<run_id>/ (refuses if that directory already exists), then prints one line per check and
# ACCEPT_PASS or ACCEPT_FAIL. Read-only on Orchard (one sacct) and on GCS.
set -uo pipefail
KIND="${1:?s2|s3}"; JOB="${2:?job}"; RUN="${3:?run id}"; OUTP="${4:?gcs out prefix}"; LIVE="${5:?live log prefix}"
STEPS="${6:?steps}"; QA="${7:?qa rows}"; PSHA="${8:-}"
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
L="${ACCEPT_DIR:-${WS}/logs/${RUN}}"
[ -e "${L}" ] && { echo "FATAL: ${L} exists; not replacing it" >&2; exit 2; }
mkdir -p "${L}/consolidated_bundle"
sacct_line=$(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard "sacct -j ${JOB} -X -n -P -o State,ExitCode,Elapsed,Start,End,NodeList; sacct -j ${JOB}.batch -n -P -o MaxRSS" 2>/dev/null | tr '\n' ' ')
echo "${sacct_line}" > "${L}/sacct.txt"
for f in run_summary.json train_log.jsonl config_summary.json cold_reload_receipt.json live_state_digest.json; do
  timeout 120 "${G}" storage cp -q "${OUTP}/${f}" "${L}/${f}" >/dev/null 2>&1 || echo "absent ${OUTP}/${f}" >> "${L}/absent.txt"
done
for f in dtype_manifest.json manifest.json model_config.json model_consolidated.safetensors.sha256; do
  timeout 120 "${G}" storage cp -q "${OUTP}/consolidated_bundle/${f}" "${L}/consolidated_bundle/${f}" >/dev/null 2>&1 || echo "absent ${OUTP}/consolidated_bundle/${f}" >> "${L}/absent.txt"
done
timeout 120 "${G}" storage ls -l -r "${OUTP}/" > "${L}/gcs_listing.txt" 2>/dev/null
timeout 120 "${G}" storage objects describe "${OUTP}/consolidated_bundle/model_consolidated.safetensors" --format='value(size,generation,update_time)' > "${L}/weights_object.txt" 2>/dev/null
timeout 120 "${G}" storage cat "${LIVE}/job_${JOB}.out" > "${L}/job_${JOB}.out.snapshot" 2>/dev/null
timeout 120 "${G}" storage cat "${LIVE}/job_${JOB}.err" > "${L}/job_${JOB}.err.snapshot" 2>/dev/null
python3 -I - "${KIND}" "${L}" "${JOB}" "${STEPS}" "${QA}" "${PSHA}" "${OUTP}" <<'PY'
import sys, json, os, re, math
kind, L, job, steps, qa, psha, outp = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5]), sys.argv[6], sys.argv[7]
res = []
def chk(name, ok, detail=""):
    res.append(ok); print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}")
def js(p):
    try: return json.load(open(os.path.join(L, p)))
    except Exception as e: return None
sac = open(os.path.join(L, "sacct.txt")).read().strip()
chk("sacct COMPLETED 0:0", sac.startswith("COMPLETED|0:0|"), sac)
out = open(os.path.join(L, f"job_{job}.out.snapshot"), errors="replace").read() if os.path.exists(os.path.join(L, f"job_{job}.out.snapshot")) else ""
tl = []
try:
    tl = [json.loads(l) for l in open(os.path.join(L, "train_log.jsonl")) if l.strip()]
except Exception: pass
st = sorted({int(r.get("step", -1)) for r in tl})
chk("train_log steps", st == list(range(1, steps + 1)), f"{len(st)} distinct steps, first {st[:1]} last {st[-1:]}")
bad = []
for r in tl:
    for k, v in r.items():
        if isinstance(v, (int, float)) and not isinstance(v, bool) and not math.isfinite(v): bad.append((r.get("step"), k))
    for k, v in r.items():
        if isinstance(v, str) and v.lower() in ("nan", "inf", "-inf", "infinity", "-infinity"): bad.append((r.get("step"), k))
chk("every logged number finite", not bad and len(tl) > 0, f"{len(tl)} rows, non-finite {bad[:5]}")
dm = js("consolidated_bundle/dtype_manifest.json") or {}
w = dm.get("weights_sha256")
side = open(os.path.join(L, "consolidated_bundle/model_consolidated.safetensors.sha256")).read().split()[0] if os.path.exists(os.path.join(L, "consolidated_bundle/model_consolidated.safetensors.sha256")) else None
cr = js("cold_reload_receipt.json") or {}
rs = js("run_summary.json") or {}
srcs = {"dtype_manifest": w, "sidecar": side, "cold_reload": cr.get("weights_sha256")}
if kind == "s2":
    srcs["run_summary.consolidated_bundle"] = (rs.get("consolidated_bundle") or {}).get("weights_sha256")
else:
    mf = js("consolidated_bundle/manifest.json") or {}
    srcs["manifest.json"] = mf.get("weights_sha256")
    srcs["run_summary.export"] = (rs.get("export") or {}).get("weights_sha256")
    srcs["run_summary.manifest"] = (rs.get("manifest") or {}).get("weights_sha256")
vals = set(srcs.values())
chk("weights_sha256 agrees across sources", len(vals) == 1 and w is not None and re.fullmatch(r"[0-9a-f]{64}", w or "") is not None, json.dumps(srcs))
m = re.findall(r"Verified GCS upload \((\d+) bytes(?:, sha256=([0-9a-f]{64}))?\)", out)
osz = open(os.path.join(L, "weights_object.txt")).read().split() if os.path.exists(os.path.join(L, "weights_object.txt")) else []
gsz = int(osz[0]) if osz else -1
chk("GCS object size = launcher-verified size", bool(m) and int(m[-1][0]) == gsz, f"log {m[-1] if m else None} gcs {osz}")
if m and m[-1][1]: chk("launcher upload sha = weights_sha256", m[-1][1] == w, m[-1][1])
done = re.findall(r"Spatial-V2 Stage-\d complete[^\n]*", out)
chk("completion line in job log", bool(done), done[-1] if done else "none")
fp32 = dm.get("gated_deltanet_fp32_count", dm.get("fp32_count"))
if fp32 is None:
    # count FP32 GatedDeltaNet tensors in the manifest
    tens = dm.get("tensors") or dm.get("fp32_tensors") or dm.get("dtypes") or {}
    names = tens if isinstance(tens, list) else [k for k, v in tens.items() if "32" in str(v)]
    fp32 = len([n for n in names if re.search(r"linear_attn|gated_delta|A_log|dt_bias", str(n))])
chk("72 FP32 GDN tensors (manifest)", int(fp32) == 72, f"{fp32}")
crf = cr.get("gated_deltanet_fp32_count", cr.get("verified_fp32_count"))
chk("72 FP32 GDN tensors (cold reload)", crf == 72, f"{crf}")
da3 = [k for k in json.dumps(dm).split('"') if "da3_metric" in k and k != "da3_metric_exported"]
chk("no da3_metric tensors in manifest", not da3 and dm.get("da3_metric_exported", False) is False, f"{da3[:3]} da3_metric_exported={dm.get('da3_metric_exported')}")
if kind == "s2":
    chk("cold reload PASS", cr.get("status") == "PASS", json.dumps(cr.get("parity_metrics")))
    v0 = rs.get("vision_step0_check") or {}; v1 = rs.get("vision_end_check") or {}
    chk("base_vision_trainable_params=0 step0 and end", v0.get("base_vision_trainable_params") == 0 and v1.get("base_vision_trainable_params") == 0, f"{v0.get('base_vision_trainable_params')} {v1.get('base_vision_trainable_params')}")
    chk("base_vision_sha256 match", rs.get("base_vision_sha256_match") is True, f"{v0.get('base_vision_sha256')} -> {v1.get('base_vision_sha256')}")
    jr = rs.get("startup_join_receipt") or {}
    if not jr:
        jl = re.findall(r"\[Stage-2 Join Receipt\] (\{[^\n]*\})", out); jr = json.loads(jl[-1]) if jl else {}
    chk("start-up join", jr.get("e05_matched_rows") == qa and jr.get("e05_matched_captures") == 202, f"rows {jr.get('e05_matched_rows')} captures {jr.get('e05_matched_captures')} k1 {jr.get('k1_captures')}")
    chk("steps in run_summary", rs.get("steps") == steps, f"{rs.get('steps')}")
else:
    chk("cold reload ok", cr.get("ok") is True and cr.get("state_digest_match_live") is True, f"ok={cr.get('ok')} digest_match={cr.get('state_digest_match_live')} kv={cr.get('kv_cache_vs_full_max_abs_diff')}")
    mf = js("consolidated_bundle/manifest.json") or {}
    pl = re.findall(r"\[Stage-3 Load\] (\{[^\n]*\})", out); ld = json.JSONDecoder().raw_decode(pl[-1])[0] if pl else {}
    chk("parent sha = expected", ld.get("weights_sha256") == psha, f"{ld.get('weights_sha256')}")
    chk("optimizer steps", cr.get("parent_optimizer_steps") == steps, f"{cr.get('parent_optimizer_steps')}")
    chk("base_vision_sha256_match", rs.get("base_vision_sha256_match") is True and (rs.get("vision_end") or {}).get("base_vision_trainable_params") == 0, f"{rs.get('base_vision_sha256_match')}")
    dl = re.findall(r"\[Stage-3 Data\] (\{[^\n]*\})", out); d = json.JSONDecoder().raw_decode(dl[-1])[0] if dl else {}
    chk("T1 data line", d.get("qa") == qa and (d.get("join_stats") or {}).get("rejected") == 0 and abs(float(d.get("replay_frac_effective", -1)) - 0.25) < 0.01, f"qa {d.get('qa')} rejected {(d.get('join_stats') or {}).get('rejected')} frac {d.get('replay_frac_effective')}")
print(f"weights_sha256={w}")
print(f"gcs_weights_object={osz}")
print("ACCEPT_PASS" if all(res) else "ACCEPT_FAIL")
PY
