# Gate v3 verdict (v3s, S3NN_NATIVE_BINDING_RULING): s3nn_native [second candidate read on R1-dev; trained and read on the native input layout] (2026-12-03 15:31:33 EST)

- gate: GATE_V3.md sha256 3e9bcf634cdb86c0df578e880da68c60f4588230d4bedfd6f6b277cf28967e8b; 2026-12-02 07:24:53 EST GATE_FIXED 3e9bcf634cdb86c0df578e880da68c60f4588230d4bedfd6f6b277cf28967e8b; manifest 5085a757d725325a38d0569208301b9752c6eff3933b666d4bff91151702c023
- candidate: registered attempt 1 at 2026-12-03 14:19:04 EST; tar gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/s3nn_native_e58af63c/eval7_receipts_r1dev_s3nn_native_e58af63c_20261203.tar; attestation /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/n3_gate/attestation_s3nn_native.json
- provenance candidate code build: gs://cmu-gpucloud-jjyeung/spatial_v2/v12b_native_20261202/code/spatial_v2_code_s3_v11_r1dev_f5layout.tar.zst sha256 5333ddb64e4799e3d08c2ba82364fc7cda89abf955f8cdf431b605df8ff1c9fa; job-log staging check ok; switches --bundle-vis-placement user_turn --bundle-vis-markers on --bundle-mrope native
- provenance native ruling: line sha256 e66a9d66d0c169042d4a6275c39a7f5a995d5ebb4d40c101c5a7a54c9d8f83e1; v3s manifest dcb6d27bb92ffaa28e971e8996a7836369d8784f1b874351e2897f9229331399
- disclosure (S3NN_NATIVE_BINDING_RULING): the second candidate read on R1-dev; the first (v12b_native) got outcome 3 on 2026-12-03 and its verdict and per-family R1-dev numbers were known while this checkpoint was trained and screened; every GATE_V3.md threshold unchanged
- note: the R0-dev screen used the gate's slot subset as a pass filter (N3_SLOT); the official slot attempt below is not independent of that selection
- provenance B1' choice inputs: --b1p-r0dev-micro lr2e-6_primary=52.8308 --b1p-r0dev-micro lr2e-6_secondary=48.8474 --b1p-r0dev-micro lr1e-5_primary=39.6911 --b1p-r0dev-micro lr1e-5_secondary=24.4306 --b1p-export-sha lr1e-5=265c5fd81c24b0c9dc6fc992c155d44a00330064d54945aa24c8466ab61a2f9f; R0-dev receipts lr2e-6_primary=b18dc544498435aff85d46f27e350c26af6b73b8f48c93c9cface97b06c3fae6 lr2e-6_secondary=c1082aa0fd6c53bdb89b699db3e546ef5e2e79ed92514e749620230bca292874 lr1e-5_primary=ad7adbbdfeef13e2073feac9298a1fd714ef15130d750947e87192f2701b6617 lr1e-5_secondary=c93398c502c36d0e973cb9e8de32db9e0cdddf56a0649d87e002960156b41218; ruling none
- note: - candidate: registration note records 4 shard(s) (S3NN_NATIVE_BINDING_RULING (4))
- note: v12b: no objects under gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/v12b_c0cb4050
- note: b1p_lr2e-6_secondary: no objects under gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/eval_r1dev/r1dev_lr2e-6_secondary
- note: b1p_lr1e-5_primary: no objects under gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/eval_r1dev/r1dev_lr1e-5_primary
- note: b1p_lr1e-5_secondary: no objects under gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/eval_r1dev/r1dev_lr1e-5_secondary
- geometry attempts for sha e58af63c1efccd3e: s3nn_e58af63c; slot attempts: s3nn_native_slot_a1 (A3.2: the first PASS or FAIL bound to this candidate counts)

# T4(iii) geometry non-regression, v2.1 (design 377-393 as amended by addendum A1)

- tolerances read from /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r0dev_eval/code/spatial_v2/eval_g3_gate.py: rot 0.5 deg, absrel 0.005, delta1 0.005
- rule A1.1: fail iff worse_by > a, a = min(max(tol, 2 x SE), 2 x tol); SE = bootstrap SE of the mean paired per-unit difference (10000 resamples, seed 20261201); no fallback for missing per-unit values (A1.4)
- candidate: label s3nn_e58af63c job 180078 body gate_job_body_v2_1 bundle e58af63c1efccd3e... K1 clips 53 (per-clip yes) Hab90 frames 100 (per-episode yes) heads_trained True
- v11: label v11_9d0dbf45 job 178441 body gate_job_body_v2_1 bundle 9d0dbf456b7ee47e... K1 clips 53 (per-clip yes) Hab90 frames 100 (per-episode yes) heads_trained True

| metric | tol | candidate | v1.1 | worse by | SE (boot / analytic, n) | SE source | allowance a | verdict |
|---|---:|---:|---:|---:|---|---|---:|---|
| k1_rot_med_deg | 0.5 | 9.17630 | 9.05655 | +0.119751 | 0.091123 / 0.090886, n=53 | paired per-clip | 0.500000 | PASS |
| k1_absrel | 0.005 | 0.11398 | 0.11421 | -0.000223 | 0.000887 / 0.000890, n=53 | paired per-clip | 0.005000 | PASS |
| k1_delta1 | 0.005 | 0.89441 | 0.89479 | +0.000384 | 0.001516 / 0.001525, n=53 | paired per-clip | 0.005000 | PASS |
| hab90_fovfix_absrel | 0.005 | 0.22204 | 0.21760 | +0.004440 | 0.002204 / 0.002253, n=20 | paired per-episode | 0.005000 | PASS |
| hab90_fovfix_delta1 | 0.005 | 0.64330 | 0.64901 | +0.005710 | 0.005440 / 0.005523, n=20 | paired per-episode | 0.010000 | PASS (fails v2's tolerance-only rule; passes on the noise allowance) |

Latency (K1 batch-1 p95 ms, reported, not gated; design 389; script limit 150.0): candidate 138.05, v11 145.94

T4(iii) v2.1: PASS
verdict written to /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/n3_gate/verdict_v3s_s3nn_native/20261203T203112Z/geom_verdict_attempt1.json
- geometry attempt 1 (s3nn_e58af63c): PASS
- provenance geometry: attempt 1 (s3nn_e58af63c) PASS; inputs sha256 acf370925cd0742e2036dda8fbae60945f3877a210b1d811fae8ea8e5fdb75fe
# T4(iv) slot use (design 395-398)

- candidate: label s3nn_native_slot_a1 job 180091 bundle e58af63c1efccd3e... n=1000 acc none 53.39 shuffle 52.19 drop 1.2 pp; subset sha 9c2a88dfd1fcfd16... seed 0 source bundle
- v11: label v11_9d0dbf45 job 178397 bundle 9d0dbf456b7ee47e... n=1000 acc none 43.71 shuffle 41.99 drop 1.72 pp; subset sha 9c2a88dfd1fcfd16... seed 0 source bundle

Rule: candidate drop +1.2000 >= v1.1 drop +1.7200 - 2.0 = -0.2800 -> PASS
Reported, not gated (design 397): absolute drop >= 10.0 pp: candidate +1.20 (misses), v11 +1.72 (misses)
  candidate drop by split: {'r0_dev': 1.2}
  v11 drop by split: {'r0_dev': 1.72}

T4(iv): PASS
verdict written to /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/n3_gate/verdict_v3s_s3nn_native/20261203T203112Z/slot_verdict_attempt1.json
- slot attempt 1 (s3nn_native_slot_a1): PASS
- provenance slot: attempt 1 (s3nn_native_slot_a1) PASS; summary sha256 2ace54f330e5346361fb9d9d609202c821c4fa6543636b54dd22bedff3798227

# Gate read-out v3 (stage/gate_v3/GATE_V3.md): candidate = s3nn_native

- scorer: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r1dev/code/spatial_v2/eval_7bench_qa.py sha256 efcce1f6380c6b4f... OK
- manifest: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r1dev/set/r1_dev.jsonl sha256 0d233c9adfc50a0d... OK; items 10446, rooms 58
- composition constants vs manifest: all match V4.1

## Inputs

- provenance candidate: gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/s3nn_native_e58af63c/eval7_receipts_r1dev_s3nn_native_e58af63c_20261203.tar tar sha256 a9ec013b7e46fa75fca09ac2b58340061b29644188917f4331f10807806782c3 predictions sha256 e9c37d0c80101b48b66d130879fb8d5121be976cc331b813feb7f76d729b4573; one job log: DONE for gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/s3nn_native_e58af63c and Bundle SHA-256 verified e58af63c1efccd3e...
- provenance candidate configuration: every shard receipt records builder_kwargs {"mrope_mode": "native", "num_views": 16, "vis_markers": "on", "vis_placement": "user_turn"}; code build 5333ddb64e4799e3... bound by the verdict shell
- provenance v11: gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/v11_9d0dbf45_r2/eval7_receipts_r1dev_v11_9d0dbf45_adv_20261202.tar tar sha256 f54d1f6d2fb7f9624942b72261c70d363468032c01ecf4189e0bd2636364b41c predictions sha256 5f5c92abd73ae1e3a886773799a9d4202fa4b1920d6e5113d2008e69ab4c0df2
- provenance b0: gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/b0_prefill32/eval7_receipts_r1dev_b0_prefill32_20261202.tar tar sha256 071dc8438faba4075b16f6cd0962508b5a6633861354ed46bb9bd9d449c0c7e5 predictions sha256 f07e72d6a6b3ade5909c49a56da4998afb61daea20d15a24fd4ec434b00263e7
- provenance b1p_lr2e-6_primary: gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/eval_r1dev/r1dev_lr2e-6_primary/eval7_receipts_b1prime_v1_eval_r1dev_lr2e-6_primary.tar tar sha256 8612fbbd8ea41f77ac1749b706e507a39129202d0ed3e8cef1bcb790a8dc238d predictions sha256 b7e81c37f067bde9ccb1ebfc4f25f4232d545758a6fdeab8ecae53f50c5e0ab6
- provenance attestation: sha256 271f886a6ae08a9cadb8d873b368d3863ada28a055ea123a8777f5ae7628a793; OK
- provenance b1p_lr2e-6_primary binding: OK: one job log: B1P_STAGE_OK sha256=1aaaf5c31046... and DONE: gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/eval_r1dev/r1dev_lr2e-6_primary/merged_receipt.json
- candidate (s3nn_native): identity e58af63c1efccd3e... | source bundle | n=10446 | re-score mismatches: 0 | unparsed 0 | macro 53.9934 micro 52.3291
- v11 (v1.1): identity 9d0dbf456b7ee47e... | source bundle | n=10446 | re-score mismatches: 0 | unparsed 0 | macro 44.1442 micro 45.0948
- b0 (B0): identity 017d6fcd99c21be1... | source hf_baseline | n=10446 | re-score mismatches: 0 | unparsed 9 | macro 44.1266 micro 42.8777
- b1p_lr2e-6_primary (B1' lr2e-6_primary): identity 2ecaebaba084aadf... | source hf_baseline | n=10446 | re-score mismatches: 0 | unparsed 2 | macro 52.7873 micro 53.2299
- B1' R0-dev micro scores (V2.1): {'lr2e-6_primary': 52.8308, 'lr2e-6_secondary': 48.8474, 'lr1e-5_primary': 39.6911, 'lr1e-5_secondary': 24.4306}; B1'-LL = lr2e-6_primary, B1'-CR = lr2e-6_primary (the same reading)
- matched-control attestation (V2.0): OK (weights e58af63c1efccd3e...; both stages on B1' rows; design reports/design_qa_native_retrain.md (7f3a08fc1cca); training finished 2026-12-03 12:26:13 EST; attested by lane spatial_v2_v11/n3_to_gate (Claude Code on trinity-2-18), 2026-12-03)
- B1' lr2e-6_primary: OK (one job log: B1P_STAGE_OK sha256=1aaaf5c31046... and DONE: gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/eval_r1dev/r1dev_lr2e-6_primary/merged_receipt.json) [required by V2.1]

## T3 habit checks (V4; gold-centred bands; a failure blocks the seal)

| check | statistic | band | candidate | v11 | b0 | b1p_lr2e-6_primary |
|---|---|---|---|---|---|---|
| T3(a) | counting share {1} | 0.00-15.00 | 7.67 PASS | 0.50 PASS | 16.50 FAIL (above) | 7.84 PASS |
| T3(a) | counting share {2} | 34.01-64.01 | 52.64 PASS | 1.82 FAIL (below) | 39.85 PASS | 52.64 PASS |
| T3(a) | counting share {3-4} | 17.59-47.59 | 19.39 PASS | 0.25 FAIL (below) | 23.68 PASS | 25.33 PASS |
| T3(a) | counting share >=5 | 3.40-33.40 | 20.30 PASS | 97.28 FAIL (above) | 14.27 PASS | 14.11 PASS |
| T3(a) | counting share in no stratum | 0.00-15.00 | 0.00 PASS | 0.17 PASS | 5.69 PASS | 0.08 PASS |
| T3(b) | letter A share | 27.06-37.06 | 31.16 PASS | 39.23 FAIL (above) | 24.53 FAIL (below) | 32.79 PASS |
| T3(b) | letter B share | 27.06-37.06 | 32.66 PASS | 34.36 PASS | 47.17 FAIL (above) | 31.16 PASS |
| T3(b) | letter C share | 16.47-26.47 | 22.88 PASS | 15.48 FAIL (below) | 17.86 PASS | 22.32 PASS |
| T3(b) | letter D share | 9.41-19.41 | 13.30 PASS | 10.92 PASS | 10.30 PASS | 13.73 PASS |
| T3(b) | letters the item does not offer | 0.00-1.00 | 0.00 PASS | 0.00 PASS | 0.05 PASS | 0.00 PASS |
| T3(c) | room size (exempt; uncovered) | exempt | 13.25 EXEMPT | 11.18 EXEMPT | 12.00 EXEMPT | 12.25 EXEMPT |
| T3(d) | object size median (cm) | 25.50-102.00 | 45.30 PASS | 28.80 PASS | 45.00 PASS | 46.20 PASS |
| T3(d) | object size share < 25 cm | 7.30-37.30 | 24.06 PASS | 23.04 PASS | 27.28 PASS | 16.96 PASS |
| T3(d) | object size share >= 2 m | 0.00-29.19 | 18.89 PASS | 18.25 PASS | 10.41 PASS | 18.99 PASS |
| T3(e) | hard: front-left + front-right share | 42.09-72.09 | 59.95 PASS | 68.10 PASS | 98.64 FAIL (above) | 57.84 PASS |
| T3(e) | medium: 'back' share | 12.71-42.71 | 29.22 PASS | 27.33 PASS | 1.58 FAIL (below) | 24.40 PASS |
| T3(f) | absolute distance median (m) | 0.93-3.72 | 1.39 PASS | 1.47 PASS | 1.60 PASS | 1.50 PASS |

Inputs per check (candidate):
- T3(a) counting share {1} [V4.1; design 324]: 7.67 -> PASS; 93/1212 items (gold 0.00%); parsed-only 7.7% of 1212; parsed outside every stratum 0; unparsed 0
- T3(a) counting share {2} [V4.1; design 324]: 52.64 -> PASS; 638/1212 items (gold 49.01%); parsed-only 52.6% of 1212; parsed outside every stratum 0; unparsed 0
- T3(a) counting share {3-4} [V4.1; design 324]: 19.39 -> PASS; 235/1212 items (gold 32.59%); parsed-only 19.4% of 1212; parsed outside every stratum 0; unparsed 0
- T3(a) counting share >=5 [V4.1; design 324]: 20.30 -> PASS; 246/1212 items (gold 18.40%); parsed-only 20.3% of 1212; parsed outside every stratum 0; unparsed 0
- T3(a) counting share in no stratum [V4.1; A4.6]: 0.00 -> PASS; 0/1212 items (gold 0.0%): parsed outside every stratum 0 (0 distinct values), unparsed 0
- T3(b) letter A share [V4.1; design 337]: 31.16 -> PASS; 1954/6271 lettered items (option-count rate 32.0589%, gold 32.26%); parsed-only 31.2%
- T3(b) letter B share [V4.1; design 337]: 32.66 -> PASS; 2048/6271 lettered items (option-count rate 32.0589%, gold 31.27%); parsed-only 32.7%
- T3(b) letter C share [V4.1; design 337]: 22.88 -> PASS; 1435/6271 lettered items (option-count rate 21.4705%, gold 22.15%); parsed-only 22.9%
- T3(b) letter D share [V4.1; design 337]: 13.30 -> PASS; 834/6271 lettered items (option-count rate 14.4116%, gold 14.32%); parsed-only 13.3%
- T3(b) letters the item does not offer [V4.1; design 338]: 0.00 -> PASS; 0/6271 lettered items; no letter read 0
- T3(c) room size (exempt; uncovered) [design 344]: 13.25 -> EXEMPT; predicted median m2 over 58/58 parsed (gold median 15.76); enters T4
- T3(d) object size median (cm) [V4.1; design 347]: 45.30 -> PASS; median of 1085/1085 parsed (gold 51.0 cm)
- T3(d) object size share < 25 cm [V4.1; design 348-349]: 24.06 -> PASS; 261/1085 items (gold 22.30%); parsed-only 24.1% of 1085
- T3(d) object size share >= 2 m [V4.1; design 348-349]: 18.89 -> PASS; 205/1085 items (gold 14.19%); parsed-only 18.9% of 1085
- T3(e) hard: front-left + front-right share [V4.1; design 353-354]: 59.95 -> PASS; 795/1326 items (gold 57.09%); parsed-only 60.0% of 1326
- T3(e) medium: 'back' share [V4.1; design 353-354]: 29.22 -> PASS; 388/1328 items (gold 27.71%); parsed-only 29.2% of 1328
- T3(f) absolute distance median (m) [V4.1; design 358]: 1.39 -> PASS; median of 1820/1820 parsed (gold 1.86 m)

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

- T4(i) gain [V3.1; design 362]: registry macro 53.9934 - v1.1 44.1442 = +9.8492 (need >= +1.0) -> PASS; unrounded +9.849184; room-level SE 0.84, 95% interval [+8.19, +11.53] (reported, not gated); item-level SE 0.70, interval [+8.47, +11.22]; room draws retained 10000/10000
  - without room size (8 families, reported): +7.6751 [+6.20, +9.15]; room size's own term (covariance excluded) is 0.40 of the macro's bootstrap variance
- T4(ii) per-family floors [V3.2-V3.3; A2]: a = min(max(m, 2 x SE), 9), m = ceil(3.7 x sqrt(80/n)), SE = room-level bootstrap SE (10000 room resamples, seed 20261202); room size has no B0 floor

| family | n | m | candidate | v1.1 floor: diff (unrounded), SE room (item), a, verdict | B0 floor: diff (unrounded), SE room (item), a, verdict | verdict |
|---|---:|---:|---:|---|---|---|
| obj_appearance_order | 1143 | 1 | 58.01 | +7.26 (+7.2616), 2.06 (1.48), 4.13, PASS | +9.54 (+9.5363), 2.38 (1.68), 4.77, PASS | PASS |
| object_abs_distance | 1820 | 1 | 37.86 | +2.03 (+2.0330), 0.91 (0.80), 1.81, PASS | +3.18 (+3.1758), 1.12 (0.93), 2.25, PASS | PASS |
| object_counting | 1212 | 1 | 54.34 | +37.13 (+37.1287), 2.41 (1.62), 4.82, PASS | +11.10 (+11.0974), 1.42 (1.32), 2.84, PASS | PASS |
| object_rel_direction_easy | 1328 | 1 | 63.93 | +3.77 (+3.7651), 2.00 (1.55), 4.00, PASS | +14.01 (+14.0060), 2.50 (1.79), 5.00, PASS | PASS |
| object_rel_direction_hard | 1326 | 1 | 44.72 | +2.26 (+2.2624), 1.57 (1.63), 3.13, PASS | +16.67 (+16.6667), 2.06 (1.76), 4.12, PASS | PASS |
| object_rel_direction_medium | 1328 | 1 | 52.79 | -4.22 (-4.2169), 1.43 (1.59), 2.86, FAIL | +14.46 (+14.4578), 2.31 (1.89), 4.61, PASS | FAIL |
| object_rel_distance | 1146 | 1 | 58.90 | +4.97 (+4.9738), 1.54 (1.34), 3.08, PASS | +7.07 (+7.0681), 1.54 (1.45), 3.09, PASS | PASS |
| object_size_estimation | 1085 | 2 | 55.57 | +8.19 (+8.1935), 1.25 (1.10), 2.49, PASS | -0.14 (-0.1382), 1.18 (1.19), 2.37, PASS | PASS |
| room_size_estimation | 58 | 5 | 59.83 | +27.24 (+27.2414), 4.81 (4.87), 9.00, PASS (58 items, one per room: a collapse guard (V3.3)) | +12.93 (+12.9310), 5.51 (5.58), 9.00, reported only (uncovered) | PASS |

T4(ii) v3: FAIL on object_rel_direction_medium (v1.1 floor)
- Flag [V3.6; design 400]: micro 52.3291 - B0 42.8777 = +9.4515 (macro diff +9.8668) -> no flag

## T4(v) matched control [V2]

| family | candidate | B1' lr2e-6_primary | diff | room SE |
|---|---:|---:|---:|---:|
| obj_appearance_order | 58.01 | 61.68 | -3.67 | 2.03 |
| object_abs_distance | 37.86 | 38.70 | -0.84 | 0.83 |
| object_counting | 54.34 | 53.84 | +0.49 | 1.02 |
| object_rel_direction_easy | 63.93 | 64.08 | -0.15 | 1.36 |
| object_rel_direction_hard | 44.72 | 45.70 | -0.98 | 1.51 |
| object_rel_direction_medium | 52.79 | 57.08 | -4.29 | 1.20 |
| object_rel_distance | 58.90 | 58.64 | +0.26 | 1.38 |
| object_size_estimation | 55.57 | 54.16 | +1.41 | 1.14 |
| room_size_estimation | 59.83 | 41.21 | +18.62 | 4.66 |

- T4(v) vs B1' lr2e-6_primary [V2.2-V2.7]: TRAILS: macro D +1.2061 (unrounded +1.2061), 95% room interval [-0.246, +2.645], half-width 1.446 (percentile [-0.246, +2.605], SE 0.728); item-level: SE 0.644; the campaign's own computation: D +1.206088, seed-0 interval [-0.049, +2.478]; micro D -0.9008, room interval [-1.966, +0.153] (item-level SE 0.413); without room size: macro -0.9708 [-2.059, +0.107] (campaign -0.970738 [-1.792, -0.154]), micro -1.0098 [-2.075, +0.046]; room size's own term is 0.51 of the macro variance; room draws retained 10000/10000; the most influential room moves the macro difference by 0.279 when dropped (not shown to be no more than 2 points below, without room size) ROOM-SIZE NOTE: with room size MATCHES, without it TRAILS; the less favourable counts

T4(v): TRAILS (BEATS: D > +1.0 and both lower bounds > 0; MATCHES: both lower bounds > -2.0 and not a LOSS (D < -1.0 with the room-level or the seed-0 item interval below 0); each with and without room size, the less favourable counting; over ['lr2e-6_primary'], a TRAILS against any reading decides)
- Diagnostic (V2.6): B1' lr2e-6_primary - B0: macro +8.66 [+6.35, +10.97], micro +10.35 [+8.43, +12.26]
- Diagnostic (V2.6): B1' lr2e-6_primary - v1.1: macro +8.64 [+6.81, +10.50], micro +8.14 [+6.59, +9.68]

- T4(iii) geometry [V3.4, A1]: PASS (/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/n3_gate/verdict_v3s_s3nn_native/20261203T203112Z/geom_verdict_attempt1.json)
- T4(iv) slot use [V3.5]: PASS (/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/n3_gate/verdict_v3s_s3nn_native/20261203T203112Z/slot_verdict_attempt1.json)
  - slot-shuffle drop +1.20 pp: at least 1.0 pp (reported, not gated; a geometry sentence also needs its item and scene-clustered intervals to exclude 0 and N3's wrong-scene loss >= 1.0 macro with intervals excluding 0, S3NN_NATIVE_CLAIM_RULING; this tool decides neither)

## Outcome -> action [V5.1]

OUTCOME: 3 DO NOT SEAL: habit, score or matched control: T3, T4(i) or T4(ii) fails, or T4(v) TRAILS, while neither T4(iii) nor T4(iv) fails (failed: ['T4(ii) (object_rel_direction_medium (v1.1 floor))', 'T4(v) TRAILS'])
- Action: Do not seal. Diagnose on R0-dev. No automatic retraining. v1.1 stays the reference unless the orchestrator rules otherwise; no benchmark read and no fine-tune starts from the candidate.
- Second candidate (S3NN_NATIVE_BINDING_RULING): this candidate is the second one registered for R1-dev in this campaign. The first, v12b_native (v1.2b weights read with the native layout), got outcome 3, do not seal, on 2026-12-03 (logs/v12b_native/verdict_v3n_v12b_native/20261203T063657Z/verdict.md); its verdict and its per-family R1-dev numbers were known while this checkpoint was trained and when it was screened on R0-dev. Its recipe and its R0-dev screen were fixed before that verdict (reports/design_qa_native_retrain.md section 3); N3_WEAK_CLAIM_SCREEN_RULING was written after it. Every threshold of GATE_V3.md is unchanged. Over two reads, a candidate that truly ties the control shows BEATS on at least one with nominal probability at most about 0.05.
- Inference configuration: trained on the backbone's native input layout and read through the bundle reader with the same layout (evaluator build 5333ddb64e4799e3..., --bundle-vis-placement user_turn --bundle-vis-markers on --bundle-mrope native); the bundle's declared vis_layout is not read by that build, the switches carry the layout
- Two readers: the difference against the control is measured between two readers (this bundle reader; the control's HF native reader), whose residual on the control's own weights was +0.19 [-0.17, +0.57] macro on R0-dev (F5 r1)
- Slot use: the R0-dev screen used the gate's 1,000-item slot subset as a pass filter (N3_SLOT), so the official slot attempt is not independent of this candidate's selection
- Room size on R0-dev: room size alone contributed most of the screen's +1.56 macro difference against the control (+12.24 on its 98 items); the gate counts the less favourable of its results with and without room size (V2.7)
