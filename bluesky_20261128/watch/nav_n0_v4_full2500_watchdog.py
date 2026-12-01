#!/usr/bin/env python3
"""Detached read-only watchdog for Orchard job 177944 (N0_v4, 2500 steps).

Every 5 min (1 min while RUNNING before step 30 and around the step-250 validation + snapshot sync): one short
`ssh orchard` (job state + reason, MaxRSS, /project sentinels) + a GCS read of the live log. A held or pending job is
never a stall. One-time CHECK30 / CHECK250 lines record the brief's step-30 and step-250 evidence.
Appends one status line per poll; writes `WATCH_EXIT <reason>` and exits on: job end (any state), no new step for
20 min outside a validation pass, memory over limit, /project/community/jjyeung losing files, or ssh failing twice
in a row. Never cancels, releases, resubmits or deletes anything.
"""
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone, timedelta

JOB = os.environ.get("WATCH_JOB", "177944")
STEPS_TOTAL = 2500
VAL_EVERY = 250
POLL_S = int(os.environ.get("WATCH_POLL_S", "300"))
STALL_S = 20 * 60          # no new step for 20 min outside validation
VAL_STALL_S = 60 * 60      # allowance while a validation pass / best export runs
END_STALL_S = 90 * 60      # allowance after the last step (final export + GCS upload)
RSS_LIMIT_GIB = 250.0      # brief: RSS < 250/512 GiB
VRAM_LIMIT_GIB = 50.0      # brief: peak VRAM < 50 GiB
START_STALL_S = 45 * 60    # RUNNING but no step 1 yet (old run: ~4 min staging + 163 s step 1)
MAX_LIFETIME_S = 48 * 3600  # job may stay held behind Stage-2 and Stage-3, then ~4 h training + upload
DENSE_POLL_S = 60
G = "/scratch/jjyeung/gcloud_local/gcloud_orchard.sh"
LIVE = "gs://cmu-gpucloud-jjyeung/orchard_live_logs/nav_e2e_N0_v4_10pct_s17_k2500"
BASE = "/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs"
STATUS = os.path.join(BASE, "nav_n0_v4_full2500_watch_status.txt")
LOCAL = os.path.join(BASE, "nav_n0_v4_full2500_live")
TOP_MIN = 4  # /project/community/jjyeung had 4 top-level entries at submit
SENTINELS = [
    "/project/community/jjyeung/gcloud",
    "/project/community/jjyeung/45e92888780e/py/cpython-3.10.22-linux-x86_64-gnu/bin/python3.10",
    "/project/community/jjyeung/45e92888780e/envs/e_sv/lib/python3.10/site-packages/torch/__init__.py",
    "/project/community/jjyeung/45e92888780e/envs/e_sv/lib/python3.10/site-packages/transformers/__init__.py",
    "/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/"
    "c202236235762e1c871ad0ccb60c8ee5ba337b9a/model.safetensors-00004-of-00004.safetensors",
]
END_STATES = ("COMPLETED", "FAILED", "CANCELLED", "TIMEOUT", "OUT_OF_MEMORY", "NODE_FAIL", "PREEMPTED", "BOOT_FAIL",
              "DEADLINE")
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


def read_log():
    os.makedirs(LOCAL, exist_ok=True)
    dst = os.path.join(LOCAL, "job_%s.out" % JOB)
    run([G, "storage", "cp", "%s/job_%s.out" % (LIVE, JOB), dst], 90)
    run([G, "storage", "cp", "%s/job_%s.err" % (LIVE, JOB), os.path.join(LOCAL, "job_%s.err" % JOB)], 90)
    try:
        with open(dst, errors="replace") as f:
            return f.read().splitlines()
    except OSError:
        return []


def parse(lines):
    last_step, vram, val, nonfinite = None, None, None, False
    info = {"train_start": None, "recipe_line": None, "syncs": [], "vals": [], "steps": {}}
    for ln in lines:
        if ln.startswith('{"event": "train_start"'):
            try:
                info["train_start"] = json.loads(ln)
            except Exception:
                pass
        elif "NAV_RECIPE=" in ln and info["recipe_line"] is None:
            info["recipe_line"] = ln.strip()[-200:]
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


def check30(info, rss):
    ts = info["train_start"] or {}
    bq = ts.get("balanced_quota") or {}
    q = bq.get("quota") or {}
    steps = [info["steps"][k] for k in sorted(info["steps"]) if k <= 30]
    fin = all(finite(r.get("loss")) and finite(r.get("rem_dist_loss")) for r in steps)
    vr = max([r.get("peak_vram_gib") or 0 for r in steps] or [0])
    return ("CHECK30 | recipe_line=%r | gdn_fp32=%s/72 samples=%s scenes=%s excluded=%s soft_stop=%s quota=%s,%s,%s,%s "
            "stop_bucket=%s radius=%s | steps<=30 finite loss+rem_dist=%s (n=%d) | peak_vram=%.2f GiB (<50) | "
            "maxrss=%s GiB (<250)" % (
                info["recipe_line"], ts.get("gated_deltanet_fp32_count"), ts.get("dataset_samples"),
                ts.get("dataset_scenes"), len(ts.get("excluded_scenes") or []),
                (bq.get("main_bucket_sizes") or {}).get("stop"), q.get("stop"), q.get("forward"), q.get("turn_left"),
                q.get("turn_right"), bq.get("stop_bucket"), bq.get("stop_radius_m"), fin, len(steps), vr,
                "%.1f" % rss if rss is not None else "na"))


def check250(info):
    v = [x for x in info["vals"] if int(x.get("step", -1)) == VAL_EVERY]
    v = v[0] if v else {}
    keys = ("val_terminal_stop_auroc", "val_near1m_stop_auroc", "val_rem_dist_mae_m", "val_move3_acc")
    sy = [x for x in info["syncs"] if int(x.get("step", -1)) == VAL_EVERY]
    sy = sy[-1] if sy else {}
    return ("CHECK250 | val: %s all_finite=%s is_best=%s val_s=%s | snapshot_sync: ok=%s snapshot_ok=%s pointer_ok=%s "
            "uri=%s elapsed_s=%s err=%s | (best_bundle/ + READY appear only at run end; absent mid-run is healthy)" % (
                " ".join("%s=%s" % (k, v.get(k)) for k in keys), all(finite(v.get(k)) for k in keys) if v else False,
                v.get("is_best"), v.get("val_s"), sy.get("ok"), sy.get("snapshot_ok"), sy.get("pointer_ok"),
                sy.get("snapshot_uri"), sy.get("elapsed_s"), (sy.get("error") or "")[:200]))


def main():
    t_start = time.time()
    prev_step, prev_t = None, None
    last_change_t = time.time()
    ssh_fail = 0
    first_run_t = None
    did30 = did250 = False
    while True:
        ok, d = ssh_probe()
        ssh_fail = 0 if ok else ssh_fail + 1
        lines = read_log()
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
        if not did30 and step is not None and step >= 30:
            emit(check30(info, rss))
            did30 = True
        sync250 = any(int(x.get("step", -1)) == VAL_EVERY for x in info["syncs"])
        val250 = any(int(x.get("step", -1)) == VAL_EVERY for x in info["vals"])
        if not did250 and val250 and (sync250 or (step or 0) >= VAL_EVERY + 25):
            emit(check250(info))
            did250 = True
        reason = None
        if ssh_fail >= 2:
            reason = "ssh to orchard failed twice in a row"
        elif ok and not sq and sa and sa.split("|")[0].split()[0] in END_STATES:
            reason = "job ended: sacct=%s" % sa
        elif ok and not sq and not sa:
            reason = "job not found in squeue or sacct"
        elif ok and (d.get("MISS", "0") != "0" or int(d.get("TOP", TOP_MIN) or 0) < TOP_MIN):
            reason = "project dir lost files: top=%s missing_sentinels=%s" % (d.get("TOP"), d.get("MISS"))
        elif rss is not None and rss > RSS_LIMIT_GIB:
            reason = "MaxRSS %.1f GiB > %.0f GiB" % (rss, RSS_LIMIT_GIB)
        elif isinstance(vram, (int, float)) and vram > VRAM_LIMIT_GIB:
            reason = "peak VRAM %.1f GiB > %.0f GiB" % (vram, VRAM_LIMIT_GIB)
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
            emit("WATCH_EXIT %s | %s" % (reason, now_et()))
            return 0
        dense = state == "RUNNING" and (step is None or step < 30 or (190 <= step and not did250))
        time.sleep(DENSE_POLL_S if dense else POLL_S)


if __name__ == "__main__":
    sys.exit(main())
