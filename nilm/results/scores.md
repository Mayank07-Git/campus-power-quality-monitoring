# NILM model: scores

All scores are from real steps. Training uses synthetic variations of the real tests.

Real tests: 95 steps on 22 Dec 2026 (5 meters), 24 usable steps on 19 Nov 2026 (R3105).

| Model | Place not seen in training (22 Dec) | Other day (19 Nov) |
|---|---|---|
| Random forest | 82 of 90 (91%) | 24 of 24 (100%) |
| k-nearest neighbours (k=5) | 81 of 90 (90%) | 24 of 24 (100%) |
| Logistic regression | 85 of 90 (94%) | 24 of 24 (100%) |

k-means (3 groups, without labels): 81 of 95 steps (85%) fall into a group of their own type.

## Confusion matrix, random forest, place not seen in training

| True | heater | lights | projector |
|---|---|---|---|
| heater | 42 | 0 | 0 |
| lights | 4 | 40 | 4 |

What the forest looks at: h_ratio 33%, q_ratio 28%, log_dp 19%, share 10%, n_ph 9%.

## Limits

- One kettle, one projector room. The projector is trained but not tested in a second room.
- 5 of the 34 switches logged on 19 Nov were not matched to a step; 5 more are left out, the reason is in `lab_steps.csv` (column skip).
- Not yet checked: how many of the names given on a normal lecture day are right.
