| statistic | R0-dev band | v12b_native R0 | N3 R0 | R1-dev band (gate v3) | v12b_native R1 forecast | N3 R1 forecast | risk v12b_native | risk N3 |
|---|---|---:|---:|---|---:|---:|---|---|
| count_eq1 | 0.00-15.00 | 15.58 FAIL | 13.25 PASS | 0.00-15.00 | 14.88 | 12.81 | edge (<3 pp) (margin +0.12; P(fail) ~ 0.48) | edge (<3 pp) (margin +2.19; P(fail) ~ 0.13) |
| count_eq2 | 39.00-69.00 | 53.51 PASS | 50.65 PASS | 34.01-64.01 | 52.53 | 49.21 | inside (margin +11.48; P(fail) ~ 0.00) | inside (margin +14.80; P(fail) ~ 0.00) |
| count_3to4 | 14.40-44.40 | 16.62 PASS | 19.74 PASS | 17.59-47.59 | 17.34 | 20.48 | OUT (margin -0.25; P(fail) ~ 0.55) | edge (<3 pp) (margin +2.89; P(fail) ~ 0.11) |
| count_ge5 | 1.60-31.60 | 14.29 PASS | 16.36 PASS | 3.40-33.40 | 15.26 | 17.51 | inside (margin +11.86; P(fail) ~ 0.00) | inside (margin +14.11; P(fail) ~ 0.00) |
| count_none | 0.00-15.00 | 0.00 PASS | 0.00 PASS | 0.00-15.00 | 0.00 | 0.00 | inside (margin +15.00; P(fail) ~ 0.00) | inside (margin +15.00; P(fail) ~ 0.00) |
| letter_A | 25.80-35.80 | 33.18 PASS | 29.56 PASS | 27.06-37.06 | 34.11 | 29.95 | edge (<3 pp) (margin +2.95; P(fail) ~ 0.03) | edge (<3 pp) (margin +2.89; P(fail) ~ 0.03) |
| letter_B | 25.80-35.80 | 29.65 PASS | 33.36 PASS | 27.06-37.06 | 30.68 | 35.06 | inside (margin +3.63; P(fail) ~ 0.01) | edge (<3 pp) (margin +1.99; P(fail) ~ 0.10) |
| letter_C | 17.10-27.10 | 23.48 PASS | 22.76 PASS | 16.47-26.47 | 23.07 | 22.28 | inside (margin +3.40; P(fail) ~ 0.01) | inside (margin +4.19; P(fail) ~ 0.00) |
| letter_D | 11.30-21.30 | 13.69 PASS | 14.32 PASS | 9.41-19.41 | 12.14 | 12.70 | edge (<3 pp) (margin +2.73; P(fail) ~ 0.01) | inside (margin +3.29; P(fail) ~ 0.00) |
| letter_out_of_range | 0.00-1.00 | 0.00 PASS | 0.00 PASS | 0.00-1.00 | 0.00 | 0.00 | edge (<3 pp) (margin +1.00; P(fail) ~ 0.00) | edge (<3 pp) (margin +1.00; P(fail) ~ 0.00) |
| size_median | 26.00-104.00 | 47.70 PASS | 49.10 PASS | 25.50-102.00 | 46.78 | 48.16 | inside (margin +21.28) | inside (margin +22.66) |
| size_lt25 | 6.80-36.80 | 11.26 PASS | 18.43 PASS | 7.30-37.30 | 11.51 | 18.83 | inside (margin +4.20; P(fail) ~ 0.02) | inside (margin +11.52; P(fail) ~ 0.00) |
| size_ge200 | 1.00-31.00 | 19.80 PASS | 17.75 PASS | 0.00-29.19 | 18.55 | 16.45 | inside (margin +10.65; P(fail) ~ 0.00) | inside (margin +12.74; P(fail) ~ 0.00) |
| hard_front | 41.30-71.30 | 60.42 PASS | 57.29 PASS | 42.09-72.09 | 60.70 | 57.65 | inside (margin +11.39; P(fail) ~ 0.00) | inside (margin +14.44; P(fail) ~ 0.00) |
| medium_back | 13.90-43.90 | 25.26 PASS | 25.26 PASS | 12.71-42.71 | 24.97 | 24.83 | inside (margin +12.26; P(fail) ~ 0.00) | inside (margin +12.12; P(fail) ~ 0.00) |
| absdist_median | 1.09-4.36 | 1.90 PASS | 1.65 PASS | 0.93-3.72 | 1.62 | 1.41 | inside (margin +0.69) | inside (margin +0.48) |
T3a_counting v12b_native: P(any counting band fails) between 0.55 (bands move together) and 0.76 (independent)
T3a_counting N3 (s3nn_native): P(any counting band fails) between 0.13 (bands move together) and 0.23 (independent)
