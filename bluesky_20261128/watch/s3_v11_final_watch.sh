#!/usr/bin/env bash
# Read-only watchdog for Orchard Stage-3 job s3_v11_final (600 steps).
# Usage: JOB=<id> s3_v11_final_watch.sh once   -> one poll, print the status line
#        JOB=<id> s3_v11_final_watch.sh loop   -> poll every INTERVAL s, append to STATUS, exit on a stop condition
# Never cancels, resubmits or deletes anything. One short `ssh orchard` per poll; GCS reads only.
# Status line: state, node, step/600, rate, process memory (rank0 host+child RSS), cgroup memory accounting,
# peak VRAM (max nvidia-smi memory.used over polls, read with srun --overlap), last loss/grad_norm.
# Ends with a WATCH_EXIT line carrying the sacct state.
set -u
JOB="${JOB:?set JOB=<stage-3 job id>}"
INTERVAL="${INTERVAL:-60}"
STALL_S="${STALL_S:-900}"
PROC_MEM_LIMIT="${PROC_MEM_LIMIT:-250}"
CGROUP_LIMIT="${CGROUP_LIMIT:-480}"
LIVE="gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_v11_final/job_${JOB}"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
D=/scratch/jjyeung/orch_home_distill/bluesky_20261128/watch/s3_v11_final_state
STATUS=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s3_v11_final_watch_status.txt
mkdir -p "$D"
P=/project/community/jjyeung
REMOTE="sacct -j ${JOB} -X -n -P -o State,Elapsed,NodeList,ExitCode | head -1; \
echo SQ=\$(squeue -h -j ${JOB} -o '%T|%r' 2>/dev/null); \
if squeue -h -j ${JOB} -o %T 2>/dev/null | grep -q RUNNING; then \
  echo VRAM=\$(timeout 25 srun --overlap --jobid=${JOB} -n1 nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits 2>/dev/null | sort -n | tail -1); fi; \
echo FILL=\$(df --output=pcent /project/community | tail -1 | tr -d ' %'); \
echo TOP=\$(ls ${P} | wc -l); \
echo SHARDS=\$(ls ${P}/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a/ 2>/dev/null | grep -c 'safetensors\$'); \
for f in ${P}/gcloud ${P}/45e92888780e/envs/e_sv/bin/python ${P}/45e92888780e/py ${P}/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a/config.json; do [ -e \$f ] || echo MISSING=\$f; done"

poll() {
  local now_et now_s r ssh_rc
  now_et=$(TZ=America/New_York date '+%F %T %Z'); now_s=$(date +%s)
  r=$(timeout 75 ssh -o BatchMode=yes -o ConnectTimeout=20 orchard "$REMOTE" 2>/dev/null); ssh_rc=$?
  timeout 60 "$G" storage cat "${LIVE}.out" > "$D/out.txt" 2>/dev/null || true
  timeout 60 "$G" storage cat "${LIVE}.err" > "$D/err.txt" 2>/dev/null || true
  python3 -I - "$D" "$now_s" "$now_et" "$ssh_rc" "$STALL_S" "$PROC_MEM_LIMIT" "$CGROUP_LIMIT" "$r" <<'PY'
import sys, re, json, os
d, now_s, now_et, ssh_rc, stall_s, pmem_lim, cg_lim, r = sys.argv[1], int(sys.argv[2]), sys.argv[3], int(sys.argv[4]), int(sys.argv[5]), float(sys.argv[6]), float(sys.argv[7]), sys.argv[8]
st_path = os.path.join(d, "state.json")
try: st = json.load(open(st_path))
except Exception: st = {}
lines = [l for l in r.splitlines() if l.strip()]
state = elapsed = node = exitc = "?"
fill = top = shards = "?"; missing = []; vram = None; sq = ""
for l in lines:
    if l.startswith("FILL="): fill = l[5:]
    elif l.startswith("TOP="): top = l[4:]
    elif l.startswith("SHARDS="): shards = l[7:]
    elif l.startswith("MISSING="): missing.append(l[8:])
    elif l.startswith("SQ="): sq = l[3:]
    elif l.startswith("VRAM="):
        v = l[5:].strip()
        if v.isdigit(): vram = int(v) / 1024.0
    elif "|" in l and state == "?":
        p = l.split("|"); state, elapsed, node, exitc = (p + ["?"] * 4)[:4]
def rd(n):
    p = os.path.join(d, n)
    return open(p, errors="replace").read() if os.path.exists(p) else ""
out, err = rd("out.txt"), rd("err.txt")
steps = re.findall(r"\[stage3 (\d+)/(\d+)\] (\{[^\n]*\})", out)
step = int(steps[-1][0]) if steps else 0
lossinfo = ""
if steps:
    try:
        j = json.loads(steps[-1][2]); lossinfo = f"loss={j.get('loss')} gn={j.get('grad_norm')} st={j.get('step_time_s')}s"
    except Exception: pass
mems = re.findall(r"\[stage3 mem rank0 step(\d+)\] host_rss=([\d.]+) child_rss=([\d.]+) cgroup=([\d.]+) GiB epoch=(\d+)", out)
if mems:
    ms, h, c, g, ep = mems[-1]; h, c, g = float(h), float(c), float(g)
    mem = f"mem@{int(ms)} rank0 host+child={h+c:.1f} cgroup={g:.1f}GiB ep={ep}"
else:
    h = c = g = 0.0; mem = "mem=n/a"
if vram is not None: st["peak_vram"] = max(st.get("peak_vram", 0.0), vram)
vr = f"VRAMnow={vram:.1f}GiB peakVRAM={st['peak_vram']:.1f}GiB" if vram is not None else (f"peakVRAM={st['peak_vram']:.1f}GiB" if st.get("peak_vram") else "VRAM=n/a")
hash_ok = "s2hash=ok" if re.search(r"Stage-2 parent weights_sha256=[0-9a-f]{64}", out) else ""
if step != st.get("step"):
    if st.get("step") is not None and st.get("t") and step > st["step"]:
        rate = (step - st["step"]) / max(1e-9, (now_s - st["t"]) / 60.0)
        st["rate"] = round(rate, 2)
    st["step"], st["t"] = step, now_s
st.setdefault("start", now_s)
if ssh_rc == 0 and state != "?" and state != st.get("state"):
    st["state"], st["t"] = state, now_s
if ssh_rc == 0 and top not in ("?", ""):
    st.setdefault("top_base", int(top)); st.setdefault("shards_base", int(shards) if shards.isdigit() else 0)
st["ssh_fail"] = 0 if ssh_rc == 0 else st.get("ssh_fail", 0) + 1
errtail = ""
m = re.findall(r"(?:Traceback|FATAL|OOM|Killed|out of memory|oom-kill|[A-Za-z]+Error)[^\n]{0,120}", err[-20000:] + out[-20000:])
if m: errtail = "errsig=" + m[-1]
nonfinite = bool(re.search(r'"(?:loss|grad_norm)": (?:NaN|Infinity|-Infinity|nan|inf)', out))
rate = st.get("rate")
spm = f"{rate:.2f}step/min ({60.0/rate:.1f}s/step)" if rate else "rate=n/a"
line = (f"{now_et} job={state} sq={sq or '-'} el={elapsed} node={node} step={step}/600 {spm} {mem} {vr} {lossinfo} {hash_ok} "
        f"fill=/project/community {fill}% top={top} shards={shards}" + (f" MISSING={','.join(missing)}" if missing else "") +
        (f" ssh_rc={ssh_rc}" if ssh_rc else "") + (" NONFINITE" if nonfinite else "") + (f" {errtail[:160]}" if errtail else ""))
reason = ""
if ssh_rc == 0 and state not in ("?", "RUNNING", "PENDING", "REQUEUED", "CONFIGURING"):
    reason = f"job ended sacct_state={state} exit={exitc}"
elif now_s - st["t"] > stall_s and state in ("RUNNING", "?"):
    reason = f"no new step for {(now_s - st['t'])//60} min (last step {step})"
elif nonfinite:
    reason = "non-finite loss or grad_norm in log"
elif h + c > pmem_lim:
    reason = f"rank0 process memory {h+c:.1f} GiB > {pmem_lim} GiB"
elif g > cg_lim:
    reason = f"cgroup memory {g:.1f} GiB > {cg_lim} GiB"
elif missing or (ssh_rc == 0 and top.isdigit() and int(top) < st.get("top_base", 0)) or (ssh_rc == 0 and shards.isdigit() and int(shards) < st.get("shards_base", 0)):
    reason = "project directory lost files"
elif st["ssh_fail"] >= 2:
    reason = "ssh orchard failed twice in a row"
json.dump(st, open(st_path, "w"))
print(line)
if reason: print(f"WATCH_EXIT {now_et} sacct_state={state} {reason}")
PY
}

case "${1:-once}" in
  once) poll ;;
  loop)
    while true; do
      res=$(poll); printf '%s\n' "$res" >> "$STATUS"
      if printf '%s\n' "$res" | grep -q '^WATCH_EXIT'; then exit 0; fi
      sleep "$INTERVAL"
    done ;;
esac
