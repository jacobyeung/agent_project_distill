"""nav_v5t parity-bar test: v5.compare_parity on synthetic training/evaluator parity records.

Each case: N frames, `agree` of them with the same move argmax on both sides, every frame at `psnr` dB, stop logits
and remaining distances identical, pose error 0. Prints PASS/FAIL per case and the code's thresholds.
Usage: python -B parity_bar_test.py <code_dir> <tmp_dir>   (prints JSON lines; exit 0 always, the checker decides)
"""
import json
import sys
from pathlib import Path

code_dir, tmp = Path(sys.argv[1]), Path(sys.argv[2])
tmp.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(code_dir))
import nav_v5_onpolicy as v5  # noqa: E402

CASES = [("agree_0.9623_106f", 106, 102, 44.2), ("agree_0.90_100f", 100, 90, 44.0),
         ("agree_0.9195_87f", 87, 80, 44.0), ("agree_0.9200_100f", 100, 92, 44.0),
         ("psnr_37.9_agree_1.0", 106, 106, 37.9), ("psnr_38.0_agree_1.0", 106, 106, 38.0),
         ("defect_0.829_29.9dB", 105, 87, 29.9)]
print(json.dumps({"thresholds": {"move": v5.PARITY_MIN_MOVE_AGREEMENT, "psnr": v5.PARITY_MIN_PSNR_MEDIAN_DB,
                                 "dstop_med": v5.PARITY_MAX_ABS_DSTOP_LOGIT_MEDIAN, "dstop_p90": v5.PARITY_MAX_ABS_DSTOP_LOGIT_P90,
                                 "drem": v5.PARITY_MAX_ABS_DREM_MEDIAN_M, "pos": v5.PARITY_MAX_POS_ERR_M}}))
for name, n, agree, psnr in CASES:
    tr, ev = tmp / f"{name}_train.jsonl", tmp / f"{name}_eval.jsonl"
    with tr.open("w") as ft, ev.open("w") as fe:
        for t in range(n):
            mv = 1 + (t % 3)
            ft.write(json.dumps({"episode_id": "e", "step": t, "stop_logit": 0.0, "move_argmax": mv, "pred_rem_m": 3.0}) + "\n")
            fe.write(json.dumps({"episode_id": "e", "step": t, "stop_prob": 0.5,
                                 "move_argmax": mv if t < agree else 1 + (mv % 3), "pred_rem_m": 3.0,
                                 "pos_err_m": 0.0, "psnr_db": psnr}) + "\n")
    r = v5.compare_parity(tr, ev)
    print(json.dumps({"case": name, "move_agreement": r["move_agreement"], "psnr": r["psnr_median_db"],
                      "pass": r["pass"], "failed": r["failed"]}))
