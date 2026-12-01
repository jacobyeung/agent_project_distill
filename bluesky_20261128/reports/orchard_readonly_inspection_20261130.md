# Orchard read-only inspection, 2026-11-30 (lane orchard_readonly_inspection_1130)

Runner: subagent of distill_orch on trinity-2-18. Four `timeout 120 ssh orchard 'bash -s' < bN.sh` batches (20:57Z, 20:58Z, 20:59Z, 21:00Z), all rc=0. Nothing on Orchard was written, submitted, cancelled or restored. Batch scripts and raw outputs: `/tmp/claude-25409/-scratch-jjyeung-orch-home-distill/47aee94e-413e-4d1a-b57c-6a87c737d646/scratchpad/b{1,2,3,4}.{sh,out}` (scratchpad, not durable; the trimmed outputs below are the record).
Orchard clock is EST (UTC-5); `sacct` and `stat` times below are EST unless marked Z.
Tags: [V] verified by command output, [I] inferred.

## 1. Is it still happening? No.

| Snapshot | UTC | `/project/community` used | inodes used | `$P` entries | `$P` mtime |
|---|---|---|---|---|---|
| S1 (batch 1) | 20:57:12Z | 2.6T of 10T (26%) | 6,787,250 | 0 | 10:21:09.70 EST |
| S2 (batch 2) | 20:58:21Z | 2.6T (26%) | 6,790,030 | 0 | same |
| S3 (batch 3) | 20:59:12Z | 2,729,763,143,680 B (25%) | 6,791,941 | 0 | same |
| S4 (batch 4) | 21:00:42Z | 2,730,410,115,072 B (25%) | 6,796,451 | 0 | same |

- [V] S1 to S4 (3.5 min): used bytes and inodes rise (+9,201 inodes, +0.65 GB in the last 90 s); nothing is net-deleting on the filesystem.
- [V] `$P=/project/community/jjyeung` has been unchanged since 10:21:09 EST (15:21:09Z): inode 1118876150, mode 0700, links 2, atime 2026-08-20 15:33 (same second as other dirs provisioned that day), so the directory itself was emptied, not recreated.
- [V] Filesystem: `10.73.0.66:/nfscommunity`, NFSv3, 10 TB. Only `/usr/bin/quota` exists (no lfs/mmlsquota); `quota -s` prints nothing for this mount.
- [I] At 09:08 EST the brief reported 79% (about 7.9 TB used). It is now 25% (2.73 TB): about 5 TB more were freed after the observed 09:00-09:08 EST window, far more than our directory held. The cleanup covered many users, not only us.

## 2. What survived: nothing under `/project/community/jjyeung`

- [V] `ls -la $P`: only `.` and `..`. Every requested path returns "No such file or directory": `45e92888780e/`, `45e92888780e/envs/`, `okh7/`, `okh7/i_bb09a77d/` (so `m.tar` is gone), `cache/`, `cache/hf/hub/`, `gcloud/`.
- [V] The sweep did not stop part-way. Every name in the inventory (`45e92888780e`, `cache`, `gcloud`, `nav_v3_launch`, `newbench_dyn4d`, `okh7`, `orch_qwen_stage`, `spatial_v2_launch`, `spv2_dyn4d_s0/s1`) is gone, including names alphabetically after `nav_v3_launch`, which the 14:09Z note saw vanish last at 09:08 EST.
- [I] The last removal in `$P` happened at 10:21:09 EST (15:21:09Z), 73 min after the observed window. Either the 09:00 pass kept running through the large late-alphabet entries (`okh7` held m544 at tens of GB, `orch_qwen_stage` 19 GB) or a second pass ran around 10:20 EST.
- [V] Dangling links in home: `~/okit/j -> /project/community/jjyeung/okh7/j`, `~/okit/r -> .../okh7/r`.

## 3. Could it be ours? No evidence that it was.

- [V] `crontab -l`: "no crontab for jjyeung". `scrontab -l`: "scrontab is disabled on this cluster".
- [V] Login-node processes of jjyeung (15:57 EST): only `systemd --user` (since Nov 27) and six `sshd: jjyeung@notty` sessions, five opened at ~90 s intervals 15:49-15:55 EST (20:49-20:55Z) with no child commands, plus this lane's own session. No rm/find/rsync process.
- [V] `squeue -u jjyeung`: only 174491 `lv_pre0` and 174492 `lv_pre1` (preempt, PD, Priority). Not touched.
- [V] `sacct -u jjyeung -S 2026-11-30T00:00` (EST): 177539 n1_2500 23:32-03:08; 177637 evsm 03:16-03:28; 177638 n0_ev600 03:36-04:23; 177644 n1_ev600 04:30-05:17; 177653 n0v4 FAILED 05:35:59-08:27:43 EST (13:27:43Z) on orchard-community node; 177683 n1v4 FAILED 09:04:56-09:04:57 EST (14:04:56-57Z) on orchard-community-0. No job of ours was alive 08:27:43-09:04:56 EST (13:27:43-14:04:56Z), i.e. when the deletion started (09:00 EST), nor 10:10-10:30 EST. 177683 started 5 min into the deletion and lived 1 s; its failure is a consequence.
- [V] `~/.bash_history` (343 B, last written 2026-11-04): one hit, `rm /scratch/jjyeung/finals_2nd/f17.tar ... f12.tar` (Orchard /scratch, not /project).
- [V] `ls -lat ~`: newest entry `.wtest_nav` (0 B, 2026-11-29 10:31 EST); no script changed on 11-30.
- [V] Local launcher copies `work_nav_e2e_vla/orchard_train_nav_vla.sh` and `orchard_nav_s2_launch.sh` contain no rm, `-delete`, `--delete`, shred, truncate, rmtree or unlink. [I] The v4 launcher that 177683 ran (on GCS) was not inspected.
- [V] `last -n 20 jjyeung`: wtmp begins 11-17; our last interactive logins were 11-21/11-22 (tmux). Agent ssh is notty and not in wtmp.

## 4. Could it be the admins or a policy? Most likely.

- [V] `/project/community/utils` (owner `cloud-tbaisley`, group `admins`, mode `drwxrwxr--`) lists: `clean_cronjob.sh`, `cleanup.py`, `community_cleanup/`, `deleted_logs/`, `filelists/`, `flame_exceptions/`, `mail/`, `mail_cronjob.sh`, `root_cronjob.sh`, `.venv/`. Contents are unreadable to us (no x bit), so the policy text was not read.
- [V] `getent group admins`: dvosler, dgriffi2, cloud-ec3f, cloud-solomon1, cloud-cg2v, cloud-wcw, cloud-lmarceli, cloud-tbaisley, cloudgpufs-svc.
- [V] `/etc/motd` is only the ASCII logo; no `/etc/motd.d`; `/etc/profile.d` has no community/purge/quota script; no local mail spool; no README/NOTICE/policy file at the top of `/project/community`; the only Slurm reservation is a 12-02 maintenance on orchard-flame-24.
- [V] Top-level mtimes (EST): `/project/flame` 10:20:05.379, `/project/community` 10:20:07.0108, `jianjinx` 10:20:07.0111 (links 2, empty), `jjyeung` 10:21:09.70. `jianjinx` sorts immediately before `jjyeung`. Other same-second pairs of user dirs: `bpayang`/`egun` 07:06:02, `ngng`/`oogoke` 10:59:34, `yifanhe2`/`yilongch` 15:54:17-18.
- [V] About 150 of 180 user dirs now have link count 2 (no subdirectories); some still hold subdirectories (`jongikp` 19, `zixis` 12, `aanis` 9, `sbandred` 9).
- [V] Filesystem state: `/project/community` was full (100% at 09:00 EST per the brief), `/project/flame` is 100% full now (30 TB, 485 MB free), `/home` 99% (60 GB free of 5 TB).
- [I] Reading: an admin cleanup (`clean_cronjob.sh` / `cleanup.py`, building `filelists/` and writing `deleted_logs/`) ran on the full community filesystem. Alphabetical removal inside our dir fits a sorted file list or a shell glob; the 10:20 EST top-level touch on both `/project/flame` and `/project/community` within 2 s fits one admin script acting on both trees. It was selective across users (some dirs keep subdirectories), so it targets some criterion (size, age, or membership, e.g. `flame_exceptions`) that we could not read. Confidence about 75-80%. Not determined: the criterion, whether the cron repeats (and when), and whether `deleted_logs/` names our files.

## 5. Other Orchard locations

- [V] `/home/jjyeung` (`10.16.0.2:/exports/homedir`, NFSv4) is intact: `okit/` (12 subdirs, `np226.tar`, scripts), `a15o/`, `lv_slot_1122_overflow/`, `vla_libero_kit.tar` (1.48 MB), `vla_libero_cl.tar`, `vll_*.tar`, `.cache`, `.conda`, `.mamba`, `.triton`, `.gsutil`. The `quota` RPC is unreachable ("Cannot connect to RPC quota service"); earlier notes record a per-user quota around 25 GB that was exceeded on 11-15 and 11-22.
- [V] `~/.config/gcloud` is intact: `credentials.db` (11-04), `access_tokens.db` (11-16), `active_config`, `configurations/`, `default_configs.db`, `gce` (11-29), `logs/`. [I] It can stand in for the lost `$P/gcloud/` (point `CLOUDSDK_CONFIG` at it or copy it); the account in it was not read.
- [V] The inventory names no other Orchard scratch besides per-job `/tmp`.

## Restore assessment

- [I] Restoring into `/project/community/jjyeung` is not safe until the admins say what `clean_cronjob.sh` removes and when: the same job would likely wipe a restore again, and the restore kit's `ORCH_ROOT` default points there.
- [I] `/home` is too small (99% full, ~25 GB per-user quota) for envs plus Qwen; `/project/flame` is full and not ours.
- [I] Safest now: the inventory's Option B (GCS-self-contained). Build `e_sv`, `e_lb`, Qwen and LIBERO in a job's `/tmp`, pack them to `gs://cmu-gpucloud-jjyeung/orchard_runtime/`, and stage them into `/tmp` per job, with gcloud auth from `~/.config/gcloud`. Ask the Orchard admins (group `admins`; `utils` owner `cloud-tbaisley`) for the cleanup policy, and whether `deleted_logs/` or a filesystem snapshot can recover `okh7/i_bb09a77d/m.tar`.

## Surprises

- [V] Our dir is completely empty, not partly swept, and its last change came 73 min after the observed window.
- [V] About 5 TB more were freed on `/project/community` after 09:08 EST (79% to 25%).
- [V] Jobs 174491/174492 (`lv_pre0`, `lv_pre1`) run under user jjyeung, so "not ours" means another project lane of the same account.
- [V] Five idle `sshd: jjyeung@notty` sessions opened at ~90 s intervals 20:49-20:55Z, before this lane connected: another agent is polling Orchard or leaking ssh masters.
