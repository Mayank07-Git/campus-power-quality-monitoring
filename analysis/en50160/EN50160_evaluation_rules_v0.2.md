# EN 50160 evaluation rules for the power quality page
ITS Case Study 1, GM campus. Version 0.2, 28 Nov 2026. Owner: Kareem. For the team (Mayank builds the page from it).

**Decided by Kareem on 28 Nov 2026:** (1) limits of EN 50160:2010 + A1:2015; (2) 10 min intervals with a dip or swell stay in the voltage statistic, and the page shows how many there were; (3) a week is Monday 00:00 to Monday 00:00 German time (Europe/Berlin), and it gets a verdict only if ≥ 90 % of its intervals are valid.

Code: [`en50160_weekly.py`](en50160_weekly.py) in the same folder (DuckDB + Python, tested on synthetic data, see section 7).

Items marked **[DECIDED]** were confirmed by Kareem. Items marked **[GUESS]** are still proposals that nobody has confirmed. Items marked **[CHECK]** need a look into a document we have (standard, Janitza manual, ingest schema).

---

## 1. What this evaluation can and cannot claim

Our result is an **indicative, EN 50160-based assessment**, not a compliance statement. Three reasons, which should also be written on the PQ page and in the report:

1. **Wrong place.** EN 50160 describes the voltage at the *supply terminals* (the point where the grid operator hands over to the customer). Our five meters sit on internal sub-distributions of the GM building. What we measure includes the effect of the building's own loads and cables.
2. **Not IEC 61000-4-30 class A.** EN 50160 assumes class A measurement (gap-free 10/12-cycle values, aggregated to 10 s / 10 min with RMS, aligned to the clock, with flagging of dips/swells/interruptions). Our 10 min values are **arithmetic means of the meter's 1 s readings** (one reading per second, with small gaps), and harmonics are **means of ten 60 s snapshots**. See section 4.
3. **Short observation.** EN 50160 uses one week for most parameters and one year for frequency. We will have about 9–12 weeks by February.

Suggested wording for the page: *"Evaluation following the EN 50160 limits for LV networks, using 10 min averages of 1 s meter values (not IEC 61000-4-30 class A), measured at internal distribution boards. Indicative only."*

---

## 2. Rules per EN 50160 LV parameter

Un = 230 V (L-N, 4-wire LV system). "Week" = Monday 00:00 to Monday 00:00, Europe/Berlin **[DECIDED]**. Limits are those of EN 50160:2010 + A1:2015 for LV, interconnected systems **[DECIDED]**. A newer edition exists; we use 2010 + A1 and say so in the report.

| # | Parameter | Limit (LV) | Aggregation interval | Observation period | Percentile rule | Can we evaluate? |
|---|---|---|---|---|---|---|
| 1 | Power frequency | 50 Hz ± 1 % (49.5–50.5 Hz) | 10 s mean | 1 year | 99.5 % of the values inside | **Yes, indicative.** Applied per week, since we don't have a year |
| 1b | Power frequency | 50 Hz +4 % / −6 % (47–52 Hz) | 10 s mean | 1 year | 100 % inside | Yes, indicative |
| 2 | Supply voltage variations | Un ± 10 % (207–253 V) | 10 min mean rms | 1 week | 95 % of the values inside | **Yes** |
| 2b | Supply voltage variations | Un +10 % / −15 % (195.5–253 V) | 10 min mean rms | 1 week | 100 % inside | Yes |
| 3 | Rapid voltage changes | normally ≤ 5 % Un, up to 10 % a few times a day | – | – | indicative, no rule | Partly, not in the code yet (section 5) |
| 4 | Flicker severity Plt | Plt ≤ 1 | 2 h (from 12 × Pst 10 min) | 1 week | 95 % of the values ≤ 1 | **No.** Pst/Plt not available over Modbus |
| 5 | Supply voltage unbalance | ≤ 2 % (negative / positive sequence) | 10 min mean | 1 week | 95 % of the values ≤ 2 % | **Yes**, if the Janitza value is u2/u1 **[CHECK]** |
| 6 | Harmonic voltages, single orders 2–25 | table in section 3 | 10 min mean | 1 week | 95 % of the values ≤ limit | **Yes, approximately** (60 s snapshots) |
| 6b | THD-U (orders 2–40) | ≤ 8 % | 10 min mean | 1 week | 95 % of the values ≤ 8 % | **Yes** (two ways, section 3) |
| 7 | Interharmonic voltages | under consideration in the standard | – | – | – | **No.** Meters give integer orders only |
| 8 | Mains signalling voltages | curve in the standard (by frequency) | 3 s mean | 1 day | 99 % | **No.** Not measured |
| 9 | Voltage dips | no limit; statistics in the table residual voltage × duration | Urms(1/2), start < 90 % Un | 1 year | count events | **Partly.** Only events ≥ about 1 s, depth underestimated (section 5) |
| 10 | Voltage swells | no limit; table: start > 110 % Un | Urms(1/2) | 1 year | count events | Partly, as for dips |
| 11 | Short interruptions (≤ 3 min) | indicative: tens to hundreds per year | U < 5 % Un on all phases | 1 year | count | Partly (section 5) |
| 12 | Long interruptions (> 3 min) | indicative: < 10 to 50 per year | U < 5 % Un on all phases | 1 year | count | Partly (section 5) |
| 13 | Transient overvoltages | indicative, generally < 6 kV peak | – | – | – | **No.** Needs µs sampling |

How the "percentile rule" is computed (same for all rows with a percentage): take all **valid** intervals of the week, count those inside the limit, divide by the number of valid intervals. PASS if the share ≥ the required share (95 %, 99.5 % or 100 %). For one-sided limits this is the same as "95th percentile ≤ limit", so the page can also show the 95th percentile next to the limit.

Each phase is evaluated separately. A meter passes a parameter in a week only if all three phases pass **[DECIDED]**: any phase FAIL → FAIL, otherwise any phase NO_DATA → NO_DATA, otherwise PASS. `meter_summary()` in the code does this.

---

## 3. Signal mapping

| Parameter | Collector signals (since v1.0.3) | Plan | How the evaluation value is made |
|---|---|---|---|
| Frequency | `f_hz` | fast, 1 s | 10 s mean built from the 1 s values (clock-aligned buckets, valid with ≥ 8 of 10 samples) |
| Supply voltage | `u_l1n_v`, `u_l2n_v`, `u_l3n_v` | fast 1 s → collector 10 min `avg` | collector 10 min avg; `n` = number of 1 s samples |
| Unbalance | `u_unbalance_pct` | slow, 10 s → 10 min avg | collector 10 min avg (one value per meter, not per phase) |
| THD-U, meter | `thd_u_l1_pct` … `thd_u_l3_pct` | fast, 1 s → 10 min avg | collector 10 min avg. **[CHECK]** Janitza manual: which orders the meter's THD includes (EN 50160 means 2–40) |
| THD-U, own | `u_l1n_h02_v` … `u_l1n_h40_v` and `u_l1n_h01_v` (per phase) | harmonics, 60 s → 10 min avg | 100 · √(Σ U_h², h = 2..40) / U_1. Use this one for the verdict if the meter's THD covers other orders |
| Harmonics | `u_lpn_hNN_v`, NN = 02–25, divided by `u_lpn_h01_v` | harmonics, 60 s → 10 min avg | 100 · U_h / U_1 in % of the fundamental (EN 50160 limits are relative to the fundamental) |
| Dips / swells / interruptions | `u_l1n_v` … `u_l3n_v` | fast, 1 s raw | event detection on 1 s values (section 5) |
| Rapid voltage changes | `u_l1n_v` … `u_l3n_v` | fast, 1 s raw | later (section 5) |
| Flicker, interharmonics, signalling, transients | – | – | not evaluable |

Notes:
- Old day files (before v1.0.3) use `h_u_l1_4` etc. `extract.py` v1.0.3 renames them; the evaluation assumes the **new names**. Voltage harmonic 63 is missing on the meters, which doesn't matter (EN 50160 stops at 40).
- Current harmonics (`i_lp_hNN_a`), THD-I and TDD are **not part of EN 50160** (it is a voltage standard). They can go on the page as extra information, or be checked against IEC 61000-3-2/-3-12 or IEEE 519 later if the team wants that.

### Harmonic limits, LV (EN 50160 Table, % of fundamental, 10 min means, 95 % of the week)

| Odd, not multiple of 3 | | Odd, multiple of 3 | | Even | |
|---|---|---|---|---|---|
| 5 | 6.0 % | 3 | 5.0 % | 2 | 2.0 % |
| 7 | 5.0 % | 9 | 1.5 % | 4 | 1.0 % |
| 11 | 3.5 % | 15 | 0.5 % | 6 … 24 | 0.5 % |
| 13 | 3.0 % | 21 | 0.5 % | | |
| 17 | 2.0 % | | | | |
| 19, 23, 25 | 1.5 % | | | | |

Orders above 25 have no single limits (the standard says they are usually small). THD-U ≤ 8 % over orders 2–40.

---

## 4. How our data differs from class A, and what we do about it

### 4.1 10 min values
- **Class A:** RMS aggregation (√ mean of squares) of 200 ms (10-cycle) values, without gaps, 10 min intervals aligned to the UTC clock.
- **Ours:** arithmetic mean of about 600 one-second meter readings. Each reading is the meter's latest rms value at that moment, so we see a sample of the 10-cycle values, not all of them.
- **Effect:** for voltage the difference between RMS and arithmetic mean is negligible (≈ σ²/2U; with σ = 2 V that is 0.01 V). Sampling instead of gap-free covering only matters for very short, rare deviations, which don't change a 95 % statistic. For the 95 % rule our values are good enough. **[CHECK]** with Mayank that the collector's 10 min buckets start at :00, :10, … (clock-aligned) and that `ts_utc` is the start of the interval.

### 4.2 Harmonics
- **Class A:** every 10/12-cycle window, grouped (IEC 61000-4-7), aggregated to 10 min.
- **Ours:** 10 snapshots per 10 min (one every 60 s). Slowly varying harmonics (most building loads) are well represented. Harmonics caused by loads that switch for less than a minute can be missed or over-weighted. Mark the harmonics column as "approximate".

### 4.3 Flagging
Class A marks 10 min intervals that contain a dip, swell or interruption, and EN 50160 evaluations usually leave flagged intervals out of the voltage and harmonic statistics. We can't flag at half-cycle level. The code marks a 10 min voltage interval as flagged when a 1 s value of that phase is below 90 % or above 110 % Un, and reports the number as `n_flagged`. `exclude_flagged=True` would leave them out.
**Decision: don't exclude** **[DECIDED]**, `exclude_flagged=False` is the default. Reason: with our 1 s data a sustained undervoltage (e.g. 205 V for an hour) would flag every interval and then disappear from the voltage test, which hides exactly what we want to see. The page shows the number of flagged intervals instead.

### 4.4 Validity and missing data (EN 50160 gives no numbers for this)
- **[DECIDED]** A 10 min value is valid if it is built from ≥ 80 % of its samples: `n ≥ 480` (1 s plans), `n ≥ 48` (10 s unbalance), `n ≥ 8` (60 s harmonics; both the order and the fundamental).
- **[DECIDED]** A 10 s frequency value is valid with ≥ 8 of 10 one-second samples.
- **[DECIDED]** A week gets a verdict only if ≥ 90 % of its expected intervals are valid (1008 per week; 1002 or 1014 in the weeks with a clock change). Otherwise the verdict is `NO_DATA`, and the table still shows the share inside the limit.
- With v1.0.2 the 1 s completeness was 96.7–98.3 %, so normal weeks pass easily. A lab PC restart that stops the recording for a weekend will make that week `NO_DATA`, which is honest.

### 4.5 Frequency
EN 50160 asks for 99.5 % **of a year**. We apply the rule per week and label it "weekly, indicative". In the report, also give the result over the whole recording period.

---

## 5. Events (dips, swells, interruptions, rapid voltage changes)

EN 50160 sets **no limits** for these; it asks for statistics. The meters' own event log isn't readable over Modbus, so we detect events in our 1 s data:

| Event | Rule (on 1 s values) | Limitation |
|---|---|---|
| Dip | any phase U < 207 V (90 % Un), for ≥ 1 s | only dips of ≥ about 1 s are seen; a 100 ms dip to 50 % shows up as a 1 s value of maybe 220 V or not at all. Most real dips (< 1 s) are missed |
| Swell | any phase U > 253 V (110 % Un), for ≥ 1 s | same |
| Interruption | all three phases U < 11.5 V (5 % Un) | short (≤ 3 min) or long (> 3 min) by duration. If the meter itself loses its supply, we get **no data** instead of 0 V, so a missing block in all five meters at once is a possible interruption. The data health report should show such blocks |
| Rapid voltage change (later) | step between two steady states of the 1 s voltage > 3 % Un, steady state = 1 s values within ±0.5 % for ≥ 10 s **[GUESS]**, loosely after IEC 61000-4-30 RVC | not in the code yet. Interesting for NILM too (large loads switching) |

`event_list()` in the code gives one row per event: meter, type, start, duration in s, min/max voltage, residual voltage in % Un. The page can show the events in the EN 50160 dip table (residual voltage 90–80 / 80–70 / 70–40 / 40–5 / < 5 % against duration 1–5 s / 5–60 s; the rows for < 1 s stay empty and are marked "not measurable with 1 s data").

Rapid power steps on the 1 s data (kettle etc.) will also show small voltage drops. These are not dips unless they go below 207 V.

---

## 6. Weekly table on the PQ page (proposal)

One row per meter and week, one column per parameter, each cell PASS / FAIL / NO_DATA with the worst phase's value:

| Meter | Week | Voltage 95 % (207–253 V) | Voltage 100 % | Frequency 99.5 % | Unbalance ≤ 2 % | THD-U ≤ 8 % | Harmonics (worst order) | Flicker | Events ≥ 1 s | Coverage |
|---|---|---|---|---|---|---|---|---|---|---|
| R3105 | 30 Nov | PASS, 226.9–235.6 V | PASS | PASS | PASS, p95 0.3 % | PASS, p95 1.7 % | PASS, h05 1.2 % of 6 % | n/a | 0 | 98 % |

(Example numbers are illustrative, loosely from the 24–26 Nov data.) Clicking a cell opens the distribution (histogram of the 10 min values with the limit line) and the time series. Harmonics: bar chart of the 95th percentile per order against the limit (the "harmonics vs EN 50160 limits" chart from the 6 Nov design).

The previous data (24–26 Nov: U 226.9–235.6 V, THD-U ≤ 2.51 %, unbalance ≤ 0.35 %) suggests all meters will pass comfortably. The interesting findings will be the margins (how close to the limits), differences between meters, and the hours with the highest THD.

---

## 7. Code for Mayank: `en50160_weekly.py`

```python
import duckdb, en50160_weekly as en
con = duckdb.connect("its.duckdb")
weekly = en.weekly_table(con)          # one row per week, meter, parameter, phase
summary = en.meter_summary(weekly)     # one row per week, meter, parameter (all phases must pass)
events = en.event_list(con)            # dips, swells, interruptions >= 1 s
```

**Input it expects [GUESS], adapt with two views once `ingest.py` exists:**
- `pq_10min(meter_id, ts_utc, signal, avg, min, max, n)`: collector 10 min aggregates, long format, `ts_utc` = interval start, naive UTC.
- `pq_1s(meter_id, ts_utc, signal, value)`: raw 1 s values, only `f_hz` and `u_lpn_v` are needed.

If ingest stores one column per signal, `CREATE VIEW pq_10min AS UNPIVOT …` is enough.

**Output columns:** `week_start, meter_id, param, phase, lo, hi, required_share, n_valid, n_flagged, n_expected, coverage, share_inside, v_min, p05, p95, v_max, verdict`.

**How it works (the core, in pseudo-SQL):**
```sql
-- 1. one long table of evaluation values
values(meter_id, ts_utc, param, phase, value, valid) =
      voltage:   pq_10min WHERE signal ~ 'u_l[123]n_v'     value = avg,  valid = n >= 480
    ∪ frequency: time_bucket(10 s) over pq_1s 'f_hz'       value = mean, valid = count >= 8
    ∪ unbalance: pq_10min 'u_unbalance_pct'                value = avg,  valid = n >= 48
    ∪ thd meter: pq_10min 'thd_u_l[123]_pct'
    ∪ harmonics: 100 * avg(u_lpn_hNN_v) / avg(u_lpn_h01_v), NN = 02..25, valid = n >= 8
    ∪ thd own:   100 * sqrt(sum(U_h^2, h=2..40)) / U_1
-- 2. join the limits table (param, lo, hi, required_share, interval_s) and the week table
-- 3. per week, meter, param, phase:
share_inside = count(valid AND lo <= value <= hi) / count(valid)
coverage     = count(valid) / (week length / interval_s)
verdict      = NO_DATA if coverage < 0.90, PASS if share_inside >= required_share, else FAIL
```
Weeks are computed in Python (`zoneinfo`), so DuckDB doesn't need the ICU extension (which it tries to download, and that may fail on the lab PC or behind the university proxy).

**Tested** with DuckDB 2.0.1 on one synthetic week (1 s voltage and frequency, 10 min unbalance, THD and harmonics 1–63) with injected faults. All came out as expected: L2 at 255 V in 10 % of the intervals → `voltage_95` FAIL (share 90.1 %); 100 s at 50.6 Hz → `frequency_995` PASS (99.98 %); h15 at 1 % on L3 → FAIL; h05 at 4 % → PASS; a 5 s dip to 190 V → one dip event of 5 s, residual 82.6 %, and `n_flagged` = 1 on L1 (the interval stays in the statistic); DST week → 1002 expected intervals. **Not yet tested on real day files**, because `ingest.py` and the DuckDB schema don't exist yet.

---

## 8. Open questions

Decided on 28 Nov (Kareem): EN 50160:2010 + A1; flagged intervals stay in the voltage statistic; week Monday–Monday German time with ≥ 90 % coverage.

Also decided on 28 Nov (Kareem): a 10 min / 10 s value is valid with ≥ 80 % of its samples (section 4.4); a meter passes only if all three phases pass (section 2).

To **check** (documents):
1. Janitza manual of the meter type: is `u_unbalance_pct` the negative/positive sequence ratio u2/u1 (EN 50160 definition), or a max-deviation-from-mean value? If unsure, cross-check with the L-L voltages: β = (U12⁴ + U23⁴ + U31⁴) / (U12² + U23² + U31²)², u2 = √((1 − √(3 − 6β)) / (1 + √(3 − 6β))) · 100 %.
2. Janitza manual: which harmonic orders the meter's THD-U includes.
3. Mayank: collector 10 min buckets clock-aligned, `ts_utc` = start, and the DuckDB table layout.

Possible later additions (not needed for 18 Dec): rapid voltage changes, report e-mail, current harmonics against IEC 61000-3-12 / IEEE 519.
