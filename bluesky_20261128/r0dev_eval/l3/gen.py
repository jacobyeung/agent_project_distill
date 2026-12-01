import os
W = os.path.dirname(os.path.abspath(__file__))
SNAP = "/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a"
OUT = "gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261201"
CODE = "gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11_r0dev.tar.zst"
CLEAR = ("for v in $(compgen -v | grep -E '^(M544_|HF_|GCS_|EXPECTED_|EVAL_|ARM$|CODE_|WORK_ROOT$|STAGE_ROOT$|E_SV$|PYTHON_BIN$|PYTHONPATH$|DA3_|"
         "TOKENIZER_PATH$|NUM_|DTYPE$|INPUT_BUILDER$|MAX_NEW_TOKENS$|BENCHMARKS$|SHARD_STAGGER_S$|MIN_FREE_TMP_GIB$|SKIP_TMP_SPACE_CHECK$|RUN_ID$|ORCH_|SBATCH_EXTRA$)'); do unset \"$v\"; done")
M544 = {"ARM": "N1", "M544_GCS_PREFIX": "gs://cmu-gpucloud-jjyeung/q8/8865619b/469ddece_mstop.tar", "M544_STAGE_DIR": "/tmp/m544_b1",
        "HF_BASELINE_TAR": "/tmp/m544_b1/mstop.tar", "HF_BASELINE_TAR_SUBDIR": "m544/full_weights", "HF_BASELINE_CONFIG_DIR": SNAP,
        "HF_MODEL_ID": "B1/m544_spatial_sft", "EXPECTED_HF_BASELINE_ID": "8f8d059a42e526f53ea656163fc799e7c6d71f6de92bb297e537b3afb84b3ea2",
        "HF_THINK_MODE": "nothink", "HF_PROCESSOR": "image_only", "HF_FORMAT_INSTRUCTION": "1"}
ARMS = {
  "b0_prefill32": ("helper_fd431f55.sh", "a15_r0_b0", "128G", "03:00:00",
      {"HF_BASELINE_DIR": SNAP, "HF_THINK_MODE": "nothink", "HF_PROCESSOR": "image_only", "HF_FORMAT_INSTRUCTION": "1",
       "HF_PREFILL_ANSWER": "1", "MAX_NEW_TOKENS": "32"}),
  "b1_free256": ("helper_m544_688d689b.sh", "a15_r0_b1f", "128G", "03:00:00", {**M544, "HF_PREFILL_ANSWER": "0", "MAX_NEW_TOKENS": "256"}),
  "b1_prefill32": ("helper_m544_688d689b.sh", "a15_r0_b1p", "128G", "03:00:00", {**M544, "HF_PREFILL_ANSWER": "1", "MAX_NEW_TOKENS": "32"}),
  "v11_9d0dbf45": ("helper_fd431f55.sh", "a15_r0_v11", "256G", "02:00:00",
      {"GCS_BUNDLE_URI": "gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_final/consolidated_bundle",
       "EXPECTED_BUNDLE_SHA256": "9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad", "MAX_NEW_TOKENS": "32"}),
  "s2parent_5529a5a3": ("helper_fd431f55.sh", "a15_r0_s2p", "256G", "02:00:00",
      {"GCS_BUNDLE_URI": "gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final/consolidated_bundle",
       "EXPECTED_BUNDLE_SHA256": "5529a5a3cf663e956210cb0927dbcc86b27595812e64df3537e83b9716f07385", "MAX_NEW_TOKENS": "32"}),
}
for arm, (helper, jname, mem, tlim, env) in ARMS.items():
    sb = f"-J {jname} -A mt01 -p general -q general_qos --gpus-per-node=1 -c 16 --mem={mem} --time={tlim} --no-requeue"
    full = {"RUN_ID": f"r0dev_{arm}_20261201", **env, "NUM_SHARDS": "1", "BENCHMARKS": "r0_dev", "GCS_CODE_TAR": CODE,
            "GCS_EXTRA_CODE_TAR": "", "GCS_OUT_URI": f"{OUT}/{arm}", "GCS_LIVE_LOG_URI": f"{OUT}/live_logs/{arm}", "SBATCH_EXTRA": sb}
    exp = "export " + " \\\n  ".join(f'{k}="{v}"' for k, v in full.items())
    hb = open(os.path.join(W, helper)).read()
    envlist = 'echo "== env"; env | grep -E "^(M544_|HF_|GCS_|EXPECTED_|EVAL_|ARM=|CODE_|NUM_|MAX_NEW|BENCHMARKS=|RUN_ID=|ORCH_|SBATCH_EXTRA=)" | sort'
    dry = f"""# DRY RUN for L3 arm {arm} (self-checking). Run: timeout 120 ssh orchard 'bash -s' < {arm}_dry.sh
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
    sub = f"""# SUBMIT L3 arm {arm}. Run: timeout 120 ssh orchard 'bash -s' < {arm}_submit.sh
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
