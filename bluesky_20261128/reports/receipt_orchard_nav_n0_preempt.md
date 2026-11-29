# Receipt: Orchard `preempt` Stage-4b `R2R-CE` `N0` (`B0` FSDP2)

- **Verdict:** STOPPED. Smoke `177070` has been pending more than 15 min with no node starting. I left it queued. The full 2,500-step run was not submitted.
- **Lane:** `spatial_v2_v11/orchard_nav_n0_preempt`. Time: `2026-11-29T14:12Z` (06:12 PST).

## Queue state
- **Smoke `177070`** (`a15_cot_apnav0s`, `preempt`/`preempt_qos`, `gres/gpu:4`, `--time=01:00:00`, submitted 13:52Z): `PENDING (Priority)`. Slurm estimates the start at **`2026-11-30T04:51Z`** (20:51 PST Nov 29), about 14.6 h from now.
- **Why it waits:** 29 of the 37 `preempt` nodes are fully allocated, and the other 8 (`mix`/`mix-`) already have all 8 GPUs allocated. 468 jobs are pending on `preempt`, 360 of them with higher priority than ours (ours: 1300; `haozeh`/`xingyuad` 8-GPU jobs are ahead).
- **Hardware:** every `preempt` node reports untyped `gres/gpu=8`. Orchard community and flame nodes are the H100 80 GB pool that earlier smokes ran on, so `--gres=gpu:4` needs no type qualifier.
- **Preemption risk:** the partition sets `PreemptMode=REQUEUE`, but the launcher has `--no-requeue`. If the job is preempted it ends and needs a manual resubmit.
- `174491`/`174492` (`lv_pre0`/`lv_pre1`) and all `advanced` jobs were left alone.

## Launch fix I made
- `sbatch --export=ALL,EXCLUDE_SCENES=a,b,c` splits on commas, so the job would have excluded only `1LXtFkjw3qL`. I cancelled my own pending `177069` before it started and resubmitted it as `177070`. For `177070` I set `SHARDING` and `EXCLUDE_SCENES` in the shell and passed `--export=ALL`. The job carries all 5 excluded scenes.
- Staged inputs verified on GCS: `spatial_v2_code_v11.tar.zst` (408,127 B, 13:36:44Z) and `nav_e2e_code_v3_fsdp2.tar.zst` (90,680 B). Launcher SHA-256 `f9544b5c…84e2` matches.

## Smoke criteria (none reached; the job never started)
72/72 FP32 GDN, 5 scenes excluded, finite loss over 20 steps, <72 GiB/rank, cold-reload parity <1e-6, GCS upload: all N/A.

## Resubmit recipe (full run, once the smoke passes)
```bash
cd /project/community/jjyeung/nav_v3_launch
export SHARDING=fsdp2 EXCLUDE_SCENES=1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F
sbatch -J a15_cot_apnav01 -p preempt --qos=preempt_qos \
  -o logs/a15_cot_apnav01_%j.out -e logs/a15_cot_apnav01_%j.err \
  --export=ALL orchard_train_nav_vla.sh N0 2500 17
```
- Logs: `/project/community/jjyeung/nav_v3_launch/logs/a15_cot_apnav0s_177070.{out,err}`
- Poll log: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n0_preempt/poll_smoke_pd.log`
- Other options: `scancel 177070` and run on `advanced` once Stage-2 frees it, or leave `177070` queued for the ~04:51Z start.
