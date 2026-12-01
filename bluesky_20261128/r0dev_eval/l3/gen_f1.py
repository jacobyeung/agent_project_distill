"""Generate the F1 control scripts (B1 = m544 under B0's protocol on the G1 slice).

Same template as gen.py (L3 arms). Differences from the R0-dev B1 arms: the sealed evaluation tar that job
178345 uses (spatial_v2_code_s3_v11.tar.zst, sha256 159e269e...), BENCHMARKS=vsi5130,dsi with the G1 slice
manifests (GCS_MANIFESTS_URI=.../g1_manifests_v1, EVAL_EXTRA_ARGS=--allow-count-mismatch, both as in 178345),
and B0's decode protocol: nothink, image_only, HF_FORMAT_INSTRUCTION=1, HF_PREFILL_ANSWER=1, MAX_NEW_TOKENS=32.
"""
import os
W = os.path.dirname(os.path.abspath(__file__))
SNAP = "/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a"
BASE = "gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/debug_s3_qa_gap"
SEALED_CODE = "gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst"
CLEAR = ("for v in $(compgen -v | grep -E '^(M544_|HF_|GCS_|EXPECTED_|EVAL_|ARM$|CODE_|WORK_ROOT$|STAGE_ROOT$|E_SV$|PYTHON_BIN$|PYTHONPATH$|DA3_|"
         "TOKENIZER_PATH$|NUM_|DTYPE$|INPUT_BUILDER$|MAX_NEW_TOKENS$|BENCHMARKS$|SHARD_STAGGER_S$|MIN_FREE_TMP_GIB$|SKIP_TMP_SPACE_CHECK$|RUN_ID$|ORCH_|SBATCH_EXTRA$)'); do unset \"$v\"; done")
arm, helper, jname, mem, tlim = "f1_b1_prefill_slice", "helper_m544_688d689b.sh", "a15_f1_b1p", "128G", "03:00:00"
full = {"RUN_ID": "dbg_s3qa_f1_b1_prefill_slice_v1",
        "ARM": "N1", "M544_GCS_PREFIX": "gs://cmu-gpucloud-jjyeung/q8/8865619b/469ddece_mstop.tar", "M544_STAGE_DIR": "/tmp/m544_b1",
        "HF_BASELINE_TAR": "/tmp/m544_b1/mstop.tar", "HF_BASELINE_TAR_SUBDIR": "m544/full_weights", "HF_BASELINE_CONFIG_DIR": SNAP,
        "HF_MODEL_ID": "B1/m544_spatial_sft", "EXPECTED_HF_BASELINE_ID": "8f8d059a42e526f53ea656163fc799e7c6d71f6de92bb297e537b3afb84b3ea2",
        "HF_THINK_MODE": "nothink", "HF_PROCESSOR": "image_only", "HF_FORMAT_INSTRUCTION": "1",
        "HF_PREFILL_ANSWER": "1", "MAX_NEW_TOKENS": "32",
        "NUM_SHARDS": "1", "BENCHMARKS": "vsi5130,dsi",
        "GCS_MANIFESTS_URI": f"{BASE}/g1_manifests_v1", "EVAL_EXTRA_ARGS": "--allow-count-mismatch",
        "GCS_CODE_TAR": SEALED_CODE, "GCS_EXTRA_CODE_TAR": "",
        "GCS_OUT_URI": f"{BASE}/f1_b1_prefill_slice_v1", "GCS_LIVE_LOG_URI": f"{BASE}/live_logs/f1_b1_prefill_slice_v1",
        "SBATCH_EXTRA": f"-J {jname} -A mt01 -p general -q general_qos --gpus-per-node=1 -c 16 --mem={mem} --time={tlim} --no-requeue"}
exp = "export " + " \\\n  ".join(f'{k}="{v}"' for k, v in full.items())
hb = open(os.path.join(W, helper)).read()
envlist = 'echo "== env"; env | grep -E "^(M544_|HF_|GCS_|EXPECTED_|EVAL_|ARM=|CODE_|NUM_|MAX_NEW|BENCHMARKS=|RUN_ID=|ORCH_|SBATCH_EXTRA=)" | sort'
dry = f"""# DRY RUN for F1 arm {arm} (self-checking). Run: timeout 120 ssh orchard 'bash -s' < {arm}_dry.sh
BEFORE=$(squeue -u jjyeung -h -o "%i" | sort)
{CLEAR}
{exp}
{envlist}
OUT=$(ORCH_SUBMIT_DRY_RUN=1 bash -s eval_qa 2>&1 <<'HELPER_EOF'
{hb}HELPER_EOF
)
echo "== dry (first 3 lines)"; printf '%s\\n' "$OUT" | head -3
FIRST=$(printf '%s\\n' "$OUT" | grep -v -E '^(WARNING|$)' | head -1)
echo "== test-only"; sbatch --test-only -A mt01 -p general -q general_qos --nodes=1 --ntasks=1 --gpus-per-node=1 -c 16 --mem={mem} --time={tlim} --no-requeue --wrap true 2>&1
sleep 3; AFTER=$(squeue -u jjyeung -h -o "%i" | sort); NEW=$(comm -13 <(echo "$BEFORE") <(echo "$AFTER") | tr '\\n' ' ')
if [ "$FIRST" = "DRY RUN (not submitted):" ] && [ -z "${{NEW// /}}" ]; then echo "DRYRUN_CHECK PASS {arm}"; else echo "DRYRUN_CHECK FAIL {arm} first=[$FIRST] new_jobs=[$NEW]"; fi
"""
sub = f"""# SUBMIT F1 arm {arm}. Run: timeout 120 ssh orchard 'bash -s' < {arm}_submit.sh
{CLEAR}
{exp}
{envlist}
echo "== submit"; bash -s eval_qa <<'HELPER_EOF'
{hb}HELPER_EOF
echo "== squeue"; squeue -u jjyeung -h -o "%i %j %P %q %T %l %b %R" | grep {jname} || true
"""
open(os.path.join(W, f"{arm}_dry.sh"), "w").write(dry)
open(os.path.join(W, f"{arm}_submit.sh"), "w").write(sub)
print(arm, jname, mem, tlim)
