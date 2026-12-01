#!/bin/bash
# PREPARED readout for the confirmation job (submit_confirm_b0_plus_2pass.sh); run on trinity-2-18 after the job ends.
# Pairs, with the existing fail-closed compare.py: banked vs pass 1, banked vs pass 2, pass 1 vs pass 2 (run-to-run
# variation in the rebuilt environment), smoke 178271 vs each pass (286 shared episodes, --allow-partial).
set -uo pipefail
cd /scratch/jjyeung/orch_home_distill/bluesky_20261128
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
C=logs/libero_env_parity/compare.py L=logs/libero_env_parity/debug_env_shift/confirm_2pass
BANK=zp_work/libero_eps/B0_spd5_s0_s17_k10/eval SMOKE=logs/libero_env_parity/smoke/results/eval
mkdir -p $L/dl $L/view_p1 $L/view_p2
timeout 600 $G storage cp -r gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/debug_env_shift/confirm_b0_plus_2pass/eval $L/dl/
ln -sfn "$PWD/$L/dl/eval/step_10000_plus" $L/view_p1/step_10000_plus
ln -sfn "$PWD/$L/dl/eval/step_10000_plus_r2" $L/view_p2/step_10000_plus
run() { echo "===== $3 vs $4"; $PY -B $C "$1" "$2" --cells plus_camera --a-label "$3" --b-label "$4" --list-flips --json $L/$3_vs_$4.json ${5:-} | tee $L/$3_vs_$4.txt | head -25; }
run $BANK $L/view_p1 banked pass1
run $BANK $L/view_p2 banked pass2
run $L/view_p1 $L/view_p2 pass1 pass2
run $SMOKE $L/view_p1 smoke pass1 --allow-partial
run $SMOKE $L/view_p2 smoke pass2 --allow-partial
# Decision rule (written 2026-12-01 before the run):
#  - Rebuilt environment reproduces banked B0: banked-vs-pass McNemar p > 0.05 with roughly symmetric flips in both passes,
#    and pass1-vs-pass2 discordance of the same order as banked-vs-pass discordance (the smoke gap was a draw of
#    run-to-run variation).
#  - Systematic policy-side deficit: both passes significantly below banked (p < 0.05, flips skewed to success->failure)
#    while pass1 vs pass2 is symmetric. Then compare new models only against B0/B1 re-run in the rebuilt environment
#    (held jobs 178265/178266), not against the banked numbers, and pursue GPU-side numerics (server.log autotune lines).
#  - pass1 identical to pass2 (0 flips): the policy is deterministic per environment; any banked gap is a fixed numerics
#    difference between the banked GPU/software stack and today's.
