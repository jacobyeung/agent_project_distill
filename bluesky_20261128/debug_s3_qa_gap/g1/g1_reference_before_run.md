# G1 read-out: Stage-2 parent vs sealed Stage-3 on the fixed slice

Slice: vsi5130 1,330 items (fixed K per category, answer-blind sha256 order) + dsi 1,000 (full). Slice macro = mean over the slice's categories of the official per-question score (not the official full-set number).

| vsi5130 category | n | NEW | B0b | B0r | B1b |
|---|---:|---:|---:|---:|---:|
| obj_appearance_order | 120 | 75.8 | 63.3 | 63.3 | 69.2 |
| object_abs_distance | 150 | 45.4 | 39.1 | 39.3 | 48.1 |
| object_counting | 200 | 16.3 | 55.1 | 55.6 | 63.6 |
| object_rel_direction_easy | 80 | 71.2 | 57.5 | 53.8 | 90.0 |
| object_rel_direction_hard | 100 | 62.0 | 46.0 | 45.0 | 60.0 |
| object_rel_direction_medium | 100 | 64.0 | 53.0 | 56.0 | 78.0 |
| object_rel_distance | 150 | 58.7 | 54.0 | 53.3 | 65.3 |
| object_size_estimation | 200 | 55.4 | 67.2 | 66.8 | 68.2 |
| room_size_estimation | 150 | 22.4 | 55.7 | 56.3 | 51.8 |
| route_planning | 80 | 31.2 | 35.0 | 35.0 | 41.2 |
| **slice macro** | 1330 | 50.24 | 52.59 | 52.45 | 63.55 |
| **dsi official macro** | 1000 | 39.36 | 44.10 | 43.88 | 41.80 |

| answer statistic (vsi5130 slice) | NEW | B0b | B0r | B1b |
|---|---:|---:|---:|---:|
| counting answers >= 5 (%) | 96.0 | 7.5 | 7.0 | 7.5 |
| counting modal answer (value, n) | (5.0, 143) | (2.0, 102) | (2.0, 103) | (2.0, 141) |
| room size median (m2) | 6.25 | 14.00 | 14.00 | 17.60 |
| object size answers < 30 (%) | 28.0 | 6.5 | 6.5 | 6.5 |
| vsi5130 MC: share of letter A (%) | 36.0 | 26.5 | 26.2 | 23.2 |
| dsi: share of letter A (%) | 35.9 | 16.4 | 16.9 | 13.5 |

| identical parsed answers (%) | vsi5130 slice | dsi |
|---|---:|---:|
| NEW = B0b | 28.1 | 59.5 |
| NEW = B0r | 28.2 | 59.2 |
| B0b = B0r | 92.0 | 97.4 |
| NEW = B1b | 28.8 | 44.2 |
