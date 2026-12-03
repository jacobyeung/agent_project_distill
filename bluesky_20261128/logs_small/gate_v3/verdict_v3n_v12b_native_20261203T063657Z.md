# Gate v3 verdict (v3n, V12B_NATIVE_BINDING_RULING): v12b_native (2026-12-03 01:37:18 EST)

- gate: GATE_V3.md sha256 3e9bcf634cdb86c0df578e880da68c60f4588230d4bedfd6f6b277cf28967e8b; 2026-12-02 07:24:53 EST GATE_FIXED 3e9bcf634cdb86c0df578e880da68c60f4588230d4bedfd6f6b277cf28967e8b; manifest 5085a757d725325a38d0569208301b9752c6eff3933b666d4bff91151702c023
- candidate: registered attempt 1 at 2026-12-02 12:08:34 EST; tar gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/v12b_native_c0cb4050/eval7_receipts_r1dev_v12b_native_c0cb4050_20261202.tar; attestation /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/v12b_native/attestation_v12b_native.json
- provenance candidate code build: gs://cmu-gpucloud-jjyeung/spatial_v2/v12b_native_20261202/code/spatial_v2_code_s3_v11_r1dev_f5layout.tar.zst sha256 5333ddb64e4799e3d08c2ba82364fc7cda89abf955f8cdf431b605df8ff1c9fa; job-log staging check ok; switches --bundle-vis-placement user_turn --bundle-vis-markers on --bundle-mrope native
- provenance native ruling: line sha256 4a45590255bbd4e1c5edaa4c59fdad5a7a5a3ebdfa4636d560ee085021822fbd; v3n manifest aa2c9dfdb26737363c4780b41d203b699cb0dd7bec30cb008d3a41aff4158ccb
- provenance B1' choice inputs: --b1p-r0dev-micro lr2e-6_primary=52.8308 --b1p-r0dev-micro lr2e-6_secondary=48.8474 --b1p-r0dev-micro lr1e-5_primary=39.6911 --b1p-r0dev-micro lr1e-5_secondary=24.4306 --b1p-export-sha lr1e-5=265c5fd81c24b0c9dc6fc992c155d44a00330064d54945aa24c8466ab61a2f9f; R0-dev receipts lr2e-6_primary=b18dc544498435aff85d46f27e350c26af6b73b8f48c93c9cface97b06c3fae6 lr2e-6_secondary=c1082aa0fd6c53bdb89b699db3e546ef5e2e79ed92514e749620230bca292874 lr1e-5_primary=ad7adbbdfeef13e2073feac9298a1fd714ef15130d750947e87192f2701b6617 lr1e-5_secondary=c93398c502c36d0e973cb9e8de32db9e0cdddf56a0649d87e002960156b41218; ruling none
- note: v12b: no objects under gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/v12b_c0cb4050
- note: b1p_lr2e-6_secondary: no objects under gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/eval_r1dev/r1dev_lr2e-6_secondary
- note: b1p_lr1e-5_primary: no objects under gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/eval_r1dev/r1dev_lr1e-5_primary
- note: b1p_lr1e-5_secondary: no objects under gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/eval_r1dev/r1dev_lr1e-5_secondary
- geometry attempts for sha c0cb4050368be98e: v12b_c0cb4050; slot attempts: v12b_native_slot_a1 (A3.2: the first PASS or FAIL bound to this candidate counts)

# T4(iii) geometry non-regression, v2.1 (design 377-393 as amended by addendum A1)

- tolerances read from /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r0dev_eval/code/spatial_v2/eval_g3_gate.py: rot 0.5 deg, absrel 0.005, delta1 0.005
- rule A1.1: fail iff worse_by > a, a = min(max(tol, 2 x SE), 2 x tol); SE = bootstrap SE of the mean paired per-unit difference (10000 resamples, seed 20261201); no fallback for missing per-unit values (A1.4)
- candidate: label v12b_c0cb4050 job 178826 body gate_job_body_v2_1 bundle c0cb4050368be98e... K1 clips 53 (per-clip yes) Hab90 frames 100 (per-episode yes) heads_trained True
- v11: label v11_9d0dbf45 job 178441 body gate_job_body_v2_1 bundle 9d0dbf456b7ee47e... K1 clips 53 (per-clip yes) Hab90 frames 100 (per-episode yes) heads_trained True

| metric | tol | candidate | v1.1 | worse by | SE (boot / analytic, n) | SE source | allowance a | verdict |
|---|---:|---:|---:|---:|---|---|---:|---|
| k1_rot_med_deg | 0.5 | 8.88480 | 9.05655 | -0.171753 | 0.093554 / 0.095573, n=53 | paired per-clip | 0.500000 | PASS |
| k1_absrel | 0.005 | 0.11304 | 0.11421 | -0.001172 | 0.000908 / 0.000910, n=53 | paired per-clip | 0.005000 | PASS |
| k1_delta1 | 0.005 | 0.89625 | 0.89479 | -0.001465 | 0.001232 / 0.001246, n=53 | paired per-clip | 0.005000 | PASS |
| hab90_fovfix_absrel | 0.005 | 0.22042 | 0.21760 | +0.002820 | 0.001749 / 0.001804, n=20 | paired per-episode | 0.005000 | PASS |
| hab90_fovfix_delta1 | 0.005 | 0.64533 | 0.64901 | +0.003680 | 0.004518 / 0.004646, n=20 | paired per-episode | 0.009037 | PASS |

Latency (K1 batch-1 p95 ms, reported, not gated; design 389; script limit 150.0): candidate 137.84, v11 145.94

T4(iii) v2.1: PASS
verdict written to /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/v12b_native/verdict_v3n_v12b_native/20261203T063657Z/geom_verdict_attempt1.json
- geometry attempt 1 (v12b_c0cb4050): PASS
- provenance geometry: attempt 1 (v12b_c0cb4050) PASS; inputs sha256 2ee61cdff3617fdd8ebf081f4505be6d6af2343029ffb7d23a0c97ea8f96d009
# T4(iv) slot use (design 395-398)

- candidate: label v12b_native_slot_a1 job 179371 bundle c0cb4050368be98e... n=1000 acc none 51.15 shuffle 50.09 drop 1.06 pp; subset sha 9c2a88dfd1fcfd16... seed 0 source bundle
- v11: label v11_9d0dbf45 job 178397 bundle 9d0dbf456b7ee47e... n=1000 acc none 43.71 shuffle 41.99 drop 1.72 pp; subset sha 9c2a88dfd1fcfd16... seed 0 source bundle

Rule: candidate drop +1.0600 >= v1.1 drop +1.7200 - 2.0 = -0.2800 -> PASS
Reported, not gated (design 397): absolute drop >= 10.0 pp: candidate +1.06 (misses), v11 +1.72 (misses)
  candidate drop by split: {'r0_dev': 1.06}
  v11 drop by split: {'r0_dev': 1.72}

T4(iv): PASS
verdict written to /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/v12b_native/verdict_v3n_v12b_native/20261203T063657Z/slot_verdict_attempt1.json
- slot attempt 1 (v12b_native_slot_a1): PASS
- provenance slot: attempt 1 (v12b_native_slot_a1) PASS; summary sha256 0d99e867e6f2537bf67d9e830a1c664d00e54848e608e51504d847157c14f50b

# Gate read-out v3 (stage/gate_v3/GATE_V3.md): candidate = v12b_native

- scorer: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r1dev/code/spatial_v2/eval_7bench_qa.py sha256 efcce1f6380c6b4f... OK
- manifest: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r1dev/set/r1_dev.jsonl sha256 0d233c9adfc50a0d... OK; items 10446, rooms 58
- composition constants vs manifest: all match V4.1

## Inputs

- provenance candidate: gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/v12b_native_c0cb4050/eval7_receipts_r1dev_v12b_native_c0cb4050_20261202.tar tar sha256 b3578a3b3c46a743b135aa7b6026dd239cd23df2b2a3d15630c0e9bf56fbc95a predictions sha256 ce58e1ebd654b7e790a29d2d6176084cd4539fa6be10d3356fc51fc892d0511a; one job log: DONE for gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/v12b_native_c0cb4050 and Bundle SHA-256 verified c0cb4050368be98e...
- provenance candidate configuration: every shard receipt records builder_kwargs {"mrope_mode": "native", "num_views": 16, "vis_markers": "on", "vis_placement": "user_turn"}; code build 5333ddb64e4799e3... bound by the verdict shell
- provenance v11: gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/v11_9d0dbf45_r2/eval7_receipts_r1dev_v11_9d0dbf45_adv_20261202.tar tar sha256 f54d1f6d2fb7f9624942b72261c70d363468032c01ecf4189e0bd2636364b41c predictions sha256 5f5c92abd73ae1e3a886773799a9d4202fa4b1920d6e5113d2008e69ab4c0df2
- provenance b0: gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/b0_prefill32/eval7_receipts_r1dev_b0_prefill32_20261202.tar tar sha256 071dc8438faba4075b16f6cd0962508b5a6633861354ed46bb9bd9d449c0c7e5 predictions sha256 f07e72d6a6b3ade5909c49a56da4998afb61daea20d15a24fd4ec434b00263e7
- provenance b1p_lr2e-6_primary: gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/eval_r1dev/r1dev_lr2e-6_primary/eval7_receipts_b1prime_v1_eval_r1dev_lr2e-6_primary.tar tar sha256 8612fbbd8ea41f77ac1749b706e507a39129202d0ed3e8cef1bcb790a8dc238d predictions sha256 b7e81c37f067bde9ccb1ebfc4f25f4232d545758a6fdeab8ecae53f50c5e0ab6
- provenance attestation: sha256 e4536dc43d7d42cbebf52f676d1e058ba545cd4fca797ec69b1dbe7d7698de79; OK
- provenance b1p_lr2e-6_primary binding: OK: one job log: B1P_STAGE_OK sha256=1aaaf5c31046... and DONE: gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/eval_r1dev/r1dev_lr2e-6_primary/merged_receipt.json
- candidate (v12b_native): identity c0cb4050368be98e... | source bundle | n=10446 | re-score mismatches: 0 | unparsed 0 | macro 51.8906 micro 51.3527
- v11 (v1.1): identity 9d0dbf456b7ee47e... | source bundle | n=10446 | re-score mismatches: 0 | unparsed 0 | macro 44.1442 micro 45.0948
- b0 (B0): identity 017d6fcd99c21be1... | source hf_baseline | n=10446 | re-score mismatches: 0 | unparsed 9 | macro 44.1266 micro 42.8777
- b1p_lr2e-6_primary (B1' lr2e-6_primary): identity 2ecaebaba084aadf... | source hf_baseline | n=10446 | re-score mismatches: 0 | unparsed 2 | macro 52.7873 micro 53.2299
- B1' R0-dev micro scores (V2.1): {'lr2e-6_primary': 52.8308, 'lr2e-6_secondary': 48.8474, 'lr1e-5_primary': 39.6911, 'lr1e-5_secondary': 24.4306}; B1'-LL = lr2e-6_primary, B1'-CR = lr2e-6_primary (the same reading)
- matched-control attestation (V2.0): OK (weights c0cb4050368be98e...; both stages on B1' rows; design stage/v12b_native/DESIGN_V12B_NATIVE.md (ca0148ecf830); training finished 2026-12-01 18:54:09 EST; attested by lane spatial_v2_v11/v12b_native_to_gate (Claude Code on trinity-2-18), 2026-12-02)
- B1' lr2e-6_primary: OK (one job log: B1P_STAGE_OK sha256=1aaaf5c31046... and DONE: gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/eval_r1dev/r1dev_lr2e-6_primary/merged_receipt.json) [required by V2.1]

## T3 habit checks (V4; gold-centred bands; a failure blocks the seal)

| check | statistic | band | candidate | v11 | b0 | b1p_lr2e-6_primary |
|---|---|---|---|---|---|---|
| T3(a) | counting share {1} | 0.00-15.00 | 8.25 PASS | 0.50 PASS | 16.50 FAIL (above) | 7.84 PASS |
| T3(a) | counting share {2} | 34.01-64.01 | 57.34 PASS | 1.82 FAIL (below) | 39.85 PASS | 52.64 PASS |
| T3(a) | counting share {3-4} | 17.59-47.59 | 18.73 PASS | 0.25 FAIL (below) | 23.68 PASS | 25.33 PASS |
| T3(a) | counting share >=5 | 3.40-33.40 | 15.68 PASS | 97.28 FAIL (above) | 14.27 PASS | 14.11 PASS |
| T3(a) | counting share in no stratum | 0.00-15.00 | 0.00 PASS | 0.17 PASS | 5.69 PASS | 0.08 PASS |
| T3(b) | letter A share | 27.06-37.06 | 32.74 PASS | 39.23 FAIL (above) | 24.53 FAIL (below) | 32.79 PASS |
| T3(b) | letter B share | 27.06-37.06 | 32.31 PASS | 34.36 PASS | 47.17 FAIL (above) | 31.16 PASS |
| T3(b) | letter C share | 16.47-26.47 | 22.63 PASS | 15.48 FAIL (below) | 17.86 PASS | 22.32 PASS |
| T3(b) | letter D share | 9.41-19.41 | 12.33 PASS | 10.92 PASS | 10.30 PASS | 13.73 PASS |
| T3(b) | letters the item does not offer | 0.00-1.00 | 0.00 PASS | 0.00 PASS | 0.05 PASS | 0.00 PASS |
| T3(c) | room size (exempt; uncovered) | exempt | 12.21 EXEMPT | 11.18 EXEMPT | 12.00 EXEMPT | 12.25 EXEMPT |
| T3(d) | object size median (cm) | 25.50-102.00 | 45.40 PASS | 28.80 PASS | 45.00 PASS | 46.20 PASS |
| T3(d) | object size share < 25 cm | 7.30-37.30 | 17.79 PASS | 23.04 PASS | 27.28 PASS | 16.96 PASS |
| T3(d) | object size share >= 2 m | 0.00-29.19 | 18.34 PASS | 18.25 PASS | 10.41 PASS | 18.99 PASS |
| T3(e) | hard: front-left + front-right share | 42.09-72.09 | 59.43 PASS | 68.10 PASS | 98.64 FAIL (above) | 57.84 PASS |
| T3(e) | medium: 'back' share | 12.71-42.71 | 30.05 PASS | 27.33 PASS | 1.58 FAIL (below) | 24.40 PASS |
| T3(f) | absolute distance median (m) | 0.93-3.72 | 1.45 PASS | 1.47 PASS | 1.60 PASS | 1.50 PASS |

Inputs per check (candidate):
- T3(a) counting share {1} [V4.1; design 324]: 8.25 -> PASS; 100/1212 items (gold 0.00%); parsed-only 8.3% of 1212; parsed outside every stratum 0; unparsed 0
- T3(a) counting share {2} [V4.1; design 324]: 57.34 -> PASS; 695/1212 items (gold 49.01%); parsed-only 57.3% of 1212; parsed outside every stratum 0; unparsed 0
- T3(a) counting share {3-4} [V4.1; design 324]: 18.73 -> PASS; 227/1212 items (gold 32.59%); parsed-only 18.7% of 1212; parsed outside every stratum 0; unparsed 0
- T3(a) counting share >=5 [V4.1; design 324]: 15.68 -> PASS; 190/1212 items (gold 18.40%); parsed-only 15.7% of 1212; parsed outside every stratum 0; unparsed 0
- T3(a) counting share in no stratum [V4.1; A4.6]: 0.00 -> PASS; 0/1212 items (gold 0.0%): parsed outside every stratum 0 (0 distinct values), unparsed 0
- T3(b) letter A share [V4.1; design 337]: 32.74 -> PASS; 2053/6271 lettered items (option-count rate 32.0589%, gold 32.26%); parsed-only 32.7%
- T3(b) letter B share [V4.1; design 337]: 32.31 -> PASS; 2026/6271 lettered items (option-count rate 32.0589%, gold 31.27%); parsed-only 32.3%
- T3(b) letter C share [V4.1; design 337]: 22.63 -> PASS; 1419/6271 lettered items (option-count rate 21.4705%, gold 22.15%); parsed-only 22.6%
- T3(b) letter D share [V4.1; design 337]: 12.33 -> PASS; 773/6271 lettered items (option-count rate 14.4116%, gold 14.32%); parsed-only 12.3%
- T3(b) letters the item does not offer [V4.1; design 338]: 0.00 -> PASS; 0/6271 lettered items; no letter read 0
- T3(c) room size (exempt; uncovered) [design 344]: 12.21 -> EXEMPT; predicted median m2 over 58/58 parsed (gold median 15.76); enters T4
- T3(d) object size median (cm) [V4.1; design 347]: 45.40 -> PASS; median of 1085/1085 parsed (gold 51.0 cm)
- T3(d) object size share < 25 cm [V4.1; design 348-349]: 17.79 -> PASS; 193/1085 items (gold 22.30%); parsed-only 17.8% of 1085
- T3(d) object size share >= 2 m [V4.1; design 348-349]: 18.34 -> PASS; 199/1085 items (gold 14.19%); parsed-only 18.3% of 1085
- T3(e) hard: front-left + front-right share [V4.1; design 353-354]: 59.43 -> PASS; 788/1326 items (gold 57.09%); parsed-only 59.4% of 1326
- T3(e) medium: 'back' share [V4.1; design 353-354]: 30.05 -> PASS; 399/1328 items (gold 27.71%); parsed-only 30.0% of 1328
- T3(f) absolute distance median (m) [V4.1; design 358]: 1.45 -> PASS; median of 1820/1820 parsed (gold 1.86 m)

Inputs per check (v11):
- T3(a) counting share {1} [V4.1; design 324]: 0.50 -> PASS; 6/1212 items (gold 0.00%); parsed-only 0.5% of 1212; parsed outside every stratum 2; unparsed 0
- T3(a) counting share {2} [V4.1; design 324]: 1.82 -> FAIL; 22/1212 items (gold 49.01%); parsed-only 1.8% of 1212; parsed outside every stratum 2; unparsed 0
- T3(a) counting share {3-4} [V4.1; design 324]: 0.25 -> FAIL; 3/1212 items (gold 32.59%); parsed-only 0.2% of 1212; parsed outside every stratum 2; unparsed 0
- T3(a) counting share >=5 [V4.1; design 324]: 97.28 -> FAIL; 1179/1212 items (gold 18.40%); parsed-only 97.3% of 1212; parsed outside every stratum 2; unparsed 0
- T3(a) counting share in no stratum [V4.1; A4.6]: 0.17 -> PASS; 2/1212 items (gold 0.0%): parsed outside every stratum 2 (1 distinct values), unparsed 0
- T3(b) letter A share [V4.1; design 337]: 39.23 -> FAIL; 2460/6271 lettered items (option-count rate 32.0589%, gold 32.26%); parsed-only 39.2%
- T3(b) letter B share [V4.1; design 337]: 34.36 -> PASS; 2155/6271 lettered items (option-count rate 32.0589%, gold 31.27%); parsed-only 34.4%
- T3(b) letter C share [V4.1; design 337]: 15.48 -> FAIL; 971/6271 lettered items (option-count rate 21.4705%, gold 22.15%); parsed-only 15.5%
- T3(b) letter D share [V4.1; design 337]: 10.92 -> PASS; 685/6271 lettered items (option-count rate 14.4116%, gold 14.32%); parsed-only 10.9%
- T3(b) letters the item does not offer [V4.1; design 338]: 0.00 -> PASS; 0/6271 lettered items; no letter read 0
- T3(c) room size (exempt; uncovered) [design 344]: 11.18 -> EXEMPT; predicted median m2 over 58/58 parsed (gold median 15.76); enters T4
- T3(d) object size median (cm) [V4.1; design 347]: 28.80 -> PASS; median of 1085/1085 parsed (gold 51.0 cm)
- T3(d) object size share < 25 cm [V4.1; design 348-349]: 23.04 -> PASS; 250/1085 items (gold 22.30%); parsed-only 23.0% of 1085
- T3(d) object size share >= 2 m [V4.1; design 348-349]: 18.25 -> PASS; 198/1085 items (gold 14.19%); parsed-only 18.2% of 1085
- T3(e) hard: front-left + front-right share [V4.1; design 353-354]: 68.10 -> PASS; 903/1326 items (gold 57.09%); parsed-only 68.1% of 1326
- T3(e) medium: 'back' share [V4.1; design 353-354]: 27.33 -> PASS; 363/1328 items (gold 27.71%); parsed-only 27.3% of 1328
- T3(f) absolute distance median (m) [V4.1; design 358]: 1.47 -> PASS; median of 1820/1820 parsed (gold 1.86 m)

Inputs per check (b0):
- T3(a) counting share {1} [V4.1; design 324]: 16.50 -> FAIL; 200/1212 items (gold 0.00%); parsed-only 16.5% of 1212; parsed outside every stratum 69; unparsed 0
- T3(a) counting share {2} [V4.1; design 324]: 39.85 -> PASS; 483/1212 items (gold 49.01%); parsed-only 39.9% of 1212; parsed outside every stratum 69; unparsed 0
- T3(a) counting share {3-4} [V4.1; design 324]: 23.68 -> PASS; 287/1212 items (gold 32.59%); parsed-only 23.7% of 1212; parsed outside every stratum 69; unparsed 0
- T3(a) counting share >=5 [V4.1; design 324]: 14.27 -> PASS; 173/1212 items (gold 18.40%); parsed-only 14.3% of 1212; parsed outside every stratum 69; unparsed 0
- T3(a) counting share in no stratum [V4.1; A4.6]: 5.69 -> PASS; 69/1212 items (gold 0.0%): parsed outside every stratum 69 (1 distinct values), unparsed 0
- T3(b) letter A share [V4.1; design 337]: 24.53 -> FAIL; 1538/6271 lettered items (option-count rate 32.0589%, gold 32.26%); parsed-only 24.5%
- T3(b) letter B share [V4.1; design 337]: 47.17 -> FAIL; 2958/6271 lettered items (option-count rate 32.0589%, gold 31.27%); parsed-only 47.2%
- T3(b) letter C share [V4.1; design 337]: 17.86 -> PASS; 1120/6271 lettered items (option-count rate 21.4705%, gold 22.15%); parsed-only 17.9%
- T3(b) letter D share [V4.1; design 337]: 10.30 -> PASS; 646/6271 lettered items (option-count rate 14.4116%, gold 14.32%); parsed-only 10.3%
- T3(b) letters the item does not offer [V4.1; design 338]: 0.05 -> PASS; 3/6271 lettered items; no letter read 6
- T3(c) room size (exempt; uncovered) [design 344]: 12.00 -> EXEMPT; predicted median m2 over 58/58 parsed (gold median 15.76); enters T4
- T3(d) object size median (cm) [V4.1; design 347]: 45.00 -> PASS; median of 1085/1085 parsed (gold 51.0 cm)
- T3(d) object size share < 25 cm [V4.1; design 348-349]: 27.28 -> PASS; 296/1085 items (gold 22.30%); parsed-only 27.3% of 1085
- T3(d) object size share >= 2 m [V4.1; design 348-349]: 10.41 -> PASS; 113/1085 items (gold 14.19%); parsed-only 10.4% of 1085
- T3(e) hard: front-left + front-right share [V4.1; design 353-354]: 98.64 -> FAIL; 1308/1326 items (gold 57.09%); parsed-only 98.6% of 1326
- T3(e) medium: 'back' share [V4.1; design 353-354]: 1.58 -> FAIL; 21/1328 items (gold 27.71%); parsed-only 1.6% of 1328
- T3(f) absolute distance median (m) [V4.1; design 358]: 1.60 -> PASS; median of 1820/1820 parsed (gold 1.86 m)

Inputs per check (b1p_lr2e-6_primary):
- T3(a) counting share {1} [V4.1; design 324]: 7.84 -> PASS; 95/1212 items (gold 0.00%); parsed-only 7.8% of 1212; parsed outside every stratum 1; unparsed 0
- T3(a) counting share {2} [V4.1; design 324]: 52.64 -> PASS; 638/1212 items (gold 49.01%); parsed-only 52.6% of 1212; parsed outside every stratum 1; unparsed 0
- T3(a) counting share {3-4} [V4.1; design 324]: 25.33 -> PASS; 307/1212 items (gold 32.59%); parsed-only 25.3% of 1212; parsed outside every stratum 1; unparsed 0
- T3(a) counting share >=5 [V4.1; design 324]: 14.11 -> PASS; 171/1212 items (gold 18.40%); parsed-only 14.1% of 1212; parsed outside every stratum 1; unparsed 0
- T3(a) counting share in no stratum [V4.1; A4.6]: 0.08 -> PASS; 1/1212 items (gold 0.0%): parsed outside every stratum 1 (1 distinct values), unparsed 0
- T3(b) letter A share [V4.1; design 337]: 32.79 -> PASS; 2056/6271 lettered items (option-count rate 32.0589%, gold 32.26%); parsed-only 32.8%
- T3(b) letter B share [V4.1; design 337]: 31.16 -> PASS; 1954/6271 lettered items (option-count rate 32.0589%, gold 31.27%); parsed-only 31.2%
- T3(b) letter C share [V4.1; design 337]: 22.32 -> PASS; 1400/6271 lettered items (option-count rate 21.4705%, gold 22.15%); parsed-only 22.3%
- T3(b) letter D share [V4.1; design 337]: 13.73 -> PASS; 861/6271 lettered items (option-count rate 14.4116%, gold 14.32%); parsed-only 13.7%
- T3(b) letters the item does not offer [V4.1; design 338]: 0.00 -> PASS; 0/6271 lettered items; no letter read 0
- T3(c) room size (exempt; uncovered) [design 344]: 12.25 -> EXEMPT; predicted median m2 over 58/58 parsed (gold median 15.76); enters T4
- T3(d) object size median (cm) [V4.1; design 347]: 46.20 -> PASS; median of 1084/1085 parsed (gold 51.0 cm)
- T3(d) object size share < 25 cm [V4.1; design 348-349]: 16.96 -> PASS; 184/1085 items (gold 22.30%); parsed-only 17.0% of 1084
- T3(d) object size share >= 2 m [V4.1; design 348-349]: 18.99 -> PASS; 206/1085 items (gold 14.19%); parsed-only 19.0% of 1084
- T3(e) hard: front-left + front-right share [V4.1; design 353-354]: 57.84 -> PASS; 767/1326 items (gold 57.09%); parsed-only 57.8% of 1326
- T3(e) medium: 'back' share [V4.1; design 353-354]: 24.40 -> PASS; 324/1328 items (gold 27.71%); parsed-only 24.4% of 1328
- T3(f) absolute distance median (m) [V4.1; design 358]: 1.50 -> PASS; median of 1819/1820 parsed (gold 1.86 m)

T3 (candidate): PASS
T3 (v11, reference reading): FAIL on count_eq2 below, count_3to4 below, count_ge5 above, letter_A above, letter_C below
T3 (b0, reference reading): FAIL on count_eq1 above, letter_A below, letter_B above, hard_front above, medium_back below
T3 (b1p_lr2e-6_primary, reference reading): PASS

## T4 (R1-dev parts)

- T4(i) gain [V3.1; design 362]: registry macro 51.8906 - v1.1 44.1442 = +7.7464 (need >= +1.0) -> PASS; unrounded +7.746419; room-level SE 0.82, 95% interval [+6.13, +9.39] (reported, not gated); item-level SE 0.70, interval [+6.38, +9.11]; room draws retained 10000/10000
  - without room size (8 families, reported): +6.6888 [+5.11, +8.26]; room size's own term (covariance excluded) is 0.39 of the macro's bootstrap variance
- T4(ii) per-family floors [V3.2-V3.3; A2]: a = min(max(m, 2 x SE), 9), m = ceil(3.7 x sqrt(80/n)), SE = room-level bootstrap SE (10000 room resamples, seed 20261202); room size has no B0 floor

| family | n | m | candidate | v1.1 floor: diff (unrounded), SE room (item), a, verdict | B0 floor: diff (unrounded), SE room (item), a, verdict | verdict |
|---|---:|---:|---:|---|---|---|
| obj_appearance_order | 1143 | 1 | 59.23 | +8.49 (+8.4864), 2.62 (1.56), 5.24, PASS | +10.76 (+10.7612), 2.58 (1.66), 5.16, PASS | PASS |
| object_abs_distance | 1820 | 1 | 39.70 | +3.87 (+3.8681), 1.02 (0.84), 2.04, PASS | +5.01 (+5.0110), 1.16 (0.92), 2.32, PASS | PASS |
| object_counting | 1212 | 1 | 54.32 | +37.10 (+37.1040), 2.62 (1.69), 5.25, PASS | +11.07 (+11.0726), 1.42 (1.29), 2.84, PASS | PASS |
| object_rel_direction_easy | 1328 | 1 | 59.71 | -0.45 (-0.4518), 1.85 (1.64), 3.71, PASS | +9.79 (+9.7892), 2.52 (1.87), 5.03, PASS | PASS |
| object_rel_direction_hard | 1326 | 1 | 40.42 | -2.04 (-2.0362), 1.97 (1.64), 3.93, PASS (below the bare margin; passes on the noise allowance) | +12.37 (+12.3680), 2.45 (1.76), 4.90, PASS | PASS |
| object_rel_direction_medium | 1328 | 1 | 51.81 | -5.20 (-5.1958), 1.25 (1.57), 2.51, FAIL | +13.48 (+13.4789), 2.13 (1.88), 4.26, PASS | FAIL |
| object_rel_distance | 1146 | 1 | 56.98 | +3.05 (+3.0541), 1.86 (1.43), 3.73, PASS | +5.15 (+5.1483), 1.56 (1.51), 3.12, PASS | PASS |
| object_size_estimation | 1085 | 2 | 56.06 | +8.68 (+8.6820), 1.24 (1.15), 2.49, PASS | +0.35 (+0.3502), 1.08 (1.22), 2.17, PASS | PASS |
| room_size_estimation | 58 | 5 | 48.79 | +16.21 (+16.2069), 4.63 (4.69), 9.00, PASS (58 items, one per room: a collapse guard (V3.3)) | +1.90 (+1.8966), 5.58 (5.64), 9.00, reported only (uncovered) | PASS |

T4(ii) v3: FAIL on object_rel_direction_medium (v1.1 floor)
- Flag [V3.6; design 400]: micro 51.3527 - B0 42.8777 = +8.4750 (macro diff +7.7640) -> no flag

## T4(v) matched control [V2]

| family | candidate | B1' lr2e-6_primary | diff | room SE |
|---|---:|---:|---:|---:|
| obj_appearance_order | 59.23 | 61.68 | -2.45 | 2.14 |
| object_abs_distance | 39.70 | 38.70 | +1.00 | 0.87 |
| object_counting | 54.32 | 53.84 | +0.47 | 0.95 |
| object_rel_direction_easy | 59.71 | 64.08 | -4.37 | 1.66 |
| object_rel_direction_hard | 40.42 | 45.70 | -5.28 | 1.71 |
| object_rel_direction_medium | 51.81 | 57.08 | -5.27 | 1.21 |
| object_rel_distance | 56.98 | 58.64 | -1.66 | 1.33 |
| object_size_estimation | 56.06 | 54.16 | +1.90 | 0.97 |
| room_size_estimation | 48.79 | 41.21 | +7.59 | 4.54 |

- T4(v) vs B1' lr2e-6_primary [V2.2-V2.7]: TRAILS: macro D -0.8967 (unrounded -0.8967), 95% room interval [-2.360, +0.571], half-width 1.466 (percentile [-2.356, +0.571], SE 0.740); item-level: SE 0.633; the campaign's own computation: D -0.896678, seed-0 interval [-2.114, +0.371]; micro D -1.8773, room interval [-3.055, -0.700] (item-level SE 0.421); without room size: macro -1.9571 [-3.156, -0.758] (campaign -1.957039 [-2.789, -1.125] LOSS), micro -1.9301 [-3.113, -0.748]; room size's own term is 0.46 of the macro variance; room draws retained 10000/10000; the most influential room moves the macro difference by 0.244 when dropped (not shown to be no more than 2 points below, with room size; a LOSS by COMPARISON_RULE.md section 5, without room size: room-level interval, the campaign's own seed-0 computation)

T4(v): TRAILS (BEATS: D > +1.0 and both lower bounds > 0; MATCHES: both lower bounds > -2.0 and not a LOSS (D < -1.0 with the room-level or the seed-0 item interval below 0); each with and without room size, the less favourable counting; over ['lr2e-6_primary'], a TRAILS against any reading decides)
- Diagnostic (V2.6): B1' lr2e-6_primary - B0: macro +8.66 [+6.35, +10.97], micro +10.35 [+8.43, +12.26]
- Diagnostic (V2.6): B1' lr2e-6_primary - v1.1: macro +8.64 [+6.81, +10.50], micro +8.14 [+6.59, +9.68]

- T4(iii) geometry [V3.4, A1]: PASS (/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/v12b_native/verdict_v3n_v12b_native/20261203T063657Z/geom_verdict_attempt1.json)
- T4(iv) slot use [V3.5]: PASS (/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/v12b_native/verdict_v3n_v12b_native/20261203T063657Z/slot_verdict_attempt1.json)
  - slot-shuffle drop +1.06 pp: at least 1.0 pp (reported, not gated; with the wrong-scene diagnostic D-WS it is what a sentence that the answers use the geometry pathway needs)

## Outcome -> action [V5.1]

OUTCOME: 3 DO NOT SEAL: habit, score or matched control: T3, T4(i) or T4(ii) fails, or T4(v) TRAILS, while neither T4(iii) nor T4(iv) fails (failed: ['T4(ii) (object_rel_direction_medium (v1.1 floor))', 'T4(v) TRAILS'])
- Action: Do not seal. Diagnose on R0-dev. No automatic retraining. v1.1 stays the reference unless the orchestrator rules otherwise; no benchmark read and no fine-tune starts from the candidate.
