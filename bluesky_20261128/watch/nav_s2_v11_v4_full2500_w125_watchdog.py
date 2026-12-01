#!/usr/bin/env python3
"""Detached read-only watchdog for Orchard job 178327 (replaces held 178322; WARMUP_STEPS=125) (Spatial-V2 v1.1 -> R2R-CE nav, NAV_RECIPE=v4, 2500 steps).

Adapted from nav_n0_v4_full2500_watchdog.py. One status line every 5 min while held/pending; once RUNNING, one line a
minute until step 30 (and around the step-250 validation + snapshot sync), then every 5 min. Each poll: one short
`ssh orchard` (job state + reason, sacct, MaxRSS, /project sentinels) + a GCS read of the live log.
One-time lines:
  LOADED_CKPT  proof chain that the run loaded the sealed checkpoint (the launcher prints no input-weights hash; the
               loader `cold_load_spatial_v2_model(verify_sha256=True)` raises unless the downloaded weights equal the
               bundle's own dtype_manifest.json `weights_sha256`, so train_start + unchanged GCS generations + that
               manifest value == sealed hash proves the loaded weights).
  CHECK30      effective recipe values + field-by-field comparison with N0_v4 (job 177944).
  CHECK250     first train_cal_dev validation + immutable GCS snapshot.
Ends with `WATCH_EXIT <reason> | sacct=<state|exit|elapsed>`. Never cancels, releases, resubmits or deletes anything.
"""
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone, timedelta

JOB = os.environ.get("WATCH_JOB", "178327")
RUN_ID = "nav_s2_v11_v4_10pct_s17_k2500"
STEPS_TOTAL = 2500
VAL_EVERY = 250
POLL_S = int(os.environ.get("WATCH_POLL_S", "300"))
DENSE_POLL_S = 60
STALL_S = 20 * 60          # no new step for 20 min outside validation
VAL_STALL_S = 60 * 60      # allowance while a validation pass / best export runs
END_STALL_S = 90 * 60      # allowance after the last step (final export + GCS upload)
START_STALL_S = 60 * 60    # RUNNING but no step 1 yet (43 GB bundle download + sha256 + load)
RSS_REPORT_GIB = 250.0     # brief target, reported in CHECK30
RSS_EXIT_GIB = 400.0       # cgroup MaxRSS counts file cache (S2 smoke batch MaxRSS 206 GiB); job has 512G
VRAM_REPORT_GIB = 50.0
VRAM_EXIT_GIB = 75.0       # H100 80 GB; S2 smoke peaked at 45.5 GiB
MAX_LIFETIME_S = 60 * 3600  # held behind N0_v4 and N1_v4 (several hours each), then ~5 h training + upload
SEALED_SHA = "9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad"
BUNDLE = "gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_final/consolidated_bundle"
GENS_AT_SUBMIT = {
    "model_consolidated.safetensors": "1796104728800355",
    "dtype_manifest.json": "1796104693535644",
    "manifest.json": "1796104693511648",
    "model_config.json": "1796104693480838",
    "model_consolidated.safetensors.sha256": "1796104693504003",
}
G = "/scratch/jjyeung/gcloud_local/gcloud_orchard.sh"
DST = "gs://cmu-gpucloud-jjyeung/nav_e2e_vla/" + RUN_ID
LIVE = "gs://cmu-gpucloud-jjyeung/orchard_live_logs/" + RUN_ID
BASE = "/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs"
STATUS = os.path.join(BASE, "nav_s2_v11_v4_full2500_w125_watch_status.txt")
LOCAL = os.path.join(BASE, "nav_s2_v11_v4_full2500_live")
N0_LOG = os.path.join(BASE, "nav_n0_v4_full2500_live", "job_177944.out")
N0_WARMUP, S2_WARMUP, HEAD_LR = 125, 125, 2e-4
TOP_MIN = 4  # /project/community/jjyeung had 4 top-level entries at submit
SENTINELS = [
    "/project/community/jjyeung/gcloud",
    "/project/community/jjyeung/45e92888780e/py/cpython-3.10.22-linux-x86_64-gnu/bin/python3.10",
    "/project/community/jjyeung/45e92888780e/envs/e_sv/lib/python3.10/site-packages/torch/__init__.py",
    "/project/community/jjyeung/45e92888780e/envs/e_sv/lib/python3.10/site-packages/transformers/__init__.py",
    "/project/community/jjyeung/45e92888780e/envs/e_sv/bin/torchrun",
]
END_STATES = ("COMPLETED", "FAILED", "CANCELLED", "TIMEOUT", "OUT_OF_MEMORY", "NODE_FAIL", "PREEMPTED", "BOOT_FAIL",
              "DEADLINE")
# train_start fields that differ by design between N0_v4 (base Qwen3.5) and this run (sealed Spatial-V2 bundle).
INTENDED = {
    "arm": "N0 vs V2 (backbone arm)",
    "backbone_type": "qwen35 vs spatial_v2",
    "spatial_v2_bundle": "local bundle path",
    "init_ckpt": "local backbone path",
    "freeze_qwen_vision": "S2 keeps Stage-3 frozen base ViT (FREEZE_QWEN_VISION=1)",
    "action_exit_layer": "S2-only architecture field",
    "fast_deltanet_backend": "S2-only architecture field",
    "total_params": "model size",
    "trainable_params": "model size",
    "weights_vram_gib": "model size",
    "disk_free_gib": "node state",
    "gcs_best_dst": "run prefix",
}
ET = timezone(timedelta(hours=-5))


def now_et():
    return datetime.now(timezone.utc).astimezone(ET).strftime("%Y-%m-%d %H:%M:%S ET")


def emit(line):
    with open(STATUS, "a") as f:
        f.write(line.rstrip("\n") + "\n")


def run(cmd, timeout):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                           timeout=timeout)
        return p.returncode, p.stdout
    except Exception as e:  # timeout or spawn failure
        return 999, "ERR %r" % (e,)


def ssh_probe():
    remote = (
        "echo SQ=$(squeue -h -j {j} -o '%T|%N|%r' 2>/dev/null); "
        "echo SA=$(sacct -n -X -j {j} -o State,ExitCode,Elapsed -P 2>/dev/null | head -1); "
        "echo SS=$(sstat -n -P -j {j}.batch -o MaxRSS 2>/dev/null | head -1); "
        "echo TOP=$(ls -A /project/community/jjyeung 2>/dev/null | wc -l); "
        "m=0; for p in {s}; do [ -e \"$p\" ] || m=$((m+1)); done; echo MISS=$m"
    ).format(j=JOB, s=" ".join(SENTINELS))
    rc, out = run(["timeout", "50", "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "orchard", remote], 60)
    d = {}
    for ln in out.splitlines():
        m = re.match(r"^(SQ|SA|SS|TOP|MISS)=(.*)$", ln.strip())
        if m:
            d[m.group(1)] = m.group(2).strip()
    ok = "SA" in d and "MISS" in d
    return ok, d


def rss_gib(s):
    m = re.match(r"^([\d.]+)([KMGT]?)", s or "")
    if not m:
        return None
    v = float(m.group(1))
    return v * {"": 1.0 / 2 ** 30, "K": 1.0 / 2 ** 20, "M": 1.0 / 2 ** 10, "G": 1.0, "T": 1024.0}[m.group(2)]


def read_lines(path):
    try:
        with open(path, errors="replace") as f:
            return f.read().splitlines()
    except OSError:
        return []


def read_log():
    os.makedirs(LOCAL, exist_ok=True)
    out = os.path.join(LOCAL, "job_%s.out" % JOB)
    err = os.path.join(LOCAL, "job_%s.err" % JOB)
    run([G, "storage", "cp", "%s/job_%s.out" % (LIVE, JOB), out], 90)
    run([G, "storage", "cp", "%s/job_%s.err" % (LIVE, JOB), err], 90)
    return read_lines(out), read_lines(err)


def parse(lines):
    last_step, vram, val, nonfinite = None, None, None, False
    info = {"train_start": None, "recipe_line": None, "start_line": None, "staging_line": None,
            "syncs": [], "vals": [], "steps": {}}
    for ln in lines:
        if ln.startswith('{"event": "train_start"'):
            try:
                info["train_start"] = json.loads(ln)
            except Exception:
                pass
        elif "NAV_RECIPE=" in ln and info["recipe_line"] is None:
            info["recipe_line"] = ln.strip()
        elif "] Starting " in ln and info["start_line"] is None:
            info["start_line"] = ln.strip()
        elif "Staging sealed Spatial-V2 bundle from" in ln and info["staging_line"] is None:
            info["staging_line"] = ln.strip()
        elif '"event": "best_bundle_gcs_sync"' in ln:
            try:
                info["syncs"].append(json.loads(ln[ln.index("{"):]))
            except Exception:
                pass
        if ln.startswith("[step "):
            try:
                rec = json.loads(ln.split("] ", 1)[1])
            except Exception:
                continue
            last_step = int(rec.get("step", 0))
            info["steps"][last_step] = rec
            vram = rec.get("peak_vram_gib", vram)
            for k in ("loss", "rem_dist_loss"):
                v = rec.get(k)
                if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))):
                    nonfinite = True
        elif ln.startswith("[val step="):
            try:
                val = json.loads(ln.split("] ", 1)[1])
                info["vals"].append(val)
            except Exception:
                pass
    return last_step, vram, val, nonfinite, info


def finite(x):
    return isinstance(x, (int, float)) and x == x and x not in (float("inf"), float("-inf"))


def bundle_state():
    """GCS generations of the sealed bundle objects + dtype_manifest.json weights_sha256 (metadata + one 38 KB read)."""
    rc, out = run([G, "storage", "ls", "-a", BUNDLE + "/*"], 90)
    gens = {}
    for ln in out.splitlines():
        m = re.match(r"^gs://\S+/consolidated_bundle/([^/#]+)#(\d+)$", ln.strip())
        if m:
            gens[m.group(1)] = m.group(2)
    rc2, man = run([G, "storage", "cat", BUNDLE + "/dtype_manifest.json"], 90)
    try:
        wsha = json.loads(man).get("weights_sha256")
    except Exception:
        wsha = None
    rc3, side = run([G, "storage", "cat", BUNDLE + "/model_consolidated.safetensors.sha256"], 60)
    side_sha = side.split()[0] if side.split() else None
    return gens, wsha, side_sha


def loaded_ckpt_line(info, errlines, outlines):
    gens, wsha, side_sha = bundle_state()
    same = all(gens.get(k) == v for k, v in GENS_AT_SUBMIT.items())
    ts = info["train_start"] or {}
    mism = [ln.strip()[:200] for ln in outlines + errlines if "SHA256 mismatch" in ln]
    staged_from = ""
    if info["staging_line"]:
        m = re.search(r"from (\S+) ->", info["staging_line"])
        staged_from = m.group(1) if m else info["staging_line"][-160:]
    proven = (staged_from.rstrip("/") == BUNDLE and same and wsha == SEALED_SHA and side_sha == SEALED_SHA
              and ts.get("backbone_type") == "spatial_v2" and not mism)
    return ("LOADED_CKPT | proven_sealed=%s | staged_from=%s | gcs dtype_manifest.weights_sha256=%s sidecar=%s "
            "(sealed %s: %s) | gcs_generations_unchanged_since_submit=%s weights_gen=%s | train_start seen: "
            "backbone_type=%s arm=%s spatial_v2_bundle=%s gdn_fp32=%s (loader verify_sha256=True raises on any "
            "weights != dtype_manifest mismatch) | sha_mismatch_lines=%s" % (
                proven, staged_from or None, wsha, side_sha, SEALED_SHA[:12], wsha == SEALED_SHA == side_sha, same,
                gens.get("model_consolidated.safetensors"), ts.get("backbone_type"), ts.get("arm"),
                ts.get("spatial_v2_bundle"), ts.get("gated_deltanet_fp32_count"), mism[:2] or "none"))


def n0_info():
    _, _, _, _, info = parse(read_lines(N0_LOG))
    return info


def norm_quota(bq):
    bq = dict(bq or {})
    if bq.get("recovery_shard_dir"):
        bq["recovery_shard_dir"] = os.path.basename(str(bq["recovery_shard_dir"]))
    return bq


def start_fields(line):
    out = {}
    for k in ("steps", "seed", "exclude_scenes", "sharding", "freeze_qwen_vision", "arm"):
        m = re.search(r"\b%s=(\S+)" % k, line or "")
        out[k] = m.group(1) if m else None
    return out


def recipe_norm(line):
    s = (line or "")
    s = s[s.find("NAV_RECIPE="):] if "NAV_RECIPE=" in s else s
    return re.sub(r"--gcs-best-dst \S+", "--gcs-best-dst <run>", s)


def check30(info, rss):
    ts = info["train_start"] or {}
    bq = ts.get("balanced_quota") or {}
    q = bq.get("quota") or {}
    steps = [info["steps"][k] for k in sorted(info["steps"]) if k <= 30]
    fin = all(finite(r.get("loss")) and finite(r.get("rem_dist_loss")) for r in steps)
    vr = max([r.get("peak_vram_gib") or 0 for r in steps] or [0])
    base = ("CHECK30 | recipe_line=%r | gdn_fp32=%s/72 samples=%s scenes=%s excluded=%s soft_stop=%s quota=%s,%s,%s,%s "
            "stop_bucket=%s radius=%s freeze_qwen_vision=%s | steps<=30 finite loss+rem_dist=%s (n=%d) | "
            "peak_vram=%.2f GiB (<%.0f) | maxrss=%s GiB (<%.0f)" % (
                recipe_norm(info["recipe_line"]), ts.get("gated_deltanet_fp32_count"), ts.get("dataset_samples"),
                ts.get("dataset_scenes"), len(ts.get("excluded_scenes") or []),
                (bq.get("main_bucket_sizes") or {}).get("stop"), q.get("stop"), q.get("forward"), q.get("turn_left"),
                q.get("turn_right"), bq.get("stop_bucket"), bq.get("stop_radius_m"), ts.get("freeze_qwen_vision"),
                fin, len(steps), vr, VRAM_REPORT_GIB, "%.1f" % rss if rss is not None else "na", RSS_REPORT_GIB))
    # ---- field-by-field comparison with N0_v4 ----
    n0 = n0_info()
    nts = n0["train_start"] or {}
    same, intended, unexpected = [], [], []
    for k in sorted(set(ts) | set(nts)):
        if k == "event":
            continue
        a, b = nts.get(k), ts.get(k)
        if k == "balanced_quota":
            a, b = norm_quota(a), norm_quota(b)
        if a == b:
            same.append(k)
        elif k in INTENDED:
            intended.append("%s(%s->%s)" % (k, str(a)[:40], str(b)[:40]))
        else:
            unexpected.append("%s(N0=%s S2=%s)" % (k, str(a)[:120], str(b)[:120]))
    s0, s2 = start_fields(n0["start_line"]), start_fields(info["start_line"])
    for k in ("steps", "seed", "exclude_scenes"):
        (same if s0[k] == s2[k] else unexpected).append(
            "start.%s" % k if s0[k] == s2[k] else "start.%s(N0=%s S2=%s)" % (k, s0[k], s2[k]))
    r0, r2 = recipe_norm(n0["recipe_line"]), recipe_norm(info["recipe_line"])
    if r0 and r0 == r2:
        same.append("NAV_RECIPE_line(except --gcs-best-dst)")
    else:
        unexpected.append("NAV_RECIPE_line(N0=%r S2=%r)" % (r0[-160:], r2[-160:]))
    # lr_head encodes HEAD_LR and WARMUP_STEPS: linear warmup lr = HEAD_LR * k / W for k <= W.
    ok_s2 = all(abs(info["steps"][k].get("lr_head", -1) - HEAD_LR * k / S2_WARMUP) <= 1e-12 + 1e-6 * HEAD_LR
                for k in range(1, 31) if k in info["steps"])
    ok_n0 = all(abs(n0["steps"][k].get("lr_head", -1) - HEAD_LR * k / N0_WARMUP) <= 1e-12 + 1e-6 * HEAD_LR
                for k in range(1, 31) if k in n0["steps"])
    n_s2 = sum(1 for k in range(1, 31) if k in info["steps"])
    n_n0 = sum(1 for k in range(1, 31) if k in n0["steps"])
    lr_txt = ("lr_head k=1..30: S2 == 2e-4*k/%d for %d/%d steps: %s; N0 == 2e-4*k/%d (%d steps): %s "
              "[INTENDED: WARMUP_STEPS %d vs %d, HEAD_LR 2e-4 both]" % (
                  S2_WARMUP, n_s2, 30, ok_s2, N0_WARMUP, n_n0, ok_n0, S2_WARMUP, N0_WARMUP))
    if not (ok_s2 and ok_n0):
        unexpected.append("lr_head_schedule")
    cmp_txt = ("CHECK30_VS_N0 | UNEXPECTED=%s | intended=%s | same=%s | %s" % (
        unexpected or "none", intended, same, lr_txt))
    return base, cmp_txt


def snapshot_ready(uri):
    if not uri:
        return None
    rc, out = run([G, "storage", "ls", uri.rstrip("/") + "/BEST_BUNDLE_READY.json"], 60)
    return rc == 0 and "BEST_BUNDLE_READY.json" in out


def check250(info):
    v = [x for x in info["vals"] if int(x.get("step", -1)) == VAL_EVERY]
    v = v[0] if v else {}
    keys = ("val_terminal_stop_auroc", "val_near1m_stop_auroc", "val_rem_dist_mae_m", "val_move3_acc")
    sy = [x for x in info["syncs"] if int(x.get("step", -1)) == VAL_EVERY]
    sy = sy[-1] if sy else {}
    return ("CHECK250 | val: %s all_finite=%s is_best=%s val_s=%s | snapshot_sync: ok=%s snapshot_ok=%s pointer_ok=%s "
            "pointer_regression_refused=%s attempt_uid=%s uri=%s READY_on_gcs=%s elapsed_s=%s err=%s | "
            "(best_bundle/ appears only at run end; absent mid-run is healthy)" % (
                " ".join("%s=%s" % (k, v.get(k)) for k in keys), all(finite(v.get(k)) for k in keys) if v else False,
                v.get("is_best"), v.get("val_s"), sy.get("ok"), sy.get("snapshot_ok"), sy.get("pointer_ok"),
                sy.get("pointer_regression_refused"), sy.get("attempt_uid"), sy.get("snapshot_uri"),
                snapshot_ready(sy.get("snapshot_uri")), sy.get("elapsed_s"), (sy.get("error") or "")[:200]))


def main():
    t_start = time.time()
    prev_step, prev_t = None, None
    last_change_t = time.time()
    ssh_fail = 0
    first_run_t = None
    did_ckpt = did30 = did250 = False
    sa_last = ""
    once = os.environ.get("WATCH_ONCE") == "1"
    while True:
        ok, d = ssh_probe()
        ssh_fail = 0 if ok else ssh_fail + 1
        lines, errlines = read_log()
        step, vram, val, nonfinite, info = parse(lines)
        t = time.time()
        if step is not None and step != prev_step:
            spm = None
            if prev_step is not None and prev_t is not None and t > prev_t:
                spm = (step - prev_step) / ((t - prev_t) / 60.0)
            prev_step, prev_t, last_change_t = step, t, t
        else:
            spm = 0.0 if prev_step is not None else None
        sq, sa = d.get("SQ", ""), d.get("SA", "")
        sa_last = sa or sa_last
        state = (sq.split("|")[0] if sq else "") or (sa.split("|")[0] if sa else "") or ("SSH_FAIL" if not ok else "?")
        if state == "RUNNING" and first_run_t is None:
            first_run_t = t
            last_change_t = t
        sqf = sq.split("|")
        node = sqf[1] if len(sqf) > 1 else ""
        sreason = sqf[2] if len(sqf) > 2 else ""
        rss = rss_gib(d.get("SS", ""))
        vtxt = "none"
        if val:
            vtxt = "val@%s term_auroc=%.4f near1m_auroc=%.4f rem_mae=%.3f move3=%.4f" % (
                val.get("step"), val.get("val_terminal_stop_auroc", float("nan")),
                val.get("val_near1m_stop_auroc", float("nan")), val.get("val_rem_dist_mae_m", float("nan")),
                val.get("val_move3_acc", float("nan")))
        emit("%s | state=%s reason=%s node=%s sacct=%s | step=%s/%d spm=%s | maxrss=%s GiB peak_vram=%s GiB | %s | top=%s miss=%s"
             % (now_et(), state, sreason, node, sa, step, STEPS_TOTAL, "%.2f" % spm if spm is not None else "na",
                "%.1f" % rss if rss is not None else "na", vram, vtxt, d.get("TOP", "?"), d.get("MISS", "?")))
        if not did_ckpt and info["train_start"] is not None:
            emit(loaded_ckpt_line(info, errlines, lines))
            did_ckpt = True
        if not did30 and step is not None and step >= 30:
            for ln in check30(info, rss):
                emit(ln)
            did30 = True
        sync250 = any(int(x.get("step", -1)) == VAL_EVERY for x in info["syncs"])
        val250 = any(int(x.get("step", -1)) == VAL_EVERY for x in info["vals"])
        if not did250 and val250 and (sync250 or (step or 0) >= VAL_EVERY + 25):
            emit(check250(info))
            did250 = True
        mism = any("SHA256 mismatch" in ln for ln in lines + errlines)
        reason = None
        if once:
            reason = "single test poll (WATCH_ONCE=1)"
        elif ssh_fail >= 2:
            reason = "ssh to orchard failed twice in a row"
        elif ok and not sq and sa and sa.split("|")[0].split()[0] in END_STATES:
            reason = "job ended"
        elif ok and not sq and not sa:
            reason = "job not found in squeue or sacct"
        elif mism:
            reason = "SHA256 mismatch in job log (bundle weights != its dtype_manifest)"
        elif ok and (d.get("MISS", "0") != "0" or int(d.get("TOP", TOP_MIN) or 0) < TOP_MIN):
            reason = "project dir lost files: top=%s missing_sentinels=%s" % (d.get("TOP"), d.get("MISS"))
        elif rss is not None and rss > RSS_EXIT_GIB:
            reason = "MaxRSS %.1f GiB > %.0f GiB" % (rss, RSS_EXIT_GIB)
        elif isinstance(vram, (int, float)) and vram > VRAM_EXIT_GIB:
            reason = "peak VRAM %.1f GiB > %.0f GiB" % (vram, VRAM_EXIT_GIB)
        elif nonfinite:
            reason = "non-finite loss or rem_dist_loss in live log"
        elif t - t_start > MAX_LIFETIME_S:
            reason = "watchdog lifetime cap reached"
        elif state == "RUNNING" and step is None and first_run_t is not None and t - first_run_t > START_STALL_S:
            reason = "RUNNING %d min with no training step yet (staging/load hang?)" % ((t - first_run_t) / 60)
        elif state == "RUNNING" and step is not None:
            in_val = step % VAL_EVERY == 0 and not (val and int(val.get("step", -1)) == step)
            limit = END_STALL_S if step >= STEPS_TOTAL else (VAL_STALL_S if in_val else STALL_S)
            if t - last_change_t > limit:
                reason = "no new step for %d min at step %d (limit %d min, in_val=%s)" % (
                    (t - last_change_t) / 60, step, limit / 60, in_val)
        if reason:
            if once:
                emit("WATCH_TEST_DONE %s | sacct=%s | %s" % (reason, sa_last or "na", now_et()))
            else:
                emit("WATCH_EXIT %s | sacct=%s | %s" % (reason, sa_last or "na", now_et()))
            return 0
        dense = state == "RUNNING" and (step is None or step < 30 or (190 <= step and not did250))
        time.sleep(DENSE_POLL_S if dense else POLL_S)


if __name__ == "__main__":
    sys.exit(main())
