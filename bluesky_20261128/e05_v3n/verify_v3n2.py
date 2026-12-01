#!/usr/bin/env python3
"""E05 v3n two-model visual consensus runner (Argon + Carbon referent gate, as in E05 v2).

Each candidate's referent objects are checked blind on their best GT frame by `gemini-4-argon` and
`gemini-4-carbon` (factory `verify_referent_argon_carbon`, unchanged). A candidate passes iff every referent
is agreed. Candidates are processed per family in sha256(row_id) order; the final selection (assemble step)
takes, per family, the first 464 passing candidates of a fully decided hash-order prefix.

API errors (429 / 5xx / timeouts after the client's own retries) never decide a candidate: it is requeued.
Any new HTTP 429 halves the worker limit at once. Status lines go to status.txt at least once a minute.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from gemini_client import GeminiInlineClient, encode_frame_jpeg_b64  # noqa: E402  (unchanged factory copy)
from v3n_common import NEW_FAMILIES, TARGET_PER_FAMILY  # noqa: E402
from strata_v3n import CHIRAL_FAMILIES, strata_of, stratum, target_of, water_fill, water_level  # noqa: E402
ALL_FAMILIES = tuple(NEW_FAMILIES) + CHIRAL_FAMILIES
E05_V2 = Path("/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/e05_v2_all_verified.jsonl")

NO_VISUAL_FAMILIES = ("mc_camera_motion",)  # pose-only ground truth; no object referent to check


async def verify_referent_pair(client, second_model: str, frame_jpeg_b64: str, object_label: str,
                               spatial_hint: str, gt_box_1000, argon_level: str, min_ac_iou: float = 0.55):
    """Factory `verify_referent_argon_carbon` with the second model as a parameter (rule unchanged)."""
    if second_model == "gemini-4-carbon":
        res = await client.verify_referent_argon_carbon(
            frame_jpeg_b64=frame_jpeg_b64, object_label=object_label, spatial_hint=spatial_hint,
            gt_box_1000=gt_box_1000, argon_level=argon_level, min_ac_iou=min_ac_iou)
        res["pair"] = "argon+carbon"
        return res
    from gemini_client import NATIVE_BOX_SCHEMA
    from geo_solver import box_iou_1000
    sys_inst = (
        "You are a precision 2D visual grounding verifier for indoor 3D scenes. "
        "Inspect the image carefully. Report present=true ONLY if the target object is clearly visible. "
        "Output tight box_2d as [ymin, xmin, ymax, xmax] on 0-1000 integer coordinates."
    )
    hint_clause = f" ({spatial_hint})" if spatial_hint else ""
    query = f"Target object: '{object_label}'{hint_clause}. Is this target clearly visible and unambiguous in this frame? Return JSON."
    ta = asyncio.ensure_future(client.generate_json(model="gemini-4-argon", prompt_text=query, inline_jpegs_b64=[frame_jpeg_b64],
                             system_instruction=sys_inst, response_schema=NATIVE_BOX_SCHEMA, thinking_level=argon_level))
    tc = asyncio.ensure_future(client.generate_json(model=second_model, prompt_text=query, inline_jpegs_b64=[frame_jpeg_b64],
                             system_instruction=sys_inst, response_schema=NATIVE_BOX_SCHEMA, thinking_level="MEDIUM"))
    # The rule needs BOTH models present+clear; if one model already answers absent/unclear the outcome is a
    # rejection whatever the other says, so do not wait on a model that keeps timing out.
    done, _ = await asyncio.wait({ta, tc}, return_when=asyncio.FIRST_COMPLETED)
    for t in done:
        if t.exception() is None:
            res0, meta0 = t.result()
            if not (bool(res0.get("present")) and bool(res0.get("referent_clear"))):
                other = tc if t is ta else ta
                other.cancel()
                try:
                    await other
                except BaseException:
                    pass
                who = "argon" if t is ta else "second"
                return {"agreed": False, "consensus_source": f"rejected_{who}_absent_or_unclear", "argon_present": None,
                        "carbon_present": None, "argon_box_1000": [0, 0, 0, 0], "carbon_box_1000": [0, 0, 0, 0],
                        "consensus_box_1000": [0, 0, 0, 0], "argon_carbon_iou": 0.0, "gt_iou": None,
                        "visible_count_argon": 0, "visible_count_carbon": 0, "latency_argon_s": meta0["latency_s"],
                        "latency_carbon_s": meta0["latency_s"], "pair": f"argon+{second_model.replace('gemini-4-', '')}",
                        "note": f"{who} model returned absent/unclear; rejection does not depend on the other model"}
    (a_res, a_meta), (c_res, c_meta) = await ta, await tc
    a_pres = bool(a_res.get("present")) and bool(a_res.get("referent_clear"))
    c_pres = bool(c_res.get("present")) and bool(c_res.get("referent_clear"))
    a_box = [max(0, min(1000, int(v))) for v in a_res.get("box_2d", [0, 0, 0, 0])]
    c_box = [max(0, min(1000, int(v))) for v in c_res.get("box_2d", [0, 0, 0, 0])]
    ac_iou = box_iou_1000(a_box, c_box) if (a_pres and c_pres) else 0.0
    multi_vis = int(a_res.get("visible_count", 1)) > 1 or int(c_res.get("visible_count", 1)) > 1
    a_gt = box_iou_1000(a_box, gt_box_1000) if (gt_box_1000 and a_pres) else 0.0
    c_gt = box_iou_1000(c_box, gt_box_1000) if (gt_box_1000 and c_pres) else 0.0
    src = "rejected"
    if a_pres and c_pres and ac_iou >= min_ac_iou:
        box, agreed, src = [int(round((a_box[i] + c_box[i]) / 2.0)) for i in range(4)], True, "argon_second_avg"
    elif a_pres and c_pres and multi_vis and gt_box_1000:
        a_ok, c_ok = a_gt >= 0.55, c_gt >= 0.55
        if a_ok and not c_ok:
            box, agreed, src = list(a_box), True, "argon_gt_selected"
        elif c_ok and not a_ok:
            box, agreed, src = list(c_box), True, "second_gt_selected"
        elif a_ok and c_ok and abs(a_gt - c_gt) >= 0.05:
            box, agreed = (list(a_box), True) if a_gt > c_gt else (list(c_box), True)
            src = "argon_gt_selected" if a_gt > c_gt else "second_gt_selected"
        else:
            box, agreed, src = [0, 0, 0, 0], False, "rejected_ambiguous_multi"
    else:
        box, agreed = [0, 0, 0, 0], False
    gt_iou = box_iou_1000(box, gt_box_1000) if (gt_box_1000 and agreed) else None
    return {"agreed": agreed, "consensus_source": src, "argon_present": a_pres, "carbon_present": c_pres,
            "argon_box_1000": a_box, "carbon_box_1000": c_box, "consensus_box_1000": box,
            "argon_carbon_iou": round(ac_iou, 4), "gt_iou": round(gt_iou, 4) if gt_iou is not None else None,
            "visible_count_argon": int(a_res.get("visible_count", 0)),
            "visible_count_carbon": int(c_res.get("visible_count", 0)),
            "latency_argon_s": a_meta["latency_s"], "latency_carbon_s": c_meta["latency_s"],
            "pair": f"argon+{second_model.replace('gemini-4-', '')}",
            "note": "carbon_* fields hold the second model's output"}



def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class Limiter:
    def __init__(self, limit: int) -> None:
        self.limit = max(1, int(limit))
        self.active = 0
        self.cond = asyncio.Condition()

    async def acquire(self) -> None:
        async with self.cond:
            while self.active >= self.limit:
                await self.cond.wait()
            self.active += 1

    async def release(self) -> None:
        async with self.cond:
            self.active -= 1
            self.cond.notify_all()

    async def set_limit(self, n: int) -> None:
        async with self.cond:
            self.limit = max(1, int(n))
            self.cond.notify_all()


async def run(args: argparse.Namespace) -> int:
    run_dir: Path = args.run_dir
    run_dir.mkdir(parents=True, exist_ok=True)
    status_path = run_dir / "status.txt"
    dec_path = run_dir / "decisions.jsonl"
    vis_path = run_dir / "vis_results.jsonl"
    ctl_path = run_dir / "control.json"
    if not ctl_path.exists():
        ctl_path.write_text(json.dumps({"max_workers": args.workers, "pause": False}) + "\n")

    def status(line: str) -> None:
        with status_path.open("a", encoding="utf-8") as fh:
            fh.write(f"{now_iso()} {line}\n")

    # ---- load candidates and prior state (resume) ----
    cands: Dict[str, List[Dict[str, Any]]] = {}
    for fam in ALL_FAMILIES:
        src = args.chiral_cands_dir if fam in CHIRAL_FAMILIES else args.cands_dir
        rows = [json.loads(l) for l in (src / f"cands_{fam}.jsonl").read_text().splitlines() if l.strip()]
        rows.sort(key=lambda r: r["row_hash"])
        cands[fam] = rows
    # kept E05 v2 chiral rows outside dev_twins scenes and siblings: pre-verified pool members (taken first)
    dt = sorted({ln.split("#", 1)[0].strip() for ln in args.dev_twins.read_text().splitlines()} - {""})
    k1 = json.loads(Path("/scratch/jjyeung/orch_n30/k1_ops3/work/manifest_v2/a40fbc19.json").read_bytes())
    room_of = {c["canonical"]: c["room"].replace("::", "/") for c in k1["captures"]}
    dt_rooms = {room_of[s_] for s_ in dt if s_ in room_of}
    kept_n: Dict[str, Counter] = {f: Counter() for f in CHIRAL_FAMILIES}
    for l in E05_V2.read_text().splitlines():
        if not l.strip():
            continue
        r = json.loads(l)
        if r["task_family"] in CHIRAL_FAMILIES:
            c = r["canonical_scene"]
            if c in dt or room_of.get(c, "").replace("::", "/") in dt_rooms:
                continue
            kept_n[r["task_family"]][stratum(r["task_family"], r)] += 1
    by_stratum: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
    for fam in ALL_FAMILIES:
        by_stratum[fam] = {s_: [] for s_ in strata_of(fam)}
        for r in cands[fam]:
            by_stratum[fam].setdefault(stratum(fam, r), []).append(r)
    decisions: Dict[str, Dict[str, Any]] = {}
    if dec_path.exists():
        for l in dec_path.read_text().splitlines():
            if l.strip():
                d = json.loads(l)
                decisions[d["row_id"]] = d
    vis_cache: Dict[str, Dict[str, Any]] = {}
    if vis_path.exists():
        for l in vis_path.read_text().splitlines():
            if l.strip():
                d = json.loads(l)
                vis_cache[d["key"]] = d["res"]
    status(f"START pid={os.getpid()} resumed_decisions={len(decisions)} resumed_vis={len(vis_cache)} "
           f"pools={ {f: len(v) for f, v in cands.items()} } kept_chiral={ {f: dict(v) for f, v in kept_n.items()} } workers={args.workers} second_model={args.second_model}")

    dec_fh = dec_path.open("a", encoding="utf-8")
    vis_fh = vis_path.open("a", encoding="utf-8")
    inflight_vis: Dict[str, asyncio.Future] = {}
    frame_cache: Dict[str, str] = {}
    counters: Counter = Counter()
    inflight_rows: Dict[str, int] = defaultdict(int)
    retry_q: asyncio.Queue = asyncio.Queue()
    limiter = Limiter(args.workers)

    inflight_strat: Dict[Tuple[str, str], int] = defaultdict(int)
    state_cache: Dict[str, Any] = {"t": 0.0, "val": None}

    def strat_state(fam: str) -> Dict[str, Dict[str, Any]]:
        """Per stratum: prefix passes (kept first), all passes, undecided, optimistic n, required quota, done."""
        st: Dict[str, Dict[str, Any]] = {}
        for s_, rows in by_stratum[fam].items():
            k = kept_n[fam][s_] if fam in CHIRAL_FAMILIES else 0
            prefix, passes, undec, prefix_open = k, k, 0, True
            for r in rows:
                d = decisions.get(r["row_id"])
                if d is None:
                    undec += 1
                    prefix_open = False
                elif d["verdict"] == "pass":
                    passes += 1
                    if prefix_open:
                        prefix += 1
            st[s_] = {"prefix": prefix, "passes": passes, "undecided": undec,
                      "n_eff": passes if undec == 0 else prefix}
        # Same rule as draw_v3n: water-fill on n_eff (all passes if fully decided, else the decided prefix);
        # an undecided stratum is done once its prefix exceeds q (so it can also take the extra row).
        order = list(by_stratum[fam].keys())
        n_eff = [st[s_]["n_eff"] for s_ in order]
        T = target_of(fam)
        if sum(n_eff) <= T:
            q = None
        else:
            q = water_level(n_eff, T)
        for s_ in order:
            v = st[s_]
            v["required"] = (T if q is None else q + 1)
            v["done"] = v["undecided"] == 0 or (q is not None and v["prefix"] >= q + 1)
        return st

    def all_states() -> Dict[str, Dict[str, Dict[str, Any]]]:
        if state_cache["val"] is None or time.monotonic() - state_cache["t"] > 0.5:
            state_cache["val"] = {f: strat_state(f) for f in ALL_FAMILIES}
            state_cache["t"] = time.monotonic()
        return state_cache["val"]

    def record_decision(row: Dict[str, Any], verdict: str, reason: str, audit: Dict[str, Any]) -> None:
        d = {"row_id": row["row_id"], "family": row["task_family"], "verdict": verdict, "reason": reason,
             "audit": audit, "t": now_iso()}
        decisions[row["row_id"]] = d
        dec_fh.write(json.dumps(d) + "\n")
        dec_fh.flush()
        counters[f"{row['task_family']}:{verdict}"] += 1

    async with GeminiInlineClient(concurrency=max(64, args.workers * 2 + 8), request_timeout_s=args.timeout,
                                  caller_tag="e05_v3n") as client:

        async def check_referent(canon: str, ref: Dict[str, Any]) -> Dict[str, Any]:
            key = f"{canon}|{ref['instance_id']}|{ref['best_frame']}"
            if key in vis_cache:
                return vis_cache[key]
            if key in inflight_vis:
                return await asyncio.shield(inflight_vis[key])
            fut = asyncio.get_running_loop().create_future()
            inflight_vis[key] = fut
            try:
                await limiter.acquire()
                try:
                    p = ref["png_path"]
                    if p not in frame_cache:
                        frame_cache[p] = encode_frame_jpeg_b64(p)[0]
                    hint = ""
                    if ref.get("multi_cat"):
                        b = ref["gt_box_1000"]
                        yc, xc = 0.5 * (b[0] + b[2]), 0.5 * (b[1] + b[3])
                        v = "upper" if yc < 380 else ("lower" if yc > 620 else "middle")
                        h = "left" if xc < 380 else ("right" if xc > 620 else "center")
                        hint = f"located toward the {v}-{h} region of this view"
                    try:
                        res = await verify_referent_pair(
                            client, args.second_model, frame_cache[p], ref["label"], hint, ref["gt_box_1000"],
                            args.argon_level,
                        )
                    except Exception:
                        if args.second_model == "gemini-4-carbon":
                            raise
                        counters["second_model_fallback_to_carbon"] += 1
                        res = await verify_referent_pair(
                            client, "gemini-4-carbon", frame_cache[p], ref["label"], hint, ref["gt_box_1000"],
                            args.argon_level,
                        )
                finally:
                    await limiter.release()
                vis_cache[key] = res
                vis_fh.write(json.dumps({"key": key, "res": res}) + "\n")
                vis_fh.flush()
                counters["vis_checks"] += 1
                counters["vis_agreed"] += int(bool(res["agreed"]))
                fut.set_result(res)
                return res
            except Exception as exc:
                counters["api_errors"] += 1
                counters[f"api_err:{type(exc).__name__}"] += 1
                if not fut.done():
                    fut.set_exception(exc)
                    fut.exception()
                raise
            finally:
                inflight_vis.pop(key, None)

        async def process(row: Dict[str, Any]) -> None:
            fam = row["task_family"]
            sk = (fam, stratum(fam, row))
            inflight_rows[fam] += 1
            inflight_strat[sk] += 1
            try:
                if fam in NO_VISUAL_FAMILIES:
                    record_decision(row, "pass", "pose_only_gt_no_referent",
                                    {"visual_consensus": "not_applicable_pose_only_gt"})
                    return
                try:
                    results = await asyncio.gather(*(check_referent(row["canonical_scene"], r) for r in row["referents"]))
                except Exception:
                    await retry_q.put((time.monotonic() + 60.0, row))
                    return
                ious = [float(r["argon_carbon_iou"]) for r in results]
                srcs = [str(r.get("consensus_source")) for r in results]
                gts = [r.get("gt_iou") for r in results]
                audit = {"argon_carbon_ious": ious, "consensus_sources": srcs, "gt_ious": gts,
                         "verifier_pairs": [str(r.get("pair", "argon+carbon")) for r in results],
                         "argon_carbon_mean_iou": round(sum(ious) / max(1, len(ious)), 4),
                         "n_referents": len(results)}
                if all(r["agreed"] for r in results):
                    record_decision(row, "pass", "argon_carbon_agreed_all_referents", audit)
                else:
                    bad = [row["referents"][i]["label"] for i, r in enumerate(results) if not r["agreed"]]
                    record_decision(row, "fail", "argon_carbon_disagreed_or_occluded", {**audit, "failed_labels": bad})
            finally:
                inflight_rows[fam] -= 1
                inflight_strat[sk] -= 1
                state_cache["val"] = None

        tasks: set = set()
        cursor = {(fam, s_): 0 for fam in ALL_FAMILIES for s_ in by_stratum[fam]}
        last_status = 0.0
        last_ctl = 0.0
        last_429 = client.telemetry.http_429
        last_429_t = time.monotonic()
        last_ramp = time.monotonic()
        tok_hist: List[Tuple[float, int]] = [(time.monotonic(), client.telemetry.prompt_tokens)]
        max_workers = args.workers
        paused = False
        t_start = time.monotonic()

        while True:
            now = time.monotonic()
            # control file (manual step-down / pause)
            if now - last_ctl > 10.0:
                last_ctl = now
                try:
                    ctl = json.loads(ctl_path.read_text())
                    mw = int(ctl.get("max_workers", max_workers))
                    paused = bool(ctl.get("pause", False))
                    if mw != max_workers:
                        status(f"CONTROL max_workers {max_workers} -> {mw}")
                        max_workers = mw
                        await limiter.set_limit(max_workers)
                except Exception as exc:
                    status(f"CONTROL read error {exc!r}")
            # 429: halve at once
            h429 = client.telemetry.http_429
            if h429 > last_429:
                new = max(2, limiter.limit // 2)
                status(f"HTTP429 +{h429 - last_429} -> workers {limiter.limit} -> {new}")
                await limiter.set_limit(new)
                last_429 = h429
                last_429_t = now
                last_ramp = now
            elif now - last_429_t > 600 and now - last_ramp > 600 and limiter.limit < max_workers:
                new = min(max_workers, int(math.ceil(limiter.limit * 1.25)))
                status(f"RAMP workers {limiter.limit} -> {new} (no 429 for 10 min)")
                await limiter.set_limit(new)
                last_ramp = now
            if limiter.limit > max_workers:
                await limiter.set_limit(max_workers)
            # token rate cap (input tokens over the last 60 s)
            tok_hist.append((now, client.telemetry.prompt_tokens))
            while len(tok_hist) > 2 and tok_hist[1][0] < now - 60.0:
                tok_hist.pop(0)
            dt = max(1.0, now - tok_hist[0][0])
            tok_per_min = (tok_hist[-1][1] - tok_hist[0][1]) * 60.0 / dt
            if tok_per_min > args.max_tok_per_min and limiter.limit > 2:
                new = max(2, int(limiter.limit * 0.75))
                status(f"TOKCAP {tok_per_min:.0f}/min -> workers {limiter.limit} -> {new}")
                await limiter.set_limit(new)
                tok_hist = [(now, client.telemetry.prompt_tokens)]

            # dispatch: per stratum, hash order, until the water-filling quota has a decided prefix
            all_done = True
            states = all_states()
            for fam in ALL_FAMILIES:
                for s_, stt in states[fam].items():
                    if stt["done"]:
                        continue
                    all_done = False
                    rows = by_stratum[fam][s_]
                    key = (fam, s_)
                    while (not paused and cursor[key] < len(rows) and inflight_rows[fam] < args.per_family_inflight
                           and stt["prefix"] + inflight_strat[key] < stt["required"] + args.overshoot):
                        row = rows[cursor[key]]
                        cursor[key] += 1
                        if row["row_id"] in decisions:
                            continue
                        t = asyncio.create_task(process(row))
                        tasks.add(t)
                        t.add_done_callback(tasks.discard)
                        break
            # retries whose delay elapsed
            pending_retry = []
            while not retry_q.empty():
                due, row = retry_q.get_nowait()
                if due <= now and not paused:
                    counters["retries"] += 1
                    t = asyncio.create_task(process(row))
                    tasks.add(t)
                    t.add_done_callback(tasks.discard)
                else:
                    pending_retry.append((due, row))
            for item in pending_retry:
                retry_q.put_nowait(item)

            if now - last_status >= 60.0 or (all_done and not tasks):
                last_status = now
                parts = []
                states = all_states()
                for fam in ALL_FAMILIES:
                    st = states[fam]
                    got = sum(min(v["prefix"], v["required"]) for v in st.values())
                    ndone = sum(1 for v in st.values() if v["done"])
                    parts.append(f"{fam}={got}/{target_of(fam)} strata_done={ndone}/{len(st)} fail={counters[fam + ':fail']} infl={inflight_rows[fam]}")
                tel = client.telemetry
                status("PROGRESS " + " | ".join(parts) +
                       f" || vis={counters['vis_checks']} agreed={counters['vis_agreed']} workers={limiter.limit}"
                       f" active={limiter.active} api_err={counters['api_errors']} http429={tel.http_429}"
                       f" http503={tel.http_503} timeouts={tel.timeouts} retries={counters['retries']}"
                       f" retry_q={retry_q.qsize()} in_tok_per_min={tok_per_min:.0f} in_tok_total={tel.prompt_tokens}"
                       f" out_tok_total={tel.output_tokens + tel.thought_tokens} calls_ok={tel.calls_ok}"
                       f" elapsed_min={(now - t_start) / 60:.1f}")
            if all_done and not tasks and retry_q.empty():
                break
            await asyncio.sleep(0.05 if tasks else 0.5)

        summary = {"telemetry": client.telemetry.summary(time.monotonic() - t_start), "counters": dict(counters),
                   "strata": all_states()}
    dec_fh.close()
    vis_fh.close()
    (run_dir / "verify_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    status(f"SUMMARY in_tok_total={summary['telemetry']['prompt_tokens']} calls_ok={summary['telemetry']['calls_ok']}")
    status("E05_V3N_VERIFY_DONE")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cands-dir", type=Path, required=True)
    ap.add_argument("--run-dir", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=24, help="max concurrent referent checks (2 API calls each)")
    ap.add_argument("--per-family-inflight", type=int, default=24)
    ap.add_argument("--chiral-cands-dir", type=Path, required=True)
    ap.add_argument("--dev-twins", type=Path, required=True)
    ap.add_argument("--overshoot", type=int, default=48)
    ap.add_argument("--argon-level", default="MEDIUM")
    ap.add_argument("--second-model", default="gemini-4-carbon", help="second consensus model (Carbon in E05 v2)")
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--max-tok-per-min", type=float, default=900_000.0)
    args = ap.parse_args()
    try:
        return asyncio.run(run(args))
    except Exception as exc:
        with (args.run_dir / "status.txt").open("a", encoding="utf-8") as fh:
            fh.write(f"{now_iso()} FATAL {type(exc).__name__}: {str(exc)[:300]}\n")
            fh.write(f"{now_iso()} E05_V3N_FAILED\n")
        raise


if __name__ == "__main__":
    sys.exit(main())
