# E05 v3n draw rule: notice to the data lane (from lane design_s3_redo_v2, 2026-12-01 ~10:30Z)
Every number here comes from our own candidate pools (`mine_c24`, hash-order prefixes) or from E05 v2. None comes from an evaluation set. Row targets stay as they are: T = 464 for each new family.

**One procedure, used for every draw below.** The input is a family's verified-pass rows with exact values, a target T, and the strata listed for that family.
1. Let n_s be the number of verified passes in stratum s. Find the largest integer q with sum_s min(n_s, q) <= T, and set quota_s = min(n_s, q).
2. Let R = T - sum quota_s. Give one extra row to each stratum with n_s > q, in the listed stratum order, until R = 0.
3. In each stratum, take the quota_s rows with the lowest sha256(row_id), which is pool order.
4. If sum n_s < T, take every row and report the shortfall. Never duplicate or upsample a row.
5. Write `selected_<family>.txt` with row ids in sha256 order, plus a table giving stratum, n_s, quota_s and distinct captures.

**count_natural.** The strata are one per doubling of the count: {1}, {2}, {3-4}, {5-8}, {9-16}, {17+}.
- Why: 1,679 of the 2,668 candidate pairs (63%) have count 1. Under whole-visual masking (25% of samples) the LM learns a family's answer marginal as its fallback, so natural draws would plant a "1" habit. Count 1 stays in, because the templates ask for a deduplicated multi-view count and one object seen in many views is a valid, informative case of that task. Equal rows per doubling is the scale-free prior for a positive magnitude: it favours no magnitude and drops none.
- Expected marginal: about one fifth each at 1, at 2, at 3-4 and at 5-8, plus every verified row at 9-16 (about 11%) and at 17+ (about 3%). The median is 3, no single value goes above about 22%, and about 36% of targets are 5 or more.
- Verification shortcut: verify {5-8}, {9-16} and {17+} in full. {1}, {2} and {3-4} never need more than 160 passes each.

**object_size_natural.** The strata are by longest side, in metres: [0,0.25), [0.25,0.5), [0.5,1), [1,2), [2,inf). The rule and the reason are the same as for counts.
- The pool has no point mass (its largest doubling holds 31%), so the marginal changes little: every verified object under 25 cm is taken (69 candidates, 4% of the pool, become about 15%), each other stratum gets about one fifth, and the median sits near 0.8-1 m.
- Units stay as mined. Verify [0,0.25) in full; each other stratum needs at most 120 passes.

**Lettered families with a fixed option set.** Uniform letters do not prevent a habit on the option text.
- In the pools' hash prefix, "front" is 57% of mc_rel_direction quadrant answers, and front-left plus front-right are 77% of its diagonal answers. "forward" is 36% of mc_camera_motion translation answers.
- Draw mc_rel_direction with strata (frame, correct label) and mc_camera_motion with strata (kind, correct label): 8 strata each, 58 rows per stratum. Verify in hash order, but skip any candidate whose stratum already holds its quota of passes. Camera rows need no visual check, so redraw them directly.
- Then assign letters as now: merge the draw, sort it by sha256(row_id), and give the i-th row "ABCD"[i % 4], which leaves 116 rows per letter.
- mc_rel_distance, mc_appearance_order and mc_relative_size answer with object names or orders, so they take no strata.

**Kept E05 v2 families: balance chiral_direction by adding rows, and hold each family's size.**
- Why: outside the 30 dev_twins scenes, toward answers are front 55.9% and back 4.6% (460 rows), and away answers are back 57.7% and front 5.4% (447 rows). That skew is a shortcut readable from the words toward/away. The only argument for leaving it is the gains it came with, which is not admissible, and dropping rows until the labels balance would delete about 80% of each family.
- Strata are the four labels; the targets are 460 (toward) and 447 (away). The pool is the kept rows outside dev_twins plus new rows from the E05 v2 chiral generator path (`pilot0_runner`). New rows use the same `facing_direction` templates (index by hash), op `ego_polar_quadrant`, spacing >= 0.6 m, margin >= 15 degrees and the two-model visual consensus, and come only from guard-clean K1 training captures, never from dev_twins scenes, their siblings or R0 rooms.
- Within a stratum, take kept rows first and then new rows, each in hash order.
- About 290 new rows are needed. Mine triples whose toward label is back (~94), left (~31) or right (~17); each triple's mirrored away row is front, right or left, which fills away's short strata (~88, ~33, ~26). About 142 front rows (toward) and about 146 back rows (away) leave. Rows on the dev_twins scenes stay verbatim, because Stage-3 drops them itself.
- Cost: the direction dose is unchanged. Whatever part of the earlier direction gain came from the shortcut will be lost, and that part is not geometry.
- Deadline: this addition must not delay the file. Ship at your current ETA with whatever new rows have passed, and the procedure gives the closest balance available.
- The other kept families stay verbatim. In relative_size_neighbor_guard the answer is the first-named object 51% of the time, and the remaining kept families have continuous answers.

**Add to T0 (report all of these; fail only on the bounds shown).**
- The per-stratum tables, the residual chiral label shares, and two blind baselines: the best constant answer's accuracy per family, and for count_natural the leave-one-out accuracy of predicting the count from the category word alone.
- Fail if count_natural's largest single-value share is above 25%, or if any option-text share in the stratified lettered families misses 25% by more than one row, unless that stratum is reported exhausted.
- On the model side, the design's T3 compares prediction shares per count stratum, per size stratum and per option text with the development set's own gold shares, in both directions. Those thresholds live in the design and are not needed here.
