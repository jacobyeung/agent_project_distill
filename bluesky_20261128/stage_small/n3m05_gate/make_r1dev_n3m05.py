"""Derive n3m05's (n3m05_native, merged checkpoint) R1-dev reading scripts, in two forms, from the primary's ruled ones, exactly as
stage/n3_gate/make_r1dev_n3.py did for N3 (lane spatial_v2_v11/n3m05_gate_prep).

usage: python3 -B make_r1dev_n3m05.py  -> stage/n3m05_gate/r1dev/r1dev_n3m05_native_3c1d7039_{adv4,gen1}_{dry,submit}.sh and diffs

Sources (pinned): stage/v12b_native/r1dev/r1dev_v12b_native_c0cb4050_{dry,submit}.sh (the R1-dev switch build 5333ddb6 pinned
inside the job with its log line and the overlay refusal, the three switches, 32 tokens, --no-requeue, --hold). Changed only:
the bundle URI and its sha256 (n3m05, 3c1d7039), RUN_ID, the result and live-log prefixes (the proposed
eval_r1dev_20261202/{,live_logs/}n3m05_native_3c1d7039, the same for both forms: only one form is ever submitted), the job
name, the header comment, the DRYRUN_CHECK label, and per form:
  adv4: NUM_SHARDS 4; -p advanced -q adv_4gpu_qos --gpus-per-node=4 -c 32 --mem=512G --time=02:00:00 (the launcher's designed
        layout: one shard per GPU, 15 s stagger; the helper's own default memory for 4 GPUs); HELD;
  gen1: NUM_SHARDS 1; -p general -q general_qos --gpus-per-node=1 -c 16 --mem=256G --time=04:30:00; HELD; no --nice.
The dry script's sbatch --test-only line carries the same resources as the submit line.
"""
import difflib
import hashlib
from pathlib import Path

WS = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128")
SRC, OUT = WS / "stage/v12b_native/r1dev", WS / "stage/n3m05_gate/r1dev"
PINS = {"dry": "b0eab81c6cef635c32c0105b4ad66758ece2db55016218ddea029465395f9fd9",
        "submit": "3a464e993d77a88cbdf9908879bb9e1bceeaf3b3c9e67af4d9808829443960ea"}
B = "gs://cmu-gpucloud-jjyeung/spatial_v2"
V12B = "c0cb4050368be98e8660fe850b6b7899e53c8f683245c8dd25ddee03ebb2970e"
S = "3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129"
OLD, NEW = "v12b_native_c0cb4050", "n3m05_native_3c1d7039"
OLD_RES = "-A mt01 -p advanced -q adv_4gpu_qos --gpus-per-node=1 -c 16 --mem=256G --time=04:30:00 --no-requeue --hold"
FORMS = {
    "adv4": ("4", "a15_r1_n3m05_adv4", "-A mt01 -p advanced -q adv_4gpu_qos --gpus-per-node=4 -c 32 --mem=512G --time=02:00:00 --no-requeue --hold"),
    "gen1": ("1", "a15_r1_n3m05_gen1", "-A mt01 -p general -q general_qos --gpus-per-node=1 -c 16 --mem=256G --time=04:30:00 --no-requeue --hold"),
}
OUT.mkdir(parents=True, exist_ok=True)
for form, (nsh, jname, res) in FORMS.items():
    for kind in ("dry", "submit"):
        src = SRC / f"r1dev_{OLD}_{kind}.sh"
        raw = src.read_bytes()
        if hashlib.sha256(raw).hexdigest() != PINS[kind]:
            raise SystemExit(f"{src} is not the ruled script {PINS[kind][:16]}")
        old = raw.decode()
        t = old
        subs = [
            (f'GCS_BUNDLE_URI="{B}/s3_v12b_cov/consolidated_bundle"', f'GCS_BUNDLE_URI="{B}/diag_dir_medium_20261203/merge_n3/n3m05/consolidated_bundle"', 1),
            (f'EXPECTED_BUNDLE_SHA256="{V12B}"', f'EXPECTED_BUNDLE_SHA256="{S}"', 1),
            (f'RUN_ID="r1dev_{OLD}_20261202"', f'RUN_ID="r1dev_{NEW}_20261204"', 1),
            ('  NUM_SHARDS="1" \\\n', f'  NUM_SHARDS="{nsh}" \\\n', 1),
            (f'GCS_OUT_URI="{B}/eval_r1dev_20261202/{OLD}"', f'GCS_OUT_URI="{B}/eval_r1dev_20261202/{NEW}"', 1),
            (f'GCS_LIVE_LOG_URI="{B}/eval_r1dev_20261202/live_logs/{OLD}"', f'GCS_LIVE_LOG_URI="{B}/eval_r1dev_20261202/live_logs/{NEW}"', 1),
            (f'SBATCH_EXTRA="-J a15_r1_v12bn_adv {OLD_RES}"', f'SBATCH_EXTRA="-J {jname} {res}"', 1),
        ]
        if kind == "dry":
            tres = lambda r: r.replace("-A mt01 -p advanced -q adv_4gpu_qos ", "-A mt01 -p advanced -q adv_4gpu_qos --nodes=1 --ntasks=1 ").replace("-A mt01 -p general -q general_qos ", "-A mt01 -p general -q general_qos --nodes=1 --ntasks=1 ")
            subs.append((f"sbatch --test-only {tres(OLD_RES)} --wrap true", f"sbatch --test-only {tres(res)} --wrap true", 1))
        for a, b, n in subs:
            c = t.count(a)
            if c != n:
                raise SystemExit(f"{form}/{kind}: anchor found {c} times (need {n}): {a[:90]!r}")
            t = t.replace(a, b)
        first, rest = t.split("\n", 1)
        first = (f"# {'DRY RUN' if kind == 'dry' else 'SUBMIT'} R1-dev candidate {NEW}, form {form} (n3m05_native: merged weights 3c1d7039, "
                 f"LM 0.5 x N3 + 0.5 x the matched control, read on N3's native input layout; R1-dev layout-switch build 5333ddb6 + the three native-layout "
                 f"switches; {nsh} shard(s); copy of the primary's ruled script stage/v12b_native/r1dev/r1dev_{OLD}_{kind}.sh by lane "
                 f"n3m05_gate_prep; HELD; the orchestrator releases). "
                 + ("DO NOT RUN DIRECTLY: only stage/n3m05_gate/r1dev/submit_candidate_held_n3m05.sh runs it, after the "
                    "USER_THIRD_LOOK_RULING and N3M05_NATIVE_BINDING_RULING lines, CANDIDATE_CONFIRMED n3m05_native and the ledger registration."
                    if kind == "submit" else f"Run: timeout 150 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < r1dev_{NEW}_{form}_{kind}.sh"))
        t = first + "\n" + rest
        t = t.replace("grep a15_r1_v12bn_adv || true", f"grep {jname} || true")
        t = t.replace(f"DRYRUN_CHECK PASS {OLD}", f"DRYRUN_CHECK PASS {NEW}_{form}").replace(f"DRYRUN_CHECK FAIL {OLD}", f"DRYRUN_CHECK FAIL {NEW}_{form}")
        body = t.split("\n", 1)[1]
        for bad in (OLD, V12B, "s3_v12b_cov", "v12bn"):
            if bad in body:
                raise SystemExit(f"{form}/{kind}: {bad} still present near {body[max(0, body.index(bad) - 100):body.index(bad) + 40]!r}")
        dst = OUT / f"r1dev_{NEW}_{form}_{kind}.sh"
        dst.write_text(t)
        (OUT / f"r1dev_{NEW}_{form}_{kind}.vs_v12b_native.diff").write_text("".join(difflib.unified_diff(
            old.splitlines(True), t.splitlines(True), str(src.relative_to(WS)), str(dst.relative_to(WS)))))
        print(f"{dst.relative_to(WS)} sha256 {hashlib.sha256(t.encode()).hexdigest()}")
