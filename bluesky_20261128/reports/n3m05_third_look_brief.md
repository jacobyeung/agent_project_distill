# n3m05: should a third checkpoint be read on the holdout?

Prepared 2026-12-03, 8:00 pm PT, by lane `n3m05_gate_prep`. Nothing of n3m05 has been read on the holdout (R1-dev), and nothing is registered or submitted. **Every probability on this page is a rough planning estimate. None is a measured result.**

**What n3m05 is.** n3m05 is a merged checkpoint, not a newly trained one. It is N3, our second gate candidate, with its language model moved half-way toward the language model of the matched control (the plain QA fine-tune). Every other tensor is N3's, bit for bit. Half of n3m05's language model is therefore the control's own weights. **Comparing n3m05 with the control means comparing a model with one of its own two parents, not two independent models**, so part of any closeness to the control is built in. Any claim n3m05 earns is about this merged recipe, never about the geometry stages.

**Why it exists.** The frozen gate refused v12b_native and then N3 for the same two reasons. Their direction-medium accuracy fell below v1.1's floor, and they were not shown to be within 2 points of the control. n3m05 was built after both verdicts to repair direction medium.

**Development evidence** (development data only; 95% intervals clustered by room)

| measure | n3m05 | for comparison |
|---|---|---|
| direction medium, gain over N3 (DevDir-98: 6,782 items, 97 rooms) | +2.25 [+0.65, +3.86] | the rule needed ≥ +2.0 with a lower bound above 0: met |
| direction medium, minus the control (DevDir-98) | −1.72 [−3.47, +0.00] | N3: −3.98 [−6.25, −1.75] |
| overall score (macro) on R0-dev, minus the control (2,169 items) | +2.52 [+0.94, +4.01] | N3: +1.56 |
| slot-shuffle drop (the gate's bar: at least −0.28) | +2.28 [+1.07, +3.51] | N3: +1.20 |
| share of counting answers equal to "1" on R0-dev (ceiling 15.00%) | 15.32%, **fails** | the control: 15.58%, also fails |

**Dose curve** (strength = the share of the language model taken from the control)

| strength | medium gain over N3 | direction mean minus the control | R0-dev macro minus the control | "1" share | slot drop | development rule |
|---|---|---|---|---|---|---|
| 0.25 | +1.41 [−0.04, +2.83] | −1.45 | +2.73 | 14.03 | +0.79 | INCONCLUSIVE (gain too small; direction mean also fails) |
| **0.5 (n3m05)** | +2.25 [+0.65, +3.86] | −0.56 | +2.52 | 15.32 | +2.28 | INCONCLUSIVE (one habit band) |
| 0.75 | +3.40 [+1.39, +5.48] | −0.32 | +0.45 | 16.62 | +0.80 | INCONCLUSIVE (habit band) |

N3M05_DEV_RULING named strength 0.5 before any merge existed. The other two strengths were read on the same data before your decision. If n3m05 is read, its report must therefore say it was kept among three strengths on development data. Source: `DOSE_SUMMARY` in logs/merge_dose/status.txt (7:53 pm PT), which prefers no strength.

**What failed, and why that check predicts the holdout poorly.** Under the development rule fixed before n3m05 existed, n3m05 came out **INCONCLUSIVE**. Every clause passed except one: on R0-dev, n3m05 answered "1" on 15.32% of counting questions, against a ceiling of 15.00%. The holdout gate applies the same 15% ceiling. But on the holdout, every checkpoint read so far gave "1" far less often than on R0-dev:
- N3: 13.25% on R0-dev, 7.67% on the holdout;
- the control: 15.58% on R0-dev, 7.84% on the holdout;
- v12b_native: 15.58% on R0-dev, 8.25% on the holdout.

Our forecast method had put those three at 12.8–15.1%, too high by 5 to 7 points each time. Its raw forecast for n3m05 is 14.74%, about an even chance of failing. Shifted by the same past error, the forecast is 8.4%, and the chance of failing any of the modelled share bands (the two median bands are not modelled) falls to about 0.05–0.10. This is a sensitivity scenario, not a validated probability: the three past arms are related models read on the same rooms. To read n3m05 anyway is to set aside a rule we fixed ourselves. That is part of the decision.

**What the verdict could and could not support.** Every sentence about it must say four things: (1) it is the third checkpoint read on the holdout, read after two verdicts were known; (2) it is merged with one of its own parents; (3) strength 0.5 was kept among three on development data; (4) the development rule was INCONCLUSIVE, on a band the control also fails.
- **1S (seal, strong):** "a checkpoint whose language model averages Spatial-V2's and the control's weights is above the control by D points". This is unlikely, because it needs every lower bound above 0, and N3's ranged from −2.08 to −0.25.
- **1W (seal, weak):** "... no more than N points below the control", with a one-sided bound and never just "matches". This is the realistic good outcome. Manipulation and navigation fine-tuning would start from n3m05.
- **2 (geometry or slot fails):** no claim, and the merge line ends. This is unlikely: the geometry tensors are N3's, which passed, and the slot check measured +2.28 against a bar of −0.28.
- **3 (habit, score or control fails):** no claim, the merge line ends, and v1.1 stays the reference.

**Planning estimate for the two conditions N3 failed.** The model is `stage/n3m05_gate/third_look_n3m05.py`, the diagnosis lane's calculator unchanged.

| assumption | medium floor | within 2 of the control | both |
|---|---|---|---|
| the +2.25 holds exactly and nothing else moves | 0.72 | 0.92 | 0.72 |
| other families vary by sampling noise, and +2.25 itself is uncertain | 0.69 | 0.63 | 0.48 |
| as above, discounted because the fix was chosen for looking good | 0.61 | 0.61 | 0.42 |
| as row 2, and easy and hard also gain as measured (+2.52, +2.22) | 0.69 | 0.91 | 0.65 |
| as row 4, discounted for selection | 0.61 | 0.87 | 0.56 |
| for scale: a re-run of N3 with no real fix | 0.10 | 0.43 | 0.06 |

The calculator assumes the following. On the holdout, n3m05 scores N3's printed numbers plus its change from N3. Families n3m05 did not change vary at the room-level standard errors printed for N3 against the control. The families are independent. The calculator ignores two things: that n3m05's answers resemble the control's, which helps, and the habit bands. The table does not model the full gate (every other floor, the no-LOSS rule, the habit bands, geometry and slot) or the correlation between checks. It therefore gives no calibrated chance of a seal, only these per-condition scenarios.

**What a third read costs.** It is one more look at a holdout of 58 rooms that cannot be enlarged. For three tests fixed in advance, a model that truly ties the control would show "beats" by luck at least once with probability at most about 0.075. That bound does not apply here, because n3m05 was designed after we knew which family failed on the holdout. A pass supports only the merged-recipe sentence, and a failure ends the merge line. Compute is small: about 45 min on 4 GPUs (that block is busy until about 2:30 pm PT on 12-04), although the scheduler's test-only estimate for the 4-GPU form was 12-07 at 10:14 am PT; or about 3 h on 1 GPU, with an estimated start of 12-04 at 6:52 am PT, plus about 1 h for the geometry and slot checks.

**The alternative.** The trained fix S3M retrains Stage 3 from N2 with visual-prefix masking off (job 180155, held, about 4.9 hours on a 4-GPU block). Its development readings would come first, and any holdout read of it would also need your decision. The diagnosis lane withdrew its own odds of success after its cross-check, so no estimate exists for S3M. Its known risk is that it may stop using its slots. Reading n3m05 now and S3M later would make S3M the fourth look at the holdout.

**Your decision.** Reply "yes, read n3m05 once on R1-dev" or "no". The orchestrator records your exact words as a `USER_THIRD_LOOK_RULING` line. The verdict tool will not print a verdict without that line.
