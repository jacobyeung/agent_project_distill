# Held 1-GPU jobs on Orchard `advanced` (recipe from lane qa_eval_pack_advanced, 2026-12-02)

**Limit.** `adv_4gpu_qos` allows each user 4 GPUs on one node (`gres/gpu=4,node=1`), 6 running jobs and 12 submitted. A 4-GPU training job uses all 4 GPUs, so 1-GPU jobs released beside it wait as `QOSMaxGRESPerUser`. All of our running `advanced` jobs share one node.

**1. Copy, never edit.** Copy the lane's `general` dry and submit scripts into your own `stage/<lane>/` (see `stage/qa_eval_pack/make_adv.sh`). Change only these four things:
- partition and QOS: `-p general -q general_qos` becomes `-p advanced -q adv_4gpu_qos`;
- job name: add the suffix `_adv` (for example `-J a15_r0_diag_adv`), also in the script's `squeue | grep` line;
- `--hold`: add it at the end of `SBATCH_EXTRA` and of the dry script's `sbatch --test-only` line;
- the arm token: `<arm>` becomes `<arm>_adv`, so `RUN_ID`, `GCS_OUT_URI` and `GCS_LIVE_LOG_URI` get new prefixes. Check that both prefixes are empty (`gcloud_orchard.sh storage ls <prefix>/` prints "matched no objects").

**2. Requests per job.** Keep `--gpus-per-node=1` (it overrides the helper's built-in `--gpus-per-node=4`; adding `--gres=gpu:1` on top would only duplicate it), `-c 16`, `--mem=256G`, the time limit and `--no-requeue`. Four such jobs take 64 of the node's 208 CPUs and 1 TB of its 1.8 TB. Do not raise CPUs above 52 or memory above 450G. The community nodes also run other users' jobs, so four jobs start together only if one node has 4 GPUs, 64 CPUs and 1 TB free at the same moment.

**3. Staging-collision rule.** Each job must stage under a directory named after `${SLURM_JOB_ID}`: the helper uses `/tmp/orch_<jobid>`, the eval launcher uses `/tmp/a15_s3_eval7_<jobid>` and the nav launcher uses `${WORK_ROOT}` with the job id. A fixed `WORK_ROOT=` or any shared `/tmp` path collides, so never set one. Slurm also gives each job a private `/tmp` and a device cgroup: a 1-GPU job sees exactly one GPU, as index 0, so the launcher's `CUDA_VISIBLE_DEVICES=0` is safe. A CPU-only job sees no GPU at all (`nvidia-smi` prints "No devices found"). The private `/tmp` directories all sit on one node-local disk (`/dev/md127`, 5.9 TB), and `df /tmp` reports that shared disk.

**4. Space.** Before submitting, add up what N jobs stage. The R0-dev bundle evaluation stages a 40.3 GiB bundle, the 0.74 GiB `r0_dev_frames.tar` plus its extraction and small code tars, about 42 GiB in all. Its launcher refuses to start below `MIN_FREE_TMP_GIB=300`. If N jobs together stage more than the check demands, write `RELEASE_PAIRS` lines rather than `RELEASE_ALL`. Never set `SKIP_TMP_SPACE_CHECK`. A node whose `/tmp` is 99% full (community-4 last night) fails every job regardless.

**5. Count, dry-run, submit held, verify.** Count our submitted `advanced` jobs and submit only while the count is 10 or less (leave one place free):
```
timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'squeue -u jjyeung -h -p advanced | wc -l'
```
`stage/qa_eval_pack/adv_lib.sh` does all of step 5 in one SSH session per action: `submit_arm` counts and refuses above 10, `dry_arm` runs the self-check, and the `squeue` check follows. The dry run must print `DRYRUN_CHECK PASS <arm>_adv`, its sbatch line must show `-p advanced -q adv_4gpu_qos ... --hold`, and the test-only line must show "to start at". Submit once. Then confirm `squeue -j <id> -h -o '%i %P %j %T %r'` shows `PENDING JobHeldUser`.

**6. Hand over.** Write `EVAL_SUBMITTED <arm> <id>` and one `RELEASE_ALL timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release <id> ...'` line to your status file. Never release, hold or cancel a job yourself: the orchestrator releases jobs when the 4-GPU slot is free. Watch the jobs with a detached poller (one poll a minute; a held job is not terminal), as in `stage/qa_eval_pack/watch.sh`.
