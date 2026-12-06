# Hand-computed metric fixtures

These fixtures exercise plan §5.1 arithmetic. Every number below was derived
by hand from the event tables in the JSON files; the implementation was not
used to produce the expectations. `tests/test_metrics.py` builds
contract-valid event envelopes from each `events` block and compares the
computed metrics with `expected`.

All runs use the frozen 10 ms period, 10 ms deadline and a 1 000 000 µs
monotonic start. `warmup_ms` is translated into the release-based window
`[start + warmup_ms, start + duration_ms)`; the first window index is
`ceil(warmup_us / period_us)`.

Rates use the *window* expected-cycle count as denominator. A cycle is a
deadline miss only when `finish_us > deadline_us` (strict); a skipped or
unrecorded window cycle counts once as a miss. Percentiles are nearest-rank
over completed window cycle response times (`finish_us - release_us`):
`rank = ceil(p/100 * N)`, then take the 1-based rank of the ascending sample.

## deadline-boundary

8 cycles, responses (sorted) `5000, 9999, 9999, 10000, 10000, 10000, 10000, 10001`.

- P50: `ceil(0.50*8) = 4` → 10000
- P95: `ceil(0.95*8) = ceil(7.6) = 8` → 10001
- P99: `ceil(0.99*8) = ceil(7.92) = 8` → 10001
- max = 10001
- Exactly 10000 µs is *not* a miss; only 10001 > 10000. Misses = 1, rate = 1/8 = 0.125.
- Valid output = 8/8 = 1; fallback = 0/8 = 0.
- Assertions: `0.125 <= 0.125` PASS, `1 >= 0.99` PASS, dropped `0 == 0` PASS → PASS.

## skipped-cycles

8 expected cycles, cycle 3 skipped. Completed responses (sorted)
`5000, 6000, 7000, 8000, 9000, 10000, 10000` (N=7).

- P50: `ceil(3.5) = 4` → 8000; P95/P99: `ceil(6.65) = ceil(6.93) = 7` → 10000.
- Misses = 0 late + 1 skip = 1 → 1/8 = 0.125.
- Valid output = 7/8 = 0.875 (the skip is not a valid output).
- `0.875 >= 0.99` FAILs; deadline and dropped assertions PASS → verdict FAIL.

## missing-cycle

8 expected cycles, cycle 5 has neither a completed nor a skipped record.
7 cycles complete on time, all 2000 µs.

- Misses = 1 unfinished → 1/8 = 0.125. Valid output = 7/8 = 0.875.
- P50/P95/P99 over 7 samples = 2000.
- `INCOMPLETE_CYCLES` makes the verdict INVALID even though two assertions PASS.

## unrecovered-crash

Protected crash at +100 000 µs, 20 window cycles (warmup 0). Cycles 0–9 are
NORMAL/2000 µs, cycles 10–19 are valid DEGRADED/3000 µs. No `RECOVERY_STABLE`.

- Recovery is unconfirmed: `recovery.duration_ms = null`, *not* 0.
- The recovery assertion is FAIL (fault confirmed, no stable recovery).
- Misses = 0 → 0; valid output = 20/20 = 1; fallback = 10/20 = 0.5.
- Sorted responses: ten 2000s then ten 3000s. P50 rank 10 → 2000; P95 rank
  `ceil(19) = 19` → 3000; P99 rank 20 → 3000; max 3000.
- Detection: PROCESS_EXITED at +110 000 − fault +100 000 = 10 000 µs.
- Verdict FAIL (one failed assertion), state remains COMPLETED.

## empty-sample

5 ms run with a 10 ms period: `5000 // 10000 = 0` expected cycles. No cycles,
so the miss rate, valid-output rate, fallback rate and all percentiles are
`null`; `telemetry.required_dropped` is still a real 0. Assertions on null
values are INVALID → verdict INVALID.

## duplicate-events

Cycle 4 is recorded twice with identical data (different envelope seq).
Deduplication by `cycle_index` counts it once: 8 completed, 8 latency
samples, all 2000 µs → rate 0, valid 1, PASS. No invalid reason is emitted
for an exact duplicate.

## duplicate-conflict

Cycle 4 appears twice with different finish times (2000 vs 9000 µs). The
`DUPLICATE_CYCLE` conflict is INVALID; the first record (2000 µs) is kept for
the metrics, so the numeric values match the all-on-time baseline.

## window-drain

Warmup 25 ms, duration 80 ms, period 10 ms. Window releases are indices
3..7 (30 000..70 000 µs) → 5 expected cycles. Cycles 0–2 have huge responses
(99 999/50 000/40 000 µs) and must be excluded. Cycle 7 is released inside
the window at 70 000 µs and finishes at 85 000 µs, after the window end; it is
still counted (bounded drain), response 15 000 µs.

- Misses = 1/5 = 0.2. Valid = 5/5 = 1.
- Sorted responses `2000,2000,2000,2000,15000`: P50 rank 3 → 2000; P95
  `ceil(4.75) = 5` → 15 000; P99 → 15 000; max 15 000.

## crash-pair-protected / crash-pair-unprotected

Both are 200 ms runs with a crash at +100 ms and 20 window cycles (warmup 0).

Protected: cycles 0–9 NORMAL/2000, cycle 10 DEGRADED/3000, cycles 11–19
NORMAL/2000. `RECOVERY_STABLE` at +160 000 → recovery
`(160000-100000)/1000 = 60` ms. Detection
`110000-100000 = 10 000` µs; first `FALLBACK_ENTER` at +101 000 → 1 000 µs.
Misses 0; valid 20/20 = 1; fallback 1/20 = 0.05. Sorted responses: nineteen
2000s and one 3000 → P50 2000, P95 rank `ceil(19) = 19` → 2000, P99 rank 20
→ 3000, max 3000. All four assertions PASS.

Unprotected (the frozen `unprotected_comparison` transform removes the
recovery assertion): cycles 0–9 NORMAL/2000, cycles 10–19 UNAVAILABLE/3000
and invalid. Misses 0 (all finish within 10 ms); valid 10/20 = 0.5;
fallback 0; recovery null. P50 rank 10 → 2000, P95 rank 19 → 3000, P99 20 →
3000, max 3000. `valid_output_rate >= 0.99` is recorded as FAIL but, as in
the T04 evidence verifier, unprotected-only assertions are advisory: the run
verdict stays PASS. A genuinely incomputable metric is still INVALID.

Comparison arithmetic: deadline delta `0-0 = 0` (equal); valid delta
`0.5-1 = -0.5` (protected better); recovery `60` vs `null` (protected
better); dropped `0-0 = 0` (equal).
