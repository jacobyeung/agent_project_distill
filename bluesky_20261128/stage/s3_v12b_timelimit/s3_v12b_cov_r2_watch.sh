#!/usr/bin/env bash
# [r2 copy of watch/s3_v12b_cov_watch.sh: live log, state dir and status file renamed to s3_v12b_cov_r2] Read-only watchdog for Orchard Stage-3 job s3_v12b_cov_r2 (1,000 steps, parent s2_v12_lm). Adapted from s3_v11_final_watch.sh.
# Usage: JOB=<id> EXPECT_S2_SHA=<64hex> s3_v12b_cov_watch.sh once   -> one poll, print the status line(s)
#        JOB=<id> EXPECT_S2_SHA=<64hex> s3_v12b_cov_watch.sh loop   -> poll on the cadence below, append to STATUS
# Cadence: every 1 min for the first 30 min after the job is first seen RUNNING (and while PENDING), then every 5 min.
# One `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard` per poll plus two GCS reads of the live log.
# An ssh failure alone never raises an alarm (it is shown as ssh_rc=<rc>; state then comes from the last good poll).
# ALARM lines are reports only: the watchdog never cancels, holds, releases, resubmits or deletes anything, and never acts on the job.
# Status line: state, node, step/1000, rate, l_lm, rank-0 process memory (host+child RSS), cgroup accounting (includes file
# cache, harmless; reported only), peak VRAM from the trainer's peak_alloc/peak_reserved, the start-up data line, parent hash.
# T2a (design 5.3) is printed once the window exists: steps 1-50 against the sealed run's steps 1-50, steps 951-1000 against
# its steps 551-600 (window mean of l_geo/l_qmg/l_zhi outside the sealed per-step range, or step_time_s mean above 2x, is a FLAG).
# Ends with WATCH_EXIT and the sacct state when the job leaves the queue.
set -u
JOB="${JOB:?set JOB=<stage-3 job id>}"
EXPECT_S2_SHA="${EXPECT_S2_SHA:?set EXPECT_S2_SHA=<parent weights sha256>}"
EXPECT_QA="${EXPECT_QA:-7289}"
STALL_S="${STALL_S:-900}"
FIRST_STEP_S="${FIRST_STEP_S:-2400}"
PROC_MEM_LIMIT="${PROC_MEM_LIMIT:-64}"
LIVE="${LIVE_PREFIX:-gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_v12b_cov_r2}/job_${JOB}"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
D=${STATE_DIR:-${WS}/watch/s3_v12b_cov_r2_state}
STATUS=${WS}/logs/s3_v12b_cov_r2_watch_status.txt
REF=${WS}/logs/s3_v11_final/train_log.jsonl
mkdir -p "$D"
REMOTE="sacct -j ${JOB} -X -n -P -o State,Elapsed,NodeList,ExitCode | head -1; squeue -j ${JOB} -h -o 'SQ=%T|%r' 2>/dev/null; true"

poll() {
  local now_et now_s r ssh_rc
  now_et=$(TZ=America/New_York date '+%F %T %Z'); now_s=$(date +%s)
  r=$(timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard "$REMOTE" 2>/dev/null); ssh_rc=$?
  timeout 60 "$G" storage cat "${LIVE}.out" > "$D/out.new" 2>/dev/null && mv -f "$D/out.new" "$D/out.txt"
  timeout 60 "$G" storage cat "${LIVE}.err" > "$D/err.new" 2>/dev/null && mv -f "$D/err.new" "$D/err.txt"
  python3 -I - "$D" "$now_s" "$now_et" "$ssh_rc" "$STALL_S" "$FIRST_STEP_S" "$PROC_MEM_LIMIT" "$EXPECT_QA" "$EXPECT_S2_SHA" "$REF" "$r" <<'PY'
import sys, re, json, os
d, now_s, now_et, ssh_rc = sys.argv[1], int(sys.argv[2]), sys.argv[3], int(sys.argv[4])
stall_s, first_s, plim, exp_qa, exp_sha, ref, r = int(sys.argv[5]), int(sys.argv[6]), float(sys.argv[7]), int(sys.argv[8]), sys.argv[9], sys.argv[10], sys.argv[11]
stp = os.path.join(d, "state.json")
try: st = json.load(open(stp))
except Exception: st = {}
state = elapsed = node = exitc = "?"; sq = ""
for l in [l for l in r.splitlines() if l.strip()]:
    if l.startswith("SQ="): sq = l[3:]
    elif "|" in l and state == "?":
        p = l.split("|"); state, elapsed, node, exitc = (p + ["?"] * 4)[:4]
if ssh_rc == 0 and state != "?":
    st["last_state"], st["last_node"] = state, node
elif ssh_rc != 0:
    state, node = st.get("last_state", "?") + "(last)", st.get("last_node", "?")
rd = lambda n: open(os.path.join(d, n), errors="replace").read() if os.path.exists(os.path.join(d, n)) else ""
out, err = rd("out.txt"), rd("err.txt")
recs = {}
for s, tot, js in re.findall(r"\[stage3 (\d+)/(\d+)\] (\{[^\n]*\})", out):
    try: recs[int(s)] = json.loads(js)
    except Exception: pass
step = max(recs) if recs else 0
lm = f"l_lm={recs[step].get('l_lm')}" if recs else "l_lm=n/a"
mems = re.findall(r"\[stage3 mem rank0 step(\d+)\] host_rss=([\d.]+) child_rss=([\d.]+) cgroup=([\d.]+) GiB(?: peak_alloc=([\d.]+) peak_reserved=([\d.]+) GiB)? epoch=(\d+)", out)
h = c = g = 0.0
if mems:
    ms, h, c, g, pa, pr, ep = mems[-1]; h, c, g = float(h), float(c), float(g)
    mem = f"procmem@{ms}={h+c:.2f}GiB cgroup={g:.1f}GiB(file-cache incl., harmless) ep={ep}"
else:
    mem = "procmem=n/a"
pk_a = [float(v.get("peak_alloc_gib")) for v in recs.values() if v.get("peak_alloc_gib") is not None]
pk_r = [float(v.get("peak_reserved_gib")) for v in recs.values() if v.get("peak_reserved_gib") is not None]
vram = f"peakVRAM={max(pk_a):.2f}alloc/{max(pk_r):.2f}res GiB" if pk_a else "peakVRAM=n/a"
alarms = []
dl = re.findall(r"\[Stage-3 Data\] (\{[^\n]*\})", out)
if dl:
    try:
        j = json.loads(dl[-1]); js = j.get("join_stats", {}); ex = js.get("stage3_exclusions", {})
        data = (f"data qa={j.get('qa')} (expect {exp_qa}) replay={j.get('replay')} frac={j.get('replay_frac_effective')} "
                f"rows={js.get('total_e05_rows')} matched={js.get('matched')} rejected={js.get('rejected')} dropped_devtwins={ex.get('dropped_qa_rows')}")
        if j.get("qa") != exp_qa: alarms.append(f"T1 qa {j.get('qa')} != {exp_qa}")
        if js.get("rejected") != 0: alarms.append(f"T1 join rejected {js.get('rejected')}")
        if abs(float(j.get("replay_frac_effective", -1)) - 0.25) > 0.01: alarms.append(f"T1 replay frac {j.get('replay_frac_effective')}")
    except Exception:
        data = "data=unparsed"
else:
    data = "data=n/a"
ph = re.findall(r"Stage-2 parent weights_sha256=([0-9a-f]{64})", out)
if ph:
    hs = "s2hash=ok" if ph[-1] == exp_sha else f"s2hash=MISMATCH({ph[-1][:12]})"
    if ph[-1] != exp_sha: alarms.append("parent hash differs from the expected one")
else:
    hs = "s2hash=n/a"
vis = re.findall(r'"base_vision_trainable_params": (\d+)', out)
vs = f"base_vis_trainable={vis[0]}" if vis else ""
if vis and vis[0] != "0": alarms.append(f"base_vision_trainable_params={vis[0]}")
if re.search(r'"(?:loss|l_lm|l_geo|l_qmg|l_zhi|l_aux_slot|grad_norm)": (?:NaN|Infinity|-Infinity|nan|inf)', out): alarms.append("non-finite loss or grad_norm")
m = re.findall(r"(?:Traceback|FATAL|OOM|Killed|out of memory|oom-kill|[A-Za-z]+Error)[^\n]{0,120}", err[-20000:] + out[-20000:])
if m: alarms.append("errsig=" + m[-1][:160])
if step != st.get("step"):
    if st.get("step") is not None and st.get("t") and step > st["step"]:
        st["rate"] = round((step - st["step"]) / max(1e-9, (now_s - st["t"]) / 60.0), 3)
    st["step"], st["t"] = step, now_s
st.setdefault("t", now_s)
if ssh_rc == 0 and state == "RUNNING" and not st.get("run_t0"): st["run_t0"] = now_s; st["t"] = now_s
if state == "RUNNING":
    quiet = now_s - st["t"]
    if step == 0 and quiet > first_s: alarms.append(f"no first step {quiet//60} min after RUNNING")
    elif step > 0 and quiet > stall_s: alarms.append(f"no new step for {quiet//60} min (last {step})")
if h + c > plim: alarms.append(f"process memory {h+c:.1f} GiB > {plim} GiB")
# T2a (design 5.3)
def win(rows, lo, hi):
    return [rows[s] for s in range(lo, hi + 1) if s in rows]
t2 = []
try:
    refrows = {json.loads(l)["step"]: json.loads(l) for l in open(ref)}
except Exception:
    refrows = {}
for (lo, hi, rlo, rhi) in ((1, 50, 1, 50), (951, 1000, 551, 600)):
    w = win(recs, lo, hi); rw = win(refrows, rlo, rhi)
    if len(w) == hi - lo + 1 and rw:
        fl = []
        parts = []
        for k in ("l_geo", "l_qmg", "l_zhi"):
            mu = sum(float(x[k]) for x in w) / len(w); lo_r = min(float(x[k]) for x in rw); hi_r = max(float(x[k]) for x in rw)
            parts.append(f"{k}={mu:.3f}[{lo_r:.2f},{hi_r:.2f}]")
            if not (lo_r <= mu <= hi_r): fl.append(k)
        stm = sum(float(x["step_time_s"]) for x in w) / len(w); rst = sum(float(x["step_time_s"]) for x in rw) / len(rw)
        parts.append(f"step_time={stm:.1f}s(<= {2*rst:.1f})")
        if stm > 2 * rst: fl.append("step_time")
        for k in ("l_lm", "l_aux_slot"):
            parts.append(f"{k}={sum(float(x[k]) for x in w)/len(w):.3f}(ref {sum(float(x[k]) for x in rw)/len(rw):.3f}, reported only)")
        t2.append(f"T2a steps {lo}-{hi} vs sealed {rlo}-{rhi}: " + " ".join(parts) + (" FLAG:" + ",".join(fl) if fl else " ok"))
        if fl: alarms.append(f"T2a flag steps {lo}-{hi}: {','.join(fl)}")
rate = st.get("rate")
spm = f"{rate:.2f}step/min ({60.0/rate:.1f}s/step)" if rate else "rate=n/a"
line = (f"{now_et} job={state}{('/' + sq) if sq else ''} el={elapsed} node={node} step={step}/1000 {spm} {lm} {mem} {vram} "
        f"{data} {hs} {vs}" + (f" ssh_rc={ssh_rc}" if ssh_rc else ""))
running_first30 = (state.startswith("PENDING")) or (st.get("run_t0") and now_s - st["run_t0"] < 1800)
st["next"] = 60 if running_first30 else 300
for t in t2:
    if t not in st.setdefault("t2_printed", []):
        st["t2_printed"].append(t); line += "\n" + t
json.dump(st, open(stp, "w"))
print(line)
for a in alarms:
    print(f"ALARM {now_et} {a}")
if ssh_rc == 0 and state not in ("?", "RUNNING", "PENDING", "REQUEUED", "CONFIGURING", "SUSPENDED", "COMPLETING"):
    print(f"WATCH_EXIT {now_et} sacct_state={state} exit={exitc} elapsed={elapsed} last_step={step}")
PY
}

case "${1:-once}" in
  once) poll ;;
  loop)
    while true; do
      res=$(poll); printf '%s\n' "$res" >> "$STATUS"
      if printf '%s\n' "$res" | grep -q '^WATCH_EXIT'; then exit 0; fi
      nxt=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("next",300))' "$D/state.json" 2>/dev/null || echo 300)
      sleep "${nxt:-300}"
    done ;;
esac
