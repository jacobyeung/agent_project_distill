#!/bin/bash
L=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/e05_v3n
scp -q trinity-2-28:/scratch/jjyeung/orch_home_distill/e05_v3n/run1/status.txt $L/status_run1.txt; scp -q trinity-2-28:/scratch/jjyeung/orch_home_distill/e05_v3n/run2/status.txt $L/status.txt
TZ=America/New_York date +%H:%M:%S
tail -1 $L/status.txt | grep -o "^[0-9T:-]*\|count_natural=[0-9/]* dec=[0-9/]*\|object_size_natural=[0-9/]* dec=[0-9/]*\|mc_rel_direction=[0-9]*\|mc_rel_distance=[0-9]*\|mc_appearance_order=[0-9]*\|mc_relative_size=[0-9]*\|vis=.*" | tr "\n" " "; echo
ls -1 /data2/jjyeung/agent_project_data/distillation_orchestrator_20260918/ | grep '^INBOX_TO_DISTILL_ORCH_2026120' | head
