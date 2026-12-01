"""Generate the B1' evaluation wrapper: submit helper, per-(set, arm, protocol) dry/submit scripts, and the CPU load test.

B1' is evaluated exactly as B0 and B1: the unchanged launcher `spatial_v2/orchard_eval_qa_launch.sh` in HF-tar mode and
the unchanged `spatial_v2/eval_7bench_qa.py`. The only new piece is a staging function in the submit helper
(`b1p_stage_block.sh`, inserted into the campaign's `orchard_submit_gcs.sh` fd431f55 just before the launcher exec,
as the m544 variant did for B1) that copies the B1' export tar from GCS and checks it against its sidecar and a pin.

Settings follow `stage/b1prime/COMPARISON_RULE.md` section 2 (not amended):
  primary   HF_THINK_MODE=strip   HF_FORMAT_INSTRUCTION=0 HF_PREFILL_ANSWER=0 MAX_NEW_TOKENS=32 (R0-dev and benchmarks)
  secondary HF_THINK_MODE=nothink HF_FORMAT_INSTRUCTION=1 HF_PREFILL_ANSWER=1 MAX_NEW_TOKENS=32 (B0's protocol)
  HF_BASELINE_CONFIG_DIR = B0 snapshot c2022362, HF_PROCESSOR=image_only, HF_IMAGE_SIZE=320, 16 views, greedy, bf16.

usage: python gen_b1p_eval.py --out-dir DIR [--export-sha lr2e-6=SHA] [--export-sha lr1e-5=SHA] [--hf-identity SHA]
                              [--smoke-export-sha SHA]
Unfilled pins are written as __UNFILLED_<name>__; every submit script refuses to submit while one remains, and every
dry run says which are unfilled.
"""
import argparse
import base64
import difflib
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
BASE_HELPER = os.path.join(WS, "stage", "r0dev_eval", "l3", "helper_fd431f55.sh")
BASE_HELPER_SHA = "fd431f55c9853ae6a0d15c52734733cb9dd8bbde9d92c4d735f187f102cc23f9"
BLOCK = os.path.join(HERE, "b1p_stage_block.sh")
ANCHOR = 'echo "[orch_submit] verified code at ${W}/code; CODE_ROOT=${CODE_ROOT:-<unset>}"\ntrap - EXIT\n'

BUCKET = "gs://cmu-gpucloud-jjyeung"
SNAP = "/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a"
CODE = {
    "r0dev": (f"{BUCKET}/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11_r0dev.tar.zst",
              "b78cf62f142238b75feb46104802fc95ff7b0695e6da76b7f13cbd65bdd96d23"),
    "bench": (f"{BUCKET}/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst",
              "159e269ea92bfb5940f50d97210cb3a9f966d334e0dfffce0a9dd7912324ef0b"),
}
SETS = {  # set -> (BENCHMARKS, sbatch --time, job-name tag)
    "r0dev": ("r0_dev", "03:00:00", "r0"),
    "bench": ("vsi5130,revsi999,vsti450,dsi,egoexo4d_2ab", "08:00:00", "bn"),
}
ARMS = {"lr2e-6": f"{BUCKET}/spatial_v2/b1prime_v1/full_lr2e-6/b1prime_hf.tar",
        "lr1e-5": f"{BUCKET}/spatial_v2/b1prime_v1/full_lr1e-5/b1prime_hf.tar"}
PROTOCOLS = {
    "primary": {"HF_THINK_MODE": "strip", "HF_FORMAT_INSTRUCTION": "0", "HF_PREFILL_ANSWER": "0", "MAX_NEW_TOKENS": "32"},
    "secondary": {"HF_THINK_MODE": "nothink", "HF_FORMAT_INSTRUCTION": "1", "HF_PREFILL_ANSWER": "1", "MAX_NEW_TOKENS": "32"},
}
STAGE_DIR = "/tmp/b1p_eval"
CLEAR = ("for v in $(compgen -v | grep -E '^(B1P_|M544_|HF_|GCS_|EXPECTED_|EVAL_|ARM$|CODE_|WORK_ROOT$|STAGE_ROOT$|E_SV$|PYTHON_BIN$|PYTHONPATH$|DA3_|"
         "TOKENIZER_PATH$|NUM_|DTYPE$|INPUT_BUILDER$|MAX_NEW_TOKENS$|BENCHMARKS$|SHARD_STAGGER_S$|MIN_FREE_TMP_GIB$|SKIP_TMP_SPACE_CHECK$|RUN_ID$|ORCH_|SBATCH_EXTRA$)'); do unset \"$v\"; done")
ENVLIST = ('echo "== env"; env | grep -E "^(B1P_|M544_|HF_|GCS_|EXPECTED_|EVAL_|ARM=|CODE_|NUM_|MAX_NEW|BENCHMARKS=|RUN_ID=|ORCH_|SBATCH_EXTRA=)" | sort')

# CPU load test (preempt, no GPU): rows are TRAINING schedule entries (phase 2 of the B1' replay), never evaluation items.
K1_URI = f"{BUCKET}/spatial_v2/stage2_data_v1/k1_stage2_bundle.tar"
K1_SHA = "069d04a0c9000ab9f22ee8e2a35821ae7800a34f07bc658d7b64ee99d46baa04"
LAUNCHER_SHA_R0DEV = "63816f0fa38bc0fa57b443d2e373f8af7f8680fea8aad432d7c97b196f4b32e7"  # orchard_eval_qa_launch.sh in b78cf62f
LAUNCHER_HFTAR_LINES = (349, 374)    # the launcher's own HF-tar staging (elif HF_BASELINE_TAR branch body)
LAUNCHER_MODELARGS_LINES = (397, 408)  # the launcher's own MODEL_ARGS construction in HF-baseline mode
SMOKE_EXPORT = f"{BUCKET}/spatial_v2/b1prime_v1/smoke/b1prime_hf.tar"
SCHEDULE_P2 = os.path.join(WS, "logs", "b1prime", "proof_178588", "schedule_p2.jsonl")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


def build_helper(out_dir):
    base = open(BASE_HELPER).read()
    if sha256(BASE_HELPER) != BASE_HELPER_SHA:
        sys.exit(f"base helper sha mismatch: {BASE_HELPER}")
    if base.count(ANCHOR) != 1:
        sys.exit("anchor not found exactly once in the base helper")
    block = open(BLOCK).read()
    doc_anchor = "#   ORCH_SUBMIT_DRY_RUN=1  print the sbatch command and exit (never submits)\n"
    doc = ("#   B1P_EXPORT_URI      (B1' eval variant) gs://.../b1prime_hf.tar; the job copies it and its .sha256 to\n"
           "#                       B1P_STAGE_DIR, checks tar == sidecar == B1P_EXPORT_SHA256 and the code tar against\n"
           "#                       B1P_EXPECT_CODE_SHA256, then the unchanged launcher extracts HF_BASELINE_TAR.\n"
           "#                       Unset: identical behaviour to orchard_submit_gcs.sh.\n")
    if base.count(doc_anchor) != 1:
        sys.exit("doc anchor not found exactly once in the base helper")
    new = base.replace(doc_anchor, doc_anchor + doc).replace(
        ANCHOR, ANCHOR.replace("trap - EXIT\n", "") + block + "b1p_stage_from_gcs\ntrap - EXIT\n")
    p = os.path.join(out_dir, "helper_b1p_eval.sh")
    open(p, "w").write(new)
    diff = "".join(difflib.unified_diff(base.splitlines(True), new.splitlines(True),
                                        "helper_fd431f55.sh (orchard_submit_gcs.sh)", "helper_b1p_eval.sh"))
    open(os.path.join(out_dir, "helper_b1p_eval.diff"), "w").write(diff)
    return new, sha256(p)


def eval_env(set_name, arm, proto, pins):
    bench, tlim, tag = SETS[set_name]
    code_uri, code_sha = CODE[set_name]
    name = f"{set_name}_{arm}_{proto}"
    jname = f"a15_b1pe_{tag}{'2' if arm == 'lr2e-6' else 'h'}{proto[0]}"
    env = {
        "RUN_ID": f"b1prime_v1_eval_{name}",
        "B1P_EXPORT_URI": ARMS[arm],
        "B1P_EXPORT_SHA256": pins["export"].get(arm) or f"__UNFILLED_EXPORT_SHA256_{arm}__",
        "B1P_EXPECT_CODE_SHA256": code_sha,
        "B1P_STAGE_DIR": STAGE_DIR,
        "HF_BASELINE_TAR": f"{STAGE_DIR}/b1prime_hf.tar",
        "HF_BASELINE_TAR_SUBDIR": "export",
        "HF_BASELINE_CONFIG_DIR": SNAP,
        "HF_MODEL_ID": f"B1prime/b1prime_v1_{arm}",
        "EXPECTED_HF_BASELINE_ID": pins["identity"] or "__UNFILLED_HF_IDENTITY__",
        **PROTOCOLS[proto],
        "HF_PROCESSOR": "image_only",
        "HF_IMAGE_SIZE": "320",
        "NUM_SHARDS": "1",
        "BENCHMARKS": bench,
        "GCS_CODE_TAR": code_uri,
        "GCS_EXTRA_CODE_TAR": "",
        "GCS_OUT_URI": f"{BUCKET}/spatial_v2/b1prime_v1/eval/{name}",
        "GCS_LIVE_LOG_URI": f"{BUCKET}/spatial_v2/b1prime_v1/eval/live_logs/{name}",
        "SBATCH_EXTRA": f"-J {jname} -A mt01 -p general -q general_qos --gpus-per-node=1 -c 16 --mem=128G --time={tlim} --no-requeue",
    }
    return name, jname, tlim, env


def write_eval_scripts(out_dir, helper, pins):
    names = []
    for set_name in SETS:
        for arm in ARMS:
            for proto in PROTOCOLS:
                name, jname, tlim, env = eval_env(set_name, arm, proto, pins)
                exp = "export " + " \\\n  ".join(f'{k}="{v}"' for k, v in env.items())
                unf = ('UNF=$(env | grep -o "__UNFILLED_[A-Za-z0-9_.-]*__" | sort -u | tr "\\n" " ")')
                dry = f"""# DRY RUN for B1' eval {name} (self-checking). Run: timeout 120 ssh orchard 'bash -s' < {name}_dry.sh
BEFORE=$(squeue -u jjyeung -h -o "%i" | sort)
{CLEAR}
{exp}
{ENVLIST}
{unf}
OUT=$(ORCH_SUBMIT_DRY_RUN=1 bash -s eval_qa 2>&1 <<'HELPER_EOF'
{helper}HELPER_EOF
)
echo "== dry (first 3 lines)"; printf '%s\\n' "$OUT" | head -3
FIRST=$(printf '%s\\n' "$OUT" | grep -v -E '^(WARNING|$)' | head -1)
CALL=$(printf '%s\\n' "$OUT" | grep -c -x 'b1p_stage_from_gcs')
echo "== payload: staging call lines=$CALL; unfilled pins: [${{UNF:-none}}] (submit refuses while any remain)"
echo "== test-only"; sbatch --test-only -A mt01 -p general -q general_qos --nodes=1 --ntasks=1 --gpus-per-node=1 -c 16 --mem=128G --time={tlim} --no-requeue --wrap true 2>&1
sleep 3; AFTER=$(squeue -u jjyeung -h -o "%i" | sort); NEW=$(comm -13 <(echo "$BEFORE") <(echo "$AFTER") | tr '\\n' ' ')
if [ "$FIRST" = "DRY RUN (not submitted):" ] && [ -z "${{NEW// /}}" ] && [ "$CALL" = "1" ]; then echo "DRYRUN_CHECK PASS {name}"; else echo "DRYRUN_CHECK FAIL {name} first=[$FIRST] new_jobs=[$NEW] call=[$CALL]"; fi
"""
                sub = f"""# SUBMIT B1' eval {name}. Run: timeout 120 ssh orchard 'bash -s' < {name}_submit.sh
{CLEAR}
{exp}
{ENVLIST}
{unf}
if [ -n "${{UNF// /}}" ]; then echo "FATAL: unfilled pin(s): $UNF; regenerate with gen_b1p_eval.py --export-sha/--hf-identity" >&2; exit 2; fi
echo "== submit"; bash -s eval_qa <<'HELPER_EOF'
{helper}HELPER_EOF
echo "== squeue"; squeue -u jjyeung -h -o "%i %j %P %q %T %l %b %R" | grep {jname} || true
"""
                open(os.path.join(out_dir, f"{name}_dry.sh"), "w").write(dry)
                open(os.path.join(out_dir, f"{name}_submit.sh"), "w").write(sub)
                names.append((name, jname, env))
    return names


LOADTEST_PY = r'''
import json, sys, time
from spatial_v2 import eval_7bench_qa as E

hf_dir, media_root, rows_path, argf_primary, argf_secondary, n_secondary = sys.argv[1:7]
rows = [json.loads(l) for l in open(rows_path) if l.strip()]
_orig = E.load_hf_baseline
_cache = {}


def _cached(d, dtype, device, impl="auto"):
    # The second protocol reuses the weights already loaded by the evaluator's own loader; adapter construction is
    # the evaluator's `load_hf_baseline_adapter`, unchanged.
    k = (str(d), str(dtype), str(device), impl)
    if k not in _cache:
        t = time.time()
        _cache[k] = _orig(d, dtype, device, impl)
        print(f"LOADTEST_MODEL_LOADED s={time.time() - t:.1f} class={type(_cache[k][0]).__name__} "
              f"processor={E.processor_impl_name(_cache[k][1])}", flush=True)
    return _cache[k]


E.load_hf_baseline = _cached
ok = True
for proto, argf, n in (("primary", argf_primary, len(rows)), ("secondary", argf_secondary, int(n_secondary))):
    margs = [l.rstrip("\n") for l in open(argf) if l.strip()]
    print(f"LOADTEST_MODEL_ARGS protocol={proto} {margs}", flush=True)
    a = E.build_parser().parse_args(["run", *margs, "--benchmarks", "r0_dev", "--data-root", "/nonexistent_not_read",
                                     "--out-dir", "/nonexistent_not_written", "--media-root", media_root,
                                     "--num-views", "16", "--device", "cpu", "--dtype", "fp32", "--max-new-tokens", "32"])
    assert E._validate_model_args(a)
    info = E.describe_hf_baseline(a.hf_baseline_dir, getattr(a, "hf_model_id", None))
    E._check_expected_hf_id(info, getattr(a, "expected_hf_baseline_id", None))
    print(f"LOADTEST_IDENTITY protocol={proto} id={info['hf_baseline_identity_sha256']} "
          f"expected={a.expected_hf_baseline_id} model_id={info['hf_model_id']} shards={len(info['weight_shards'])} "
          f"weights_bytes={info['weights_bytes']}", flush=True)
    ad = E.load_hf_baseline_adapter(a, info)
    print(f"LOADTEST_GEN_SETTINGS protocol={proto} {json.dumps(ad.generation_settings(), default=str, sort_keys=True)}", flush=True)
    for r in rows[:n]:
        mi = {"qid": f"b1prime_train:{r['row_id']}", "benchmark": "b1prime_train", "question": r["raw_prompt"],
              "scene_id": r["canonical"], "media": {"canonical_scene": r["canonical"],
                                                    "contact_frames_0idx": list(r["contact_frames_0idx"])}}
        t = time.time()
        res = ad.generate(mi)
        seg = E._answer_segment(res.text).strip()
        ok = ok and int(res.n_new_tokens) > 0
        print(f"LOADTEST_ANSWER protocol={proto} row={r['row_id']} family={r['family']} gold={r['answer']!r} "
              f"pred={res.text!r} segment={seg!r} exact={seg == str(r['answer']).strip()} "
              f"n_new_tokens={res.n_new_tokens} s={time.time() - t:.1f}", flush=True)
        print(f"LOADTEST_RENDERED_TAIL protocol={proto} {(ad.last_rendered_text or '')[-220:]!r}", flush=True)
print(f"LOADTEST_DONE ok={ok} (answers are not a pass criterion; load, identity and non-empty generation are)", flush=True)
sys.exit(0 if ok else 4)
'''


def write_loadtest(out_dir, block, pins, n_rows=3, n_secondary=2):
    ents, fams = [], set()
    with open(SCHEDULE_P2) as f:
        for ln in f:
            e = json.loads(ln)
            if e["family"] in fams:
                continue
            fams.add(e["family"])
            ents.append({k: e[k] for k in ("row_id", "canonical", "family", "raw_prompt", "contact_frames_0idx", "answer")})
            if len(ents) >= n_rows:
                break
    rows_b64 = base64.b64encode("".join(json.dumps(e) + "\n" for e in ents).encode()).decode()
    py_b64 = base64.b64encode(LOADTEST_PY.encode()).decode()
    code_uri, code_sha = CODE["r0dev"]
    h0, h1 = LAUNCHER_HFTAR_LINES
    m0, m1 = LAUNCHER_MODELARGS_LINES
    payload = f"""set -uo pipefail
W="/tmp/b1plt_${{SLURM_JOB_ID}}"
mkdir -p "${{W}}/stage" "${{W}}/code" "${{W}}/media/k1_tree" "${{W}}/home" "${{W}}/cache/tmp" "${{W}}/xdgc" "${{W}}/mpl"
export HOME="${{W}}/home" TMPDIR="${{W}}/cache/tmp" XDG_CACHE_HOME="${{W}}/cache" XDG_CONFIG_HOME="${{W}}/xdgc" MPLCONFIGDIR="${{W}}/mpl"
export HF_HOME="${{W}}/cache/hf" HUGGINGFACE_HUB_CACHE="${{W}}/cache/hf/hub" TORCH_HOME="${{W}}/cache/torch" TRITON_CACHE_DIR="${{W}}/cache/triton"
export PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false MALLOC_ARENA_MAX=2
export OMP_NUM_THREADS="${{SLURM_CPUS_PER_TASK:-16}}" CUDA_VISIBLE_DEVICES=""
export CLOUDSDK_CONFIG="${{W}}/gcloud_cfg"; mkdir -p "${{CLOUDSDK_CONFIG}}"; cp -r /project/community/jjyeung/gcloud/. "${{CLOUDSDK_CONFIG}}/"
LOG="${{W}}/job.log"; LIVE="${{B1P_LT_LIVE_URI%/}}/job_${{SLURM_JOB_ID}}.log"
exec > >(tee -a "${{LOG}}") 2>&1
( while true; do sleep 60; gcloud storage cp "${{LOG}}" "${{LIVE}}" >/dev/null 2>&1; done ) &
MIRROR=$!
trap 'kill ${{MIRROR}} 2>/dev/null; sleep 1; gcloud storage cp "${{LOG}}" "${{LIVE}}" >/dev/null 2>&1' EXIT
ts() {{ date -u +%FT%TZ; }}
fail() {{ echo "[$(ts)] LOADTEST_FAIL stage=$1"; exit 1; }}
PY="/project/community/jjyeung/45e92888780e/envs/e_sv/bin/python"
echo "[$(ts)] LOADTEST_START slurm=${{SLURM_JOB_ID}} host=$(hostname -s) cpus=${{SLURM_CPUS_PER_TASK:-?}} export=${{B1P_EXPORT_URI}}"
df -h /tmp | tail -1
# 1. Code tar exactly as the submit helper's fetch_extract (sidecar check), extracted to ${{W}}/code.
base="$(basename "${{GCS_CODE_TAR}}")"
gcloud storage cp "${{GCS_CODE_TAR}}" "${{W}}/stage/${{base}}" || fail code_cp
gcloud storage cp "${{GCS_CODE_TAR}}.sha256" "${{W}}/stage/${{base}}.sha256" || fail code_sidecar_cp
[ "$(awk '{{print $1}}' "${{W}}/stage/${{base}}.sha256")" = "$(sha256sum "${{W}}/stage/${{base}}" | awk '{{print $1}}')" ] || fail code_sidecar
zstd -dc "${{W}}/stage/${{base}}" | tar -x -C "${{W}}/code" || fail code_extract
# 2. The helper's B1' staging function, byte-identical to helper_b1p_eval.sh (b1p_stage_block.sh).
{block}set -e
b1p_stage_from_gcs
set +e
# 3. The launcher's own HF-tar staging and MODEL_ARGS lines, cut by line number from the fetched launcher (sha pinned).
L="${{W}}/code/spatial_v2/orchard_eval_qa_launch.sh"
LSHA=$(sha256sum "${{L}}" | awk '{{print $1}}'); echo "[$(ts)] launcher sha256=${{LSHA}} pinned={LAUNCHER_SHA_R0DEV}"
[ "${{LSHA}}" = "{LAUNCHER_SHA_R0DEV}" ] || fail launcher_sha
sed -n '{h0},{h1}p' "${{L}}" > "${{W}}/launcher_hftar_block.sh"; sed -n '{m0},{m1}p' "${{L}}" > "${{W}}/launcher_modelargs_block.sh"
echo "--- launcher lines {h0}-{h1} ---"; cat "${{W}}/launcher_hftar_block.sh"; echo "--- launcher lines {m0}-{m1} ---"; cat "${{W}}/launcher_modelargs_block.sh"; echo "---"
fatal() {{ echo "FATAL: $*" >&2; exit 1; }}
log() {{ echo "[$(date -u +%FT%TZ)] $*"; }}
STAGE_ROOT="${{W}}/evalstage"; mkdir -p "${{STAGE_ROOT}}"
set -e
source "${{W}}/launcher_hftar_block.sh"
for P in primary secondary; do
  if [ "${{P}}" = primary ]; then HF_THINK_MODE=strip; HF_FORMAT_INSTRUCTION=0; HF_PREFILL_ANSWER=0; else HF_THINK_MODE=nothink; HF_FORMAT_INSTRUCTION=1; HF_PREFILL_ANSWER=1; fi
  MAX_NEW_TOKENS=32
  source "${{W}}/launcher_modelargs_block.sh"
  printf '%s\\n' "${{MODEL_ARGS[@]}}" > "${{W}}/model_args_${{P}}.txt"
done
set +e
ls -la "${{HF_DIR}}"
# 4. K1 training media, as the launcher stages it for dev_twins (gold-free manifest + frames only).
gcloud storage cp "{K1_URI}" "${{W}}/stage/k1_stage2_bundle.tar" || fail k1_cp
KG=$(sha256sum "${{W}}/stage/k1_stage2_bundle.tar" | awk '{{print $1}}'); echo "[$(ts)] K1 sha256=${{KG}} pinned={K1_SHA}"
[ "${{KG}}" = "{K1_SHA}" ] || fail k1_hash
tar -xf "${{W}}/stage/k1_stage2_bundle.tar" -C "${{W}}/media/k1_tree" manifest_train_clean.json frames || fail k1_extract
# 5. Load through the evaluator and answer TRAINING rows (phase-2 schedule entries of the B1' replay).
echo "{rows_b64}" | base64 -d > "${{W}}/train_rows.jsonl"
echo "{py_b64}" | base64 -d > "${{W}}/loadtest.py"
cd "${{W}}/code"
PYTHONPATH="${{W}}/code" "${{PY}}" -B "${{W}}/loadtest.py" "${{HF_DIR}}" "${{W}}/media" "${{W}}/train_rows.jsonl" \\
  "${{W}}/model_args_primary.txt" "${{W}}/model_args_secondary.txt" {n_secondary}
RC=$?
echo "[$(ts)] LOADTEST_END rc=${{RC}}"
grep -E 'VmHWM' /proc/self/status || true
exit ${{RC}}
"""
    env = {
        "GCS_CODE_TAR": code_uri, "B1P_EXPECT_CODE_SHA256": code_sha,
        "B1P_EXPORT_URI": SMOKE_EXPORT,
        "B1P_EXPORT_SHA256": pins["smoke_export"] or "__UNFILLED_SMOKE_EXPORT_SHA256__",
        "B1P_STAGE_DIR": STAGE_DIR, "HF_BASELINE_TAR": f"{STAGE_DIR}/b1prime_hf.tar", "HF_BASELINE_TAR_SUBDIR": "export",
        "HF_BASELINE_CONFIG_DIR": SNAP, "HF_MODEL_ID": "B1prime/b1prime_v1_smoke",
        "EXPECTED_HF_BASELINE_ID": pins["identity"] or "__UNFILLED_HF_IDENTITY__",
        "HF_PROCESSOR": "image_only", "HF_IMAGE_SIZE": "320", "HF_BASELINE_COPY": "1",
        "B1P_LT_LIVE_URI": f"{BUCKET}/orchard_live_logs/b1prime_v1/eval_loadtest",
    }
    exp = "export " + " \\\n  ".join(f'{k}="{v}"' for k, v in env.items())
    pb64 = base64.b64encode(payload.encode()).decode()
    script = f"""# B1' evaluation-path load test on the SMOKE export (CPU only, preempt, 30 min). Writes nothing on Orchard /project or /home.
#   dry   : timeout 120 ssh orchard 'MODE=dry bash -s'    < loadtest_submit.sh   (never submits; self-checks)
#   submit: timeout 120 ssh orchard 'MODE=submit bash -s' < loadtest_submit.sh   (ONE job)
set -uo pipefail
MODE="${{MODE:-dry}}"
{CLEAR}
{exp}
{ENVLIST}
UNF=$(env | grep -o "__UNFILLED_[A-Za-z0-9_.-]*__" | sort -u | tr "\\n" " ")
WRAP="echo {pb64} | base64 -d > /tmp/b1plt_boot_\\${{SLURM_JOB_ID}}.sh; exec bash /tmp/b1plt_boot_\\${{SLURM_JOB_ID}}.sh"
CMD=(sbatch --parsable --job-name=a15_b1p_evlt --partition=preempt --qos=preempt_qos --account=mt01 --nodes=1 --ntasks=1
     --cpus-per-task=16 --mem=128G --time=00:30:00 --no-requeue --output=/tmp/a15_b1p_evlt_%j.out --error=/tmp/a15_b1p_evlt_%j.err --export=ALL)
case "${{MODE}}" in
  dry)
    BEFORE=$(squeue -u jjyeung -h -o "%i" | sort)
    OUT=$(printf 'DRY RUN (not submitted):\\n'; printf '  %q' "${{CMD[@]}}"; printf ' --wrap <%d-byte wrap>\\n' "${{#WRAP}}")
    printf '%s\\n' "$OUT"
    echo "  unfilled pins: [${{UNF:-none}}] (submit refuses while any remain)"
    {{ "${{CMD[@]}}" --test-only --wrap "${{WRAP}}" 2>&1 || true; }} | tail -2 | sed 's/^/  test-only: /'
    sleep 3; AFTER=$(squeue -u jjyeung -h -o "%i" | sort); NEW=$(comm -13 <(echo "$BEFORE") <(echo "$AFTER") | tr '\\n' ' ')
    FIRST=$(printf '%s\\n' "$OUT" | grep -v -E '^(WARNING|$)' | head -1)
    if [ "$FIRST" = "DRY RUN (not submitted):" ] && [ -z "${{NEW// /}}" ]; then echo "DRYRUN_CHECK PASS loadtest"; else echo "DRYRUN_CHECK FAIL loadtest first=[$FIRST] new_jobs=[$NEW]"; fi
    ;;
  submit)
    if [ -n "${{UNF// /}}" ]; then echo "FATAL: unfilled pin(s): $UNF" >&2; exit 2; fi
    JID=$("${{CMD[@]}}" --wrap "${{WRAP}}")
    echo "SUBMITTED ${{JID}} loadtest export=${{B1P_EXPORT_URI}} live=${{B1P_LT_LIVE_URI}}/job_${{JID}}.log at $(date -u +%FT%TZ)"
    squeue -j "${{JID}}" -h -o '%i %P %j %T %M %R' || true
    ;;
  *) echo "FATAL: MODE must be dry or submit" >&2; exit 2;;
esac
"""
    open(os.path.join(out_dir, "loadtest_submit.sh"), "w").write(script)
    open(os.path.join(out_dir, "loadtest_payload.sh"), "w").write(payload)
    open(os.path.join(out_dir, "loadtest_rows.jsonl"), "w").write("".join(json.dumps(e) + "\n" for e in ents))
    return [e["row_id"] for e in ents]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--export-sha", action="append", default=[], help="ARM=SHA256 of that arm's b1prime_hf.tar")
    ap.add_argument("--hf-identity", default="", help="hf_baseline_identity_sha256 of the B1' export layout")
    ap.add_argument("--smoke-export-sha", default="", help="sha256 of the smoke's b1prime_hf.tar (load test)")
    a = ap.parse_args()
    pins = {"export": {}, "identity": a.hf_identity.strip(), "smoke_export": a.smoke_export_sha.strip()}
    for kv in a.export_sha:
        k, v = kv.split("=", 1)
        if k not in ARMS:
            sys.exit(f"unknown arm {k}")
        pins["export"][k] = v.strip()
    for v in [pins["identity"], pins["smoke_export"], *pins["export"].values()]:
        if v and not (len(v) == 64 and all(c in "0123456789abcdef" for c in v)):
            sys.exit(f"not a 64-hex sha256: {v}")
    os.makedirs(a.out_dir, exist_ok=True)
    helper, helper_sha = build_helper(a.out_dir)
    names = write_eval_scripts(a.out_dir, helper, pins)
    rows = write_loadtest(a.out_dir, open(BLOCK).read(), pins)
    man = {"helper_b1p_eval_sha256": helper_sha, "base_helper": BASE_HELPER, "base_helper_sha256": BASE_HELPER_SHA,
           "block_sha256": sha256(BLOCK), "pins": pins, "scripts": [n for n, _, _ in names],
           "job_names": {n: j for n, j, _ in names}, "loadtest_train_rows": rows}
    open(os.path.join(a.out_dir, "MANIFEST.json"), "w").write(json.dumps(man, indent=2) + "\n")
    print(json.dumps(man, indent=2))


if __name__ == "__main__":
    main()
