J=178011; LOGF=/tmp/a15_s3_eval7_${J}/logs/shard0.log
date -u +%FT%TZ; squeue -j $J -h -o '%T|%M|%N|%S'
timeout 40 srun --jobid=$J --overlap -n1 -c1 --mem=1G bash -c "ls /tmp/a15_s3_eval7_${J}/logs/ 2>&1 | tr '\n' ' '; echo; echo DONE=\$(grep -c 'Setting .pad_token_id' $LOGF 2>/dev/null); grep -v 'Setting .pad_token_id' $LOGF 2>/dev/null | cut -c1-200 | tail -n 4; nvidia-smi --query-gpu=index,utilization.gpu,memory.used --format=csv,noheader 2>&1 | head -2" 2>&1 | tail -n 12
