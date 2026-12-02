# Receipt: `spatial_v2_v11/b1prime_accept_r0dev_and_hi` (B1′ export accepted, B1′-hi queued, B1′ read on R0-dev)

Written 2026-12-02 03:33 EST by lane `spatial_v2_v11/b1prime_r0dev_readout` on `trinity-2-18`. That lane finished step 5 of `briefs/brief_b1prime_accept_r0dev_and_hi.md`; steps 1 to 4 were done by the lane `b1prime_accept_r0dev_and_hi`, and sections 1 and 2 below are taken from its status file and logs. This lane submitted no job and acted on no job.

**Two points first.**
- **v1.2b is NOT sealed.** Its gate verdict is "do not seal" on one habit check (`logs/gate_v2/verdict_v2_1_v12b_c0cb4050/20261202T014741Z/verdict.md` line 186: `OUTCOME: 3 DO NOT SEAL … failed: ['T3 (count_3to4 below)']`), and the user is deciding. Every v1.2b-versus-B1′ number here is a development-set comparison only. No WIN/TIE/LOSS label applies, and none is printed in the tables below.
- **The (arm, protocol) pair is not chosen yet, and no benchmark job may be submitted.** B1′-hi (LR 1e-5) has not exported, and its two R0-dev readings are missing. `COMPARISON_RULE.md` §3.2 chooses among all four readings.

## 1. Acceptance of the B1′ export (job `178638`, LM LR 2e-6)
Sources: `logs/b1prime/accept_status.txt` (line `EXPORT_OK`, 2026-12-01 23:41:14 EST), `logs/b1prime/full_watch_status.txt` (`WATCH_EXIT`), `logs/b1prime/live_178638.log`.

| check | required | observed |
|---|---|---|
| job state | COMPLETED 0:0 | `178638|COMPLETED|0:0|03:42:27` (batch step MaxRSS 164,651,484K) |
| end marker | `B1PRIME_DONE ok=True` | `B1PRIME_DONE ok=True reload_ok=True upload_ok=True mode=full export_sha256=1aaaf5c3…` (log line 319) |
| reload identity | = generator's `2ecaebab…` | `B1PRIME_RELOAD tensors_checked=760 maxdiff=0.0 identity=2ecaebaba084aadf6e3cb18f2a4c8db66629a2128d450462e99639de91e8d95b` (line 310) |
| export tar | sidecar exists, equals log | `B1PRIME_EXPORT_TAR sha256=1aaaf5c3104640d4567a2f818e4a194202295a9c43d4c475111841dd8c92be89 bytes=18819809280`; `b1prime_hf.tar.sha256` under `gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/full_lr2e-6/` equals it |

**Export sha256:** `1aaaf5c3104640d4567a2f818e4a194202295a9c43d4c475111841dd8c92be89`. **Reload identity:** `2ecaebaba084aadf6e3cb18f2a4c8db66629a2128d450462e99639de91e8d95b`, which equals the identity the generator pinned.

**Run.** The run took 03:42:27 elapsed. Phase 1 ran 1,000 steps at LR 2e-6 (warmup 50) and saved `model_fp32.safetensors` (37,639,349,416 bytes, sha256 `2216b02a…`). Phase 2 then ran 1,000 steps at LR 2e-6 (warmup 30). Step time was 8.90 s at step 1, 6.17 s at the end of phase 1 and 8.67 s at the end of phase 2, with 2.13 s per pass over the last 10 steps. Final loss was 0.2195 after phase 1 and 0.1253 after phase 2 (step 1: 3.79). Peak VRAM was 45.27 GiB.

## 2. B1′-hi submission (job `178987`, LM LR 1e-5)
- **Submitted** held on `advanced` at 2026-12-01 23:41:35 EST, with `SubmitLine=sbatch --parsable --job-name=a15_b1p_full --partition=advanced --qos=adv_4gpu_qos --nodes=1 --ntasks=1 --gpus-per-node=4 --cpus-per-task=32 --mem=512G --time=10:00:00 --no-requeue --hold … --export=ALL --wrap …` (`logs/b1prime/hi_submit.txt`). Output prefix: `gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/full_lr1e-5/`.
- **Time limit:** 10:00:00. The basis is the measured `178638` elapsed time of 03:42:27, which leaves a margin of 6:17:33 (the brief requires at least 1:30).
- **Release command:** `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release 178987'`. The orchestrator released it, and it has been running since 01:38:51 EST on `orchard-community-2`.
- **Progress** (`logs/b1prime/hi_watch_status.txt`, watchdog pid 3430295 running `watch/b1prime_hi_watch.sh`): at 03:28:40 EST it was at step 1140/2000 (phase 2, step 140), 1:49:48 elapsed. Phase 1 had saved its checkpoint (37,639,349,416 bytes, sha `ca5fdc6c…`). Loss was 0.327, about 2.06 s per pass. At the measured phase-2 rate of about 7.6 s per step, training ends near 05:17 EST and the export near **05:20 to 05:30 EST**.

## 3. The two R0-dev evaluations (LR 2e-6)
Each job was submitted once, read once and not rerun.

| protocol | job | state (watch) | elapsed | GCS output |
|---|---|---|---|---|
| primary | `178989` | COMPLETED 0:0 | 59:34 | `gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/eval/r0dev_lr2e-6_primary/` |
| secondary | `178993` | COMPLETED 0:0 | 1:22:09 | `gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/eval/r0dev_lr2e-6_secondary/` |

Each prefix holds three objects: `merged_receipt.json`, `merged_tables.md` and `eval7_receipts_b1prime_v1_eval_r0dev_lr2e-6_<protocol>.tar`. `merged_preds.jsonl` is inside the tar. This lane fetched only these small files, into `logs/b1prime/r0dev_readout/<protocol>/`, and unpacked each tar into `…/<protocol>/x/`. The `merged_receipt.json` copy on GCS is byte-identical to the copy inside the tar.

**Checks, from each job's own artifacts** (`merged_receipt.json`, `merged_preds.jsonl`, and the live log `logs/b1prime/r0dev_live_<protocol>_<job>.out`):

| check | primary `178989` | secondary `178993` |
|---|---|---|
| export staged and pinned (`B1P_STAGE_OK`; tar = sidecar = pin) | `1aaaf5c3…92be89` | `1aaaf5c3…92be89` |
| code tar = pin | `b78cf62f…` | `b78cf62f…` |
| `model_identity_sha256` / `hf_baseline_identity_sha256` | `2ecaebab…8d95b` (header and receipt) | `2ecaebab…8d95b` |
| `model_source`, `hf_model_id` | hf_baseline, `B1prime/b1prime_v1_lr2e-6` | same |
| manifest | r0_dev `11b531c8…` n_raw = n_eval = 2169 | same |
| `full_item_set_sha256` | `c281b3d6…` (= the references') | same |
| prediction rows / unique qids | 2169 / 2169 (= references' 2169) | 2169 / 2169 |
| generation | strip, format 0, prefill 0, 32 tok, no stop strings, `ImageOnlyVLProcessor`, 320 px, 16 views, greedy, bf16 | nothink, format 1, prefill 1, 32 tok, stop `</answer>`, same processor and views |
| zero tool | 0 calls, 0 markers | 0 calls, 0 markers |
| error rows | 0 (no `error` field; no Python error in the live logs; the `.err` "error" lines are all Slurm `_cgroup_procs_check` noise) | 0 (same) |
| unparsed | 0 | 48 |
| truncated flag | 2169 (every row hits the 32-token cap; expected, see below) | 0 (4 to 15 new tokens) |
| merged preds sha256 | `43b16067…` | `40f671aa…` |

The primary run's truncation is the behaviour `reports/receipt_b1prime_smoke.md` §1 predicted. The B0 snapshot has no `generation_config.json`, so without stop strings every answer runs to 32 tokens, as in `<answer>2</answer>\n<answer>2</answer>…`. The parser scores the first `<answer>` segment, and no row came out unparsed. The flag is not a failure.

## 4. Read-out (`stage/b1prime/readout_b1p_r0dev.py`, unchanged)
Command (exit 0, empty stderr; output in `logs/b1prime/r0dev_readout/readout_v12b_vs_b1p_lr2e-6.md`):
```
cd /scratch/jjyeung/orch_home_distill/bluesky_20261128
V=logs/gate_v2/verdict_v2_1_v12b_c0cb4050/20261202T014741Z
/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -B -I stage/b1prime/readout_b1p_r0dev.py \
  --ref v1.2b=$V/candidate/x/out/merged_preds.jsonl --ref B0=$V/b0/x/out/merged_preds.jsonl --ref v1.1=$V/v11/x/out/merged_preds.jsonl \
  --b1p B1p_primary=logs/b1prime/r0dev_readout/primary/x/out/merged_preds.jsonl \
  --b1p B1p_secondary=logs/b1prime/r0dev_readout/secondary/x/out/merged_preds.jsonl --paired-against v1.2b
```
**References reproduce.** The script gives v1.2b 50.55/49.53, B0 44.08/44.39 and v1.1 43.20/44.71, each equal to the gate verdict's inputs. B1 is not among the verdict's files. A supplementary run that adds B1's R0-dev predictions from `logs/r0dev_refs_readout/b1_{free256,prefill32}/x/out/merged_preds.jsonl` reproduces B1 free-form 50.35/50.47 and B1 prefill 49.84/49.87 (`reports/receipt_r0dev_refs_readout.md` §2). Outputs: `logs/b1prime/r0dev_readout/supp_readout_paired_vs_{B0,B1_prefill32}.md`. B0's file in the verdict directory is byte-identical to `logs/r0dev_refs_readout/b0_prefill32/`.

### 4.1 Scores (score ×100, n = 2169 in every file)

| reading | protocol | micro | macro | unparsed | truncated |
|---|---|---:|---:|---:|---:|
| B0 | B0 protocol = B1′ secondary | 44.08 | 44.39 | 4 | 0 |
| B1 (free-form 256) | nothink, format instruction, no prefill, 256 tok | 50.35 | 50.47 | 0 | 0 |
| B1 (prefill 32) | = B1′ secondary | 49.84 | 49.87 | 0 | 0 |
| v1.1 | bundle: trained prompt, greedy, 32 tok | 43.20 | 44.71 | 0 | 162 |
| v1.2b (NOT sealed) | bundle: trained prompt, greedy, 32 tok | 50.55 | 49.53 | 0 | 0 |
| **B1′ LR 2e-6, primary** | strip, no format, no prefill, 32 tok | **52.83** | **52.60** | 0 | 2169 |
| **B1′ LR 2e-6, secondary** | nothink, format, prefill, 32 tok | **48.85** | **48.32** | 48 | 0 |

### 4.2 Per family (score ×100)

| family | n | v1.2b | B0 | v1.1 | B1 free | B1 prefill | B1′ primary | B1′ secondary | v1.2b − B1′ prim. | v1.2b − B1′ sec. |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| obj_appearance_order | 246 | 54.07 | 50.00 | 52.44 | 59.35 | 57.72 | 61.38 | 48.78 | −7.32 | +5.28 |
| object_abs_distance | 290 | 39.31 | 34.59 | 35.86 | 38.03 | 38.10 | 38.79 | 38.38 | +0.52 | +0.93 |
| object_counting | 385 | 52.75 | 37.95 | 15.27 | 52.29 | 51.95 | 51.09 | 49.09 | +1.66 | +3.66 |
| object_rel_direction_easy | 192 | 65.62 | 55.73 | 61.46 | 58.33 | 58.85 | 69.79 | 68.23 | −4.17 | −2.60 |
| object_rel_direction_hard | 192 | 40.10 | 30.73 | 43.23 | 37.50 | 36.98 | 41.15 | 39.06 | −1.04 | +1.04 |
| object_rel_direction_medium | 194 | 52.06 | 40.72 | 58.25 | 45.88 | 41.75 | 55.15 | 55.15 | −3.09 | −3.09 |
| object_rel_distance | 279 | 57.71 | 53.05 | 58.78 | 53.41 | 53.41 | 61.29 | 57.35 | −3.58 | +0.36 |
| object_size_estimation | 293 | 50.68 | 50.65 | 46.93 | 53.96 | 54.74 | 52.22 | 45.63 | −1.54 | +5.05 |
| room_size_estimation | 98 | 33.47 | 46.12 | 30.20 | 55.51 | 55.31 | 42.55 | 33.16 | −9.08 | +0.31 |

**Largest gaps.**
- **Primary:** B1′ leads v1.2b most on room size (−9.08), appearance order (−7.32) and easy direction (−4.17). v1.2b leads on only two families: counting (+1.66) and absolute distance (+0.52).
- **Secondary:** v1.2b leads most on appearance order (+5.28), object size (+5.05) and counting (+3.66). B1′ leads on only two families: medium direction (−3.09) and easy direction (−2.60).

### 4.3 Paired statistic (rule §4: macro difference; paired bootstrap 10,000 draws, seed 0, fresh generator per cell; 95% percentile interval). No label applied.

| pair | protocols compared | subset | n | diff (macro) | 95% CI | McNemar (first-only / second-only, p) |
|---|---|---|---:|---:|---|---|
| v1.2b − B1′ primary | trained prompt vs trained prompt, 32 tok (like with like) | all | 2169 | −3.07 | [−5.08, −1.04] | 243 / 295, p = 0.028 |
| v1.2b − B1′ secondary | trained prompt vs B0 protocol (cross-protocol; allowed by §3.2) | all | 2169 | +1.22 | [−0.88, +3.25] | 294 / 257, p = 0.125 |
| v1.2b − B1′ secondary | same | parsed in both | 2121 | +0.03 | [−2.03, +2.11] | 270 / 257, p = 0.60 |
| B0 − B1′ secondary | B0 protocol both (like with like) | all | 2169 | −3.92 | [−6.24, −1.53] | 325 / 437, p = 5.6e−5 |
| B0 − B1′ primary | cross-protocol | all | 2169 | −8.21 | [−10.52, −5.82] | 276 / 477, p = 2.3e−13 |
| B1 prefill − B1′ secondary | B0 protocol both (like with like) | all | 2169 | +1.55 | [−0.84, +3.94] | 387 / 385, p = 0.97 |
| B1 prefill − B1′ primary | cross-protocol | all | 2169 | −2.73 | [−5.11, −0.28] | 340 / 427, p = 0.0019 |

For the B1′ primary reading, "parsed in both" equals "all" (n = 2169).

## 5. Which protocol the references used, and like with like
- **v1.2b and v1.1** were evaluated in bundle mode: each model's own trained prompt, greedy, `max_new_tokens 32` (`bundle_generation` in their `merged_receipt.json`). This is the protocol B1′ primary matches. Rule §2: "Primary: the trained protocol, `HF_THINK_MODE=strip HF_FORMAT_INSTRUCTION=0 HF_PREFILL_ANSWER=0 MAX_NEW_TOKENS=32` (B1′'s training prompt, the new checkpoint's 32-token budget)."
- **B0** was evaluated under the secondary protocol exactly. Its receipt shows `think_mode nothink`, format instruction on, prefill on, 32 tokens and stop `</answer>`. Rule §2: "Secondary, on R0-dev only: B0's protocol exactly (`HF_THINK_MODE=nothink HF_FORMAT_INSTRUCTION=1 HF_PREFILL_ANSWER=1 MAX_NEW_TOKENS=32`)."
- **B1** has two R0-dev readings. The 50.35/50.47 reading used nothink, format instruction, no prefill and 256 tokens, which matches neither B1′ protocol. The 49.84/49.87 prefill-32 reading is exactly the secondary protocol.
- **Like-with-like pairs:** v1.2b with B1′ primary; B0 with B1′ secondary; B1 prefill with B1′ secondary. Section 4.3 marks each pair.
- **What the rule fixes.** The rule does not require the new checkpoint and B1′ to share a protocol. It compares the new checkpoint, in its one protocol, against the single chosen B1′ reading. §3.2: "the (arm, protocol) pair with the highest R0-dev **micro** score is the B1′ reading for every comparison below. A tie is broken in favour of the arm with LR 2e-6 and the primary protocol." §4: "between the new checkpoint and the chosen B1′ reading". The v1.2b − B1′ secondary row is therefore a valid candidate comparison under the rule even though it crosses protocols.
- Of the two readings so far, primary has the higher micro (52.83 against 48.85). The choice waits for B1′-hi.

## 6. Deviations
- **Nothing failed to reproduce.** Both jobs ran as the rule's §2 says, each was read once, and nothing was rerun.
- **B1 reproduction.** The read-out command the brief gave has no B1 file. B1 was reproduced in the supplementary run, which used the same script with two more `--ref` inputs.
- **Primary truncation.** The truncated flag is set on all 2169 primary rows, as the smoke predicted. It is not an infrastructure failure.
- **Secondary unparsed rows.** B1′ secondary leaves 48 rows unparsed (2.2%), against B0's 4 and B1 prefill's 0. These rows score 0 in the official score, and the "parsed in both" rows of section 4.3 show their effect.
- **Label column.** The script prints a dev-label column. This receipt leaves it out, because v1.2b is unsealed and the comparison is development-only.

## 7. What remains before any B1′ benchmark job may run
1. B1′-hi (`178987`) finishes, and its export passes the acceptance checks in section 8, step 2.
2. B1′-hi is read on R0-dev under the primary and secondary protocols, once each.
3. The pair is chosen by rule §3.2 among the four readings (highest micro; on a tie, LR 2e-6 primary), and the choice is stated in that receipt.
4. Only the chosen pair runs on vsi5130, revsi999, vsti450, dsi and egoexo4d_2ab, each once (`scripts_v3_hi/bench_<arm>_<protocol>_{dry,submit}.sh`).
5. **Open item** from `receipt_b1prime_smoke.md` §4: confirm that the `bench` code tar `159e269e…` equals the tar that evaluated the new checkpoint's six benchmarks.
6. **The new checkpoint itself:** v1.2b is not sealed, so the benchmark-side comparison against B1′ needs whichever checkpoint the user rules is the new one.

## 8. When B1′-hi exports (runbook for a fresh lane; no job is submitted before step 9)
Workspace `/scratch/jjyeung/orch_home_distill/bluesky_20261128`. All Orchard access is plain `ssh orchard` under `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45`, at most 2 sessions, one poll a minute. GCS goes only through the wrapper.

**Pins that only the export can fill:**
- `S5`, the sha256 of `full_lr1e-5/b1prime_hf.tar` (read from its sidecar and checked against the job's `B1PRIME_EXPORT_TAR` line);
- the reload identity from the job's `B1PRIME_RELOAD … identity=` line (expected `2ecaebab…`; if it differs, use the printed value).

Everything else is fixed: `S2=1aaaf5c3…`, smoke sha `66570306…`, code tars, protocols and output prefixes.

1. **Wait for the watchdog.** `tail -1 logs/b1prime/hi_watch_status.txt` must start with `WATCH_EXIT state=COMPLETED` and show `sacct=[178987|COMPLETED|0:0|…]`. Any other state: write `<ET> BLOCKED B1phi <evidence>` to `logs/b1prime/accept_status.txt`, evaluate nothing, and hand back.
2. **Acceptance checks** (brief step 2):
   ```
   cd /scratch/jjyeung/orch_home_distill/bluesky_20261128
   G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
   grep -E "B1PRIME_RELOAD|B1PRIME_EXPORT_TAR|B1PRIME_DONE|B1PRIME_PHASE_START" logs/b1prime/live_178987.log
   #  need: B1PRIME_PHASE_START phase=1 … lr=1e-05 and phase=2 … lr=1e-05; B1PRIME_DONE ok=True reload_ok=True upload_ok=True mode=full;
   #        B1PRIME_RELOAD … maxdiff=0.0 identity=<ID>   (expected ID = 2ecaebaba084aadf6e3cb18f2a4c8db66629a2128d450462e99639de91e8d95b)
   timeout 120 $G storage ls -l gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/full_lr1e-5/      # b1prime_hf.tar and b1prime_hf.tar.sha256 present
   S5=$(timeout 120 $G storage cat gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/full_lr1e-5/b1prime_hf.tar.sha256 | awk '{print $1}'); echo "$S5"
   #  need: S5 = the B1PRIME_EXPORT_TAR sha256 in the log; S5 != 1aaaf5c3… (a different arm); 64 hex characters
   ```
   Then write `<ET> EXPORT_OK B1phi $S5 (178987 COMPLETED 0:0 elapsed <x>; B1PRIME_DONE ok=True; reload identity=<ID>; maxdiff=<y>)` to `logs/b1prime/accept_status.txt`.
3. **Generate the scripts into a NEW directory** (same generator and path as `scripts_v3`; put the job's printed identity in `--hf-identity`):
   ```
   cd /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/b1prime/eval_b1p
   S2=1aaaf5c3104640d4567a2f818e4a194202295a9c43d4c475111841dd8c92be89
   /scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -B -I gen_b1p_eval.py --out-dir scripts_v3_hi \
     --hf-identity <ID from step 2> \
     --smoke-export-sha 66570306744e989c643a9b8f448546b5acf28eac56cba10d11e9de318db7e82c \
     --export-sha lr2e-6=$S2 --export-sha lr1e-5=$S5
   ```
4. **Check what was generated:**
   ```
   grep -E '"helper_b1p_eval_sha256"|"lr1e-5"|"lr2e-6"|"identity"' scripts_v3_hi/MANIFEST.json   # helper a2c7a99c… (same as scripts_v3); both export pins filled
   for p in primary secondary; do grep -E 'B1P_EXPORT_URI|B1P_EXPORT_SHA256|EXPECTED_HF_BASELINE_ID|GCS_OUT_URI|HF_THINK_MODE|HF_PREFILL_ANSWER|-J ' scripts_v3_hi/r0dev_lr1e-5_${p}_submit.sh; done
   #  need: B1P_EXPORT_URI=…/full_lr1e-5/b1prime_hf.tar; B1P_EXPORT_SHA256=$S5;
   #        GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/eval/r0dev_lr1e-5_primary (resp. _secondary); job names a15_b1pe_r0hp / a15_b1pe_r0hs
   diff scripts_v3/r0dev_lr2e-6_primary_submit.sh scripts_v3_hi/r0dev_lr2e-6_primary_submit.sh && echo lr2e-6_unchanged   # if the identity was unchanged
   ```
5. **Both output prefixes must be empty:**
   ```
   for p in primary secondary; do timeout 120 $G storage ls gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/eval/r0dev_lr1e-5_$p/ ; done   # expect "matched no objects" for each
   ```
6. **Dry runs** (each must end `DRYRUN_CHECK PASS r0dev_lr1e-5_<protocol>` and print `unfilled pins: [none]`):
   ```
   cd /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/b1prime/eval_b1p
   timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < scripts_v3_hi/r0dev_lr1e-5_primary_dry.sh   > scripts_v3_hi/r0dev_lr1e-5_primary_dry.out 2>&1
   timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < scripts_v3_hi/r0dev_lr1e-5_secondary_dry.sh > scripts_v3_hi/r0dev_lr1e-5_secondary_dry.out 2>&1
   grep -E "DRYRUN_CHECK|unfilled pins" scripts_v3_hi/r0dev_lr1e-5_*_dry.out
   ```
7. **Count the general slots before each submission.** The `general` partition allows one running and five submitted jobs per user. Submit only if the count is at most 4 before submitting, so that it stays at 5 or below afterwards:
   ```
   timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'squeue -u jjyeung -h -p general | wc -l'
   ```
8. **Pre-flight the poller** (already built ahead: `stage/b1prime/r0dev_hi_poll.sh`, sha256 `99ef9d94…`). It is a copy of `watch/b1prime_r0dev_poll.sh` with the `r0dev_lr1e-5_` live-log prefixes, status file `logs/b1prime/r0dev_hi_watch_status.txt` and snapshots `logs/b1prime/r0dev_hi_live_<protocol>_<job>.out`. It reads only and never acts on a job. Confirm it passes the syntax check:
   ```
   bash -n /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/b1prime/r0dev_hi_poll.sh
   ```
9. **Submit primary, then secondary** (each once; this is the only submitting step). Write `<ET> R0DEV_SUBMITTED hi_primary <jobid>` and `… hi_secondary <jobid>` to `logs/b1prime/accept_status.txt`:
   ```
   timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < scripts_v3_hi/r0dev_lr1e-5_primary_submit.sh   > ../../../logs/b1prime/r0dev_lr1e-5_primary_submit.txt 2>&1
   timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < scripts_v3_hi/r0dev_lr1e-5_secondary_submit.sh > ../../../logs/b1prime/r0dev_lr1e-5_secondary_submit.txt 2>&1
   cd /scratch/jjyeung/orch_home_distill/bluesky_20261128
   setsid nohup stage/b1prime/r0dev_hi_poll.sh <jid_primary> <jid_secondary> >> logs/b1prime/r0dev_hi_poll_events.txt 2>> logs/b1prime/r0dev_hi_poll.err < /dev/null &
   ```
   Expect about 1 h (primary) and 1.4 h (secondary) of running time once a slot frees. A job that fails for an infrastructure reason is rerun unchanged, once.
10. **Verify and read out** when both are `COMPLETED 0:0`. Fetch only `merged_receipt.json`, `merged_tables.md` and the receipt tar of each into a new `logs/b1prime/r0dev_readout_hi/<protocol>/` and unpack the tar into `…/x/`. Then check, as in section 3: 2169 rows and qids; identity `<ID>`; `B1P_STAGE_OK sha256=$S5` in the live log; `hf_model_id B1prime/b1prime_v1_lr1e-5`; protocol fields; 0 tool calls; no error rows. Run the read-out with all four readings:
    ```
    V=logs/gate_v2/verdict_v2_1_v12b_c0cb4050/20261202T014741Z; O=logs/b1prime/r0dev_readout; H=logs/b1prime/r0dev_readout_hi
    /scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -B -I stage/b1prime/readout_b1p_r0dev.py \
      --ref v1.2b=$V/candidate/x/out/merged_preds.jsonl --ref B0=$V/b0/x/out/merged_preds.jsonl --ref v1.1=$V/v11/x/out/merged_preds.jsonl \
      --ref B1_free256=logs/r0dev_refs_readout/b1_free256/x/out/merged_preds.jsonl --ref B1_prefill32=logs/r0dev_refs_readout/b1_prefill32/x/out/merged_preds.jsonl \
      --b1p B1p_primary=$O/primary/x/out/merged_preds.jsonl --b1p B1p_secondary=$O/secondary/x/out/merged_preds.jsonl \
      --b1p B1phi_primary=$H/primary/x/out/merged_preds.jsonl --b1p B1phi_secondary=$H/secondary/x/out/merged_preds.jsonl \
      --paired-against v1.2b > $H/readout_four_readings.md
    ```
    The references must reproduce: v1.2b 50.55/49.53, B0 44.08/44.39, v1.1 43.20/44.71, B1 50.35/50.47 and 49.84/49.87. Write `<ET> R0DEV_RESULT hi_<protocol> micro=<x> macro=<y>` for each reading.
11. **Choose the pair by rule §3.2:** highest micro among B1′ primary 52.83, B1′ secondary 48.85, B1′-hi primary and B1′-hi secondary; on a tie, LR 2e-6 primary. State the choice in a new receipt. The benchmark scripts for either arm are already pinned in `scripts_v3_hi/bench_<arm>_<protocol>_{dry,submit}.sh`. Run only the chosen pair, and only after the items in section 7 (bench code tar confirmed, the new checkpoint ruled on by the user) are settled and the orchestrator gives the word.

## 9. Files written by this lane
- `logs/b1prime/r0dev_readout/{primary,secondary}/` (receipt, tables and tar from GCS; `x/` holds the unpacked tar)
- `logs/b1prime/r0dev_readout/readout_v12b_vs_b1p_lr2e-6.md`
- `logs/b1prime/r0dev_readout/supp_readout_paired_vs_B0.md`
- `logs/b1prime/r0dev_readout/supp_readout_paired_vs_B1_prefill32.md`
- `logs/b1prime/r0dev_readout/readout.err` (empty)
- `stage/b1prime/r0dev_hi_poll.sh`
- two `R0DEV_RESULT` lines appended to `logs/b1prime/accept_status.txt`
- this receipt

## 10. 2026-12-02 05:15–05:25 EST: B1′-hi accepted, its R0-dev readings queued (lane `spatial_v2_v11/b1prime_hi_accept_r0dev`, `trinity-2-18`)
Section 8 steps 1 to 9 were run; steps 10 and 11 run in a detached finisher. This lane submitted only `179131` (and, through its retry loop, the secondary reading) and acted on no other job.

**Acceptance of the B1′-hi export (job `178987`, LM LR 1e-5).** Every check passed: `<ET> EXPORT_OK_HI 265c5fd8…` in `logs/b1prime/accept_status.txt`.

| check | required | observed |
|---|---|---|
| job state | COMPLETED 0:0 | `178987|COMPLETED|0:0|03:30:55` (watchdog `WATCH_EXIT state=COMPLETED` 05:16:10; batch MaxRSS 157,479,464K) |
| learning rate | 1e-5 both phases | `B1PRIME_PHASE_START phase=1 steps=1000 lr=1e-05 warmup=50`, `phase=2 … lr=1e-05 warmup=30` |
| end marker | `B1PRIME_DONE ok=True` | `B1PRIME_DONE ok=True reload_ok=True upload_ok=True mode=full export_sha256=265c5fd8…` (log line 317), then `B1PRIME_TRAIN_END job=full rc=0` |
| reload identity | = generator's `2ecaebab…` | `B1PRIME_RELOAD tensors_checked=760 maxdiff=0.0 identity=2ecaebab…8d95b` (line 308): unchanged, so the generator ran with the same identity |
| export tar | sidecar exists, equals log, differs from LR 2e-6 | `B1PRIME_EXPORT_TAR sha256=265c5fd81c24b0c9dc6fc992c155d44a00330064d54945aa24c8466ab61a2f9f bytes=18819809280`; `full_lr1e-5/b1prime_hf.tar.sha256` equals it; GCS tar 18,819,809,280 bytes; ≠ `1aaaf5c3…` |

**Run, beside the LR 2e-6 arm.**

| | LR 2e-6 (`178638`) | LR 1e-5 (`178987`) |
|---|---|---|
| elapsed | 03:42:27 | 03:30:55 |
| step time: step 1 / end of phase 1 / end of phase 2 | 8.90 / 6.17 / 8.67 s | 8.23 / 6.02 / 8.04 s |
| s per pass, last 10 steps | 2.13 | 2.05 |
| loss: step 1 / end of phase 1 / end of phase 2 | 3.79 / 0.2195 / 0.1253 | 3.79 / 0.2904 / 0.1771 |
| phase-1 checkpoint sha | `2216b02a…` | `ca5fdc6c…` |
| peak VRAM | 45.27 GiB | 45.27 GiB |

**Scripts.** `stage/b1prime/eval_b1p/scripts_v3_hi/` (generator unchanged, `--hf-identity 2ecaebab…`, `--export-sha lr2e-6=1aaaf5c3… lr1e-5=265c5fd8…`). MANIFEST: helper `a2c7a99c…`, both export pins filled. `r0dev_lr2e-6_primary_submit.sh` is identical to `scripts_v3`'s; the two lr1e-5 R0-dev submit scripts differ from `scripts_v3`'s only in `B1P_EXPORT_SHA256`. Job names `a15_b1pe_r0hp` / `a15_b1pe_r0hs`; output prefixes `…/eval/r0dev_lr1e-5_{primary,secondary}/` were empty. Dry runs: `DRYRUN_CHECK PASS r0dev_lr1e-5_primary` and `…_secondary`, each `unfilled pins: [none]` (`scripts_v3_hi/r0dev_lr1e-5_*_dry.out`). Poller `stage/b1prime/r0dev_hi_poll.sh` sha `99ef9d94…`, `bash -n` clean.

**Submission (general partition).** The count was 4 at 05:16, so the retry loop `stage/b1prime/r0dev_hi_queue.sh` (pid 3914173, status `logs/b1prime/r0dev_hi_queue_status.txt`) submitted primary at once: **`179131`**, PENDING `QOSMaxJobsPerUserLimit`. The count is then 5, so secondary waits; the loop tries once every 5 min, checks first that no job named `a15_b1pe_r0hs` exists since 2026-12-02, writes `R0DEV_SUBMITTED hi-secondary <jobid>` to the status file, and then starts the poller detached (`R0DEV_HI_POLLER_STARTED` line; status `logs/b1prime/r0dev_hi_watch_status.txt`).

**Finisher.** `stage/b1prime/r0dev_hi_finish.sh` (pid 3915920, status `logs/b1prime/r0dev_hi_finish_status.txt`) waits for the poller's `POLL_EXIT`, requires `COMPLETED 0:0` for both, fetches the receipt, tables, receipt tar and live log of each into `logs/b1prime/r0dev_readout_hi/<protocol>/`, checks them with `stage/b1prime/r0dev_hi_finish_check.py` (2169 rows and qids; identity `2ecaebab…`; `hf_model_id B1prime/b1prime_v1_lr1e-5`; item set `c281b3d6…`; manifest `11b531c8…`; protocol fields; 0 tool calls; 0 error rows; `B1P_STAGE_OK … sha256=265c5fd8…` in the live log), runs the read-out command of section 8 step 10 into `…/readout_four_readings.md`, checks that every reference reproduces, and appends `R0DEV_RESULT hi-<protocol> micro= macro=` and `PAIR_CHOSEN <arm> <protocol> micro=` to `logs/b1prime/accept_status.txt`. Choice: highest micro among the four readings, computed at full precision from the prediction files; an exact tie goes to LR 2e-6, then primary (rule §3.2). A failed job or check yields `R0DEV_FAILED` / `R0DEV_CHECK_FAIL` and no pair; the finisher submits nothing, and an infrastructure rerun is the orchestrator's call.

**Holdout pin.** Filled copies `stage/r1dev/eval_v2/b1p_lr1e-5_{primary,secondary}_filled_{dry,submit}.sh` differ from the originals only in `B1P_EXPORT_SHA256=265c5fd8…`. Both dry runs print `DRYRUN_CHECK PASS r1dev_lr1e-5_<protocol>` and `unfilled pins: [none]` (`…_filled_dry.out`; `sbatch --test-only` returns `QOSMaxSubmitJobPerUserLimit`, the current per-user limit). Nothing was submitted: only the chosen pair is read on the holdout, and the orchestrator submits it.

**Timing risk.** Both readings queue behind navigation jobs on `general` (one running job per user). Once each starts, primary needs about 1 h and secondary about 1.4 h, run one after the other, so the pair cannot be chosen before about 2.5 h after the general slot frees.
