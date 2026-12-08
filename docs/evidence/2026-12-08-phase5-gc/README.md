# P5-6 evidence: G1 against generational ZGC, Serial as context (Java only)

prereg.json SHA-256 `0f7d22d7cdbff2fd3cad0dd5af107e94eacb3ccbd9c89a7a859e07173562b6b2`; `python3 -B check.py` recomputes every figure below.

## Attempts

| cell | pair | try | status | used | labels |
|---|---|---|---|---|---|
| aa | 0 | 1 | valid | yes | p5-6-aa-p0-a, p5-6-aa-p0-b |
| aa | 1 | 1 | valid | yes | p5-6-aa-p1-a, p5-6-aa-p1-b |
| aa | 2 | 1 | valid | yes | p5-6-aa-p2-a, p5-6-aa-p2-b |
| aa | 3 | 1 | valid | yes | p5-6-aa-p3-a, p5-6-aa-p3-b |
| aa | 4 | 1 | valid | yes | p5-6-aa-p4-a, p5-6-aa-p4-b |
| g1-vs-zgc | 0 | 1 | valid | yes | p5-6-gz-p0-a, p5-6-gz-p0-b |
| g1-vs-zgc | 1 | 1 | valid | yes | p5-6-gz-p1-a, p5-6-gz-p1-b |
| g1-vs-zgc | 2 | 1 | valid | yes | p5-6-gz-p2-a, p5-6-gz-p2-b |
| g1-vs-zgc | 3 | 1 | valid | yes | p5-6-gz-p3-a, p5-6-gz-p3-b |
| g1-vs-zgc | 4 | 1 | valid | yes | p5-6-gz-p4-a, p5-6-gz-p4-b |
| serial-vs-g1 | 0 | 1 | valid | yes | p5-6-sg-p0-a, p5-6-sg-p0-b |
| serial-vs-g1 | 1 | 1 | valid | yes | p5-6-sg-p1-a, p5-6-sg-p1-b |
| serial-vs-g1 | 2 | 1 | valid | yes | p5-6-sg-p2-a, p5-6-sg-p2-b |
| serial-vs-g1 | 3 | 1 | valid | yes | p5-6-sg-p3-a, p5-6-sg-p3-b |
| serial-vs-g1 | 4 | 1 | valid | yes | p5-6-sg-p4-a, p5-6-sg-p4-b |

## Calibration

| label | step | rate | gateways MiB | control-api MiB | gateway CPUs | held | kind |
|---|---|---|---|---|---|---|---|
| p5-6-cal-1c-serial-s0-t1 | 0 | 50 | 256 | 320 | 1 | True | held |
| p5-6-cal-1c-serial-s0-t2 | 0 | 50 | 256 | 320 | 1 | True | held |
| p5-6-cal-1c-g1-s0-t1 | 0 | 50 | 256 | 320 | 1 | True | held |
| p5-6-cal-1c-g1-s0-t2 | 0 | 50 | 256 | 320 | 1 | True | held |
| p5-6-cal-1c-zgc-s0-t1 | 0 | 50 | 256 | 320 | 1 | False | memory |
| p5-6-cal-1c-zgc-s1-t1 | 1 | 50 | 320 | 320 | 1 | False | memory |
| p5-6-cal-1c-zgc-s2-t1 | 2 | 50 | 384 | 384 | 1 | True | held |
| p5-6-cal-1c-zgc-s2-t2 | 2 | 50 | 384 | 384 | 1 | True | held |
| p5-6-cal-1c-serial-s2-t1 | 2 | 50 | 384 | 384 | 1 | True | held |
| p5-6-cal-1c-serial-s2-t2 | 2 | 50 | 384 | 384 | 1 | True | held |
| p5-6-cal-1c-g1-s2-t1 | 2 | 50 | 384 | 384 | 1 | True | held |
| p5-6-cal-1c-g1-s2-t2 | 2 | 50 | 384 | 384 | 1 | True | held |

## Two-CPU decision

Needed: False (gateways False, control-api False). A service meets the test when either held ZGC attempt shows an allocation stall in its steady window or its cgroup throttled in at least 10 % of the window's CPU periods.

| attempt | service | stalls | throttled periods / window periods | share | throttled time share | meets |
|---|---|---|---|---|---|---|
| p5-6-cal-1c-zgc-s2-t1 | control-api | 0 | 5.0 / 2002.165 | 0.002497 | 0.000292 | False |
| p5-6-cal-1c-zgc-s2-t1 | gateway-a | 0 | 24.357 / 2002.165 | 0.012166 | 0.004091 | False |
| p5-6-cal-1c-zgc-s2-t1 | gateway-b | 0 | 19.357 / 2002.165 | 0.009668 | 0.002999 | False |
| p5-6-cal-1c-zgc-s2-t2 | control-api | 0 | 1.0 / 2001.995 | 0.0005 | 0.000102 | False |
| p5-6-cal-1c-zgc-s2-t2 | gateway-a | 0 | 19.143 / 2001.995 | 0.009562 | 0.002897 | False |
| p5-6-cal-1c-zgc-s2-t2 | gateway-b | 0 | 18.143 / 2001.995 | 0.009062 | 0.001696 | False |

## Results

<!-- p5-6:g1-vs-zgc begin -->
A = g1, B = zgc; medians over the used pairs, range in parentheses; noise = the largest per-pair A/A difference of the same CPU plan, and B − A is a difference only when its magnitude is strictly greater; p99.9 rests on at least 10000 acknowledged commands per run.

| statistic | service | A median (range) | B median (range) | B − A | noise | verdict |
|---|---|---|---|---|---|---|
| ack p99 | - | 298.8 (16.38) | 295.4 (15.1) | -3.328 | 19.2 | within noise |
| ack p99.9 | - | 314.4 (15.36) | 311.8 (14.59) | -2.56 | 26.11 | within noise |
| pause count | control-api | 46.0 (30.0) | 410.0 (120.0) | 364.0 | 30.0 | difference |
| pause total ms | control-api | 117.0 (63.47) | 3.238 (0.417) | -113.7 | 43.97 | difference |
| pause max ms | control-api | 10.85 (2.668) | 0.032 (0.021) | -10.82 | 1.76 | difference |
| pause p99 ms | control-api | 10.85 (2.668) | 0.025 (0.013) | -10.83 | 1.76 | difference |
| CPU s per 1000 | control-api | 2.742 (1.146) | 2.867 (0.8991) | 0.1245 | 1.355 | within noise |
| throttled ms | control-api | 16.39 (31.34) | 4.232 (77.77) | -12.16 | 53.67 | within noise |
| memory.current mean MiB | control-api | 301.5 (61.94) | 352.4 (11.02) | 50.92 | 48.09 | difference |
| memory.current max MiB | control-api | 305.2 (61.83) | 357.1 (12.26) | 51.92 | 48.13 | difference |
| RSS mean MiB | control-api | 318.5 (57.97) | 363.5 (9.924) | 44.97 | 43.02 | difference |
| pause count | gateway-a | 299.0 (62.0) | 328.0 (50.0) | 29.0 | 49.0 | within noise |
| pause total ms | gateway-a | 1077.0 (622.5) | 2.386 (0.214) | -1074.0 | 521.3 | difference |
| pause max ms | gateway-a | 12.83 (43.48) | 0.026 (0.01) | -12.8 | 19.1 | within noise |
| pause p99 ms | gateway-a | 10.99 (2.804) | 0.025 (0.006) | -10.97 | 3.881 | difference |
| CPU s per 1000 | gateway-a | 10.84 (5.401) | 11.0 (4.877) | 0.1604 | 5.997 | within noise |
| throttled ms | gateway-a | 409.1 (328.0) | 468.8 (325.5) | 59.66 | 243.4 | within noise |
| memory.current mean MiB | gateway-a | 230.6 (6.337) | 353.9 (9.629) | 123.2 | 7.776 | difference |
| memory.current max MiB | gateway-a | 236.2 (5.984) | 360.8 (9.125) | 124.6 | 8.797 | difference |
| RSS mean MiB | gateway-a | 244.9 (6.325) | 363.7 (3.937) | 118.8 | 7.253 | difference |
| pause count | gateway-b | 279.0 (48.0) | 323.0 (54.0) | 44.0 | 64.0 | within noise |
| pause total ms | gateway-b | 1034.0 (460.8) | 2.394 (0.325) | -1032.0 | 477.3 | difference |
| pause max ms | gateway-b | 10.83 (23.33) | 0.026 (0.01) | -10.81 | 5.396 | difference |
| pause p99 ms | gateway-b | 10.54 (4.525) | 0.023 (0.006) | -10.51 | 3.97 | difference |
| CPU s per 1000 | gateway-b | 10.74 (5.313) | 10.97 (4.741) | 0.228 | 5.878 | within noise |
| throttled ms | gateway-b | 236.2 (248.4) | 578.3 (301.4) | 342.1 | 300.5 | difference |
| memory.current mean MiB | gateway-b | 231.1 (11.31) | 359.8 (5.834) | 128.7 | 8.789 | difference |
| memory.current max MiB | gateway-b | 236.3 (12.68) | 364.9 (3.199) | 128.6 | 7.954 | difference |
| RSS mean MiB | gateway-b | 250.0 (11.26) | 370.9 (7.362) | 120.9 | 8.814 | difference |
<!-- p5-6:g1-vs-zgc end -->

<!-- p5-6:serial-vs-g1 begin -->
A = serial, B = g1; medians over the used pairs, range in parentheses; noise = the largest per-pair A/A difference of the same CPU plan, and B − A is a difference only when its magnitude is strictly greater; p99.9 rests on at least 10000 acknowledged commands per run.

| statistic | service | A median (range) | B median (range) | B − A | noise | verdict |
|---|---|---|---|---|---|---|
| ack p99 | - | 296.7 (18.43) | 283.1 (20.48) | -13.57 | 19.2 | within noise |
| ack p99.9 | - | 315.1 (30.98) | 293.4 (29.7) | -21.76 | 26.11 | within noise |
| pause count | control-api | 48.0 (8.0) | 39.0 (29.0) | -9.0 | 30.0 | within noise |
| pause total ms | control-api | 57.92 (50.94) | 94.56 (43.21) | 36.64 | 43.97 | within noise |
| pause max ms | control-api | 2.206 (27.43) | 9.362 (1.839) | 7.156 | 1.76 | difference |
| pause p99 ms | control-api | 2.206 (27.43) | 9.362 (1.839) | 7.156 | 1.76 | difference |
| CPU s per 1000 | control-api | 2.624 (1.246) | 1.463 (1.274) | -1.16 | 1.355 | within noise |
| throttled ms | control-api | 2.635 (42.33) | 5.429 (14.18) | 2.794 | 53.67 | within noise |
| memory.current mean MiB | control-api | 264.4 (7.955) | 326.6 (53.91) | 62.19 | 48.09 | difference |
| memory.current max MiB | control-api | 268.7 (8.988) | 330.5 (54.55) | 61.83 | 48.13 | difference |
| RSS mean MiB | control-api | 278.7 (10.8) | 338.1 (51.51) | 59.32 | 43.02 | difference |
| pause count | gateway-a | 158.0 (1.0) | 282.0 (46.0) | 124.0 | 49.0 | difference |
| pause total ms | gateway-a | 442.5 (226.2) | 661.3 (563.7) | 218.7 | 521.3 | within noise |
| pause max ms | gateway-a | 37.2 (12.17) | 8.447 (6.306) | -28.75 | 19.1 | difference |
| pause p99 ms | gateway-a | 4.71 (0.287) | 8.326 (5.238) | 3.616 | 3.881 | within noise |
| CPU s per 1000 | gateway-a | 10.33 (5.972) | 5.074 (6.165) | -5.257 | 5.997 | within noise |
| throttled ms | gateway-a | 260.2 (152.5) | 309.1 (293.7) | 48.91 | 243.4 | within noise |
| memory.current mean MiB | gateway-a | 229.2 (10.96) | 229.4 (7.995) | 0.197 | 7.776 | within noise |
| memory.current max MiB | gateway-a | 234.5 (11.41) | 232.8 (7.968) | -1.679 | 8.797 | within noise |
| RSS mean MiB | gateway-a | 247.5 (9.717) | 247.1 (8.664) | -0.443 | 7.253 | within noise |
| pause count | gateway-b | 158.0 (2.0) | 275.0 (21.0) | 117.0 | 64.0 | difference |
| pause total ms | gateway-b | 446.9 (229.9) | 635.9 (454.6) | 189.0 | 477.3 | within noise |
| pause max ms | gateway-b | 36.53 (4.612) | 10.27 (15.96) | -26.26 | 5.396 | difference |
| pause p99 ms | gateway-b | 4.687 (0.575) | 7.825 (5.097) | 3.138 | 3.97 | within noise |
| CPU s per 1000 | gateway-b | 10.31 (6.239) | 4.942 (6.253) | -5.365 | 5.878 | within noise |
| throttled ms | gateway-b | 280.5 (106.5) | 255.0 (113.2) | -25.46 | 300.5 | within noise |
| memory.current mean MiB | gateway-b | 233.4 (7.67) | 233.5 (9.833) | 0.056 | 8.789 | within noise |
| memory.current max MiB | gateway-b | 238.6 (7.5) | 238.5 (9.465) | -0.097 | 7.954 | within noise |
| RSS mean MiB | gateway-b | 252.0 (7.521) | 252.0 (9.895) | -0.023 | 8.814 | within noise |
<!-- p5-6:serial-vs-g1 end -->


## Stalls, JFR cross-check, recording bytes

<!-- p5-6:detail begin -->
Medians over the used runs of each arm (stalls, /tmp); sums over them (JFR pauses matched, GC-log pauses outside the recording's span, steady-window timeouts).

| cell | arm | service | ZGC allocation stalls | stall total ms | pauses matched in JFR | largest log − JFR gap ms | log pauses outside the JFR span | /tmp MiB at read-out | timeouts |
|---|---|---|---|---|---|---|---|---|---|
| aa | A (g1) | control-api | 0.0 | 0.0 | 468 | 0.05782 | 5 | 0.461 | 0 |
| aa | A (g1) | gateway-a | 0.0 | 0.0 | 2014 | 0.089601 | 5 | 0.949 | 0 |
| aa | A (g1) | gateway-b | 0.0 | 0.0 | 1895 | 0.078185 | 5 | 0.949 | 0 |
| aa | B (g1) | control-api | 0.0 | 0.0 | 551 | 0.059209 | 5 | 0.465 | 0 |
| aa | B (g1) | gateway-a | 0.0 | 0.0 | 2159 | 0.076364 | 5 | 0.984 | 0 |
| aa | B (g1) | gateway-b | 0.0 | 0.0 | 2034 | 0.065014 | 5 | 0.957 | 0 |
| g1-vs-zgc | A (g1) | control-api | 0.0 | 0.0 | 527 | 0.064896 | 5 | 0.465 | 0 |
| g1-vs-zgc | A (g1) | gateway-a | 0.0 | 0.0 | 2099 | 0.106452 | 5 | 0.977 | 0 |
| g1-vs-zgc | A (g1) | gateway-b | 0.0 | 0.0 | 2031 | 0.066142 | 5 | 0.949 | 0 |
| g1-vs-zgc | B (zgc) | control-api | 0.0 | 0.0 | 2732 | 0.0005 | 25 | 1.789 | 0 |
| g1-vs-zgc | B (zgc) | gateway-a | 0.0 | 0.0 | 2324 | 0.0005 | 20 | 1.66 | 0 |
| g1-vs-zgc | B (zgc) | gateway-b | 0.0 | 0.0 | 2319 | 0.0005 | 15 | 1.559 | 0 |
| serial-vs-g1 | A (serial) | control-api | 0.0 | 0.0 | 411 | - | 0 | 0.395 | 0 |
| serial-vs-g1 | A (serial) | gateway-a | 0.0 | 0.0 | 1127 | - | 0 | 0.551 | 0 |
| serial-vs-g1 | A (serial) | gateway-b | 0.0 | 0.0 | 1119 | - | 0 | 0.555 | 0 |
| serial-vs-g1 | B (g1) | control-api | 0.0 | 0.0 | 520 | 0.062739 | 5 | 0.457 | 0 |
| serial-vs-g1 | B (g1) | gateway-a | 0.0 | 0.0 | 2038 | 0.071798 | 5 | 0.973 | 0 |
| serial-vs-g1 | B (g1) | gateway-b | 0.0 | 0.0 | 1962 | 0.063667 | 5 | 0.949 | 0 |

G1 and ZGC: a log pause matches its JFR pause (same GC id; ZGC also the same name, the log's cause included, without the generation prefix) when the durations differ by at most 0.05 ms + 1 %; the largest difference observed is listed. ZGC's pauses are shorter than that tolerance, so for ZGC the count and the names are what the tolerance leaves to check.

Serial (amendment AM3): the GC log times each pause over a wider scope than JFR's GC Pause phase, so a log pause matches its JFR pause when JFR <= log <= the At safepoint time of the safepoint that closes it. The pause figures come from the GC log. GC-log minus JFR, in ms, over the used runs:

| cell | arm | service | pauses compared | smallest | median of the runs' medians | largest |
|---|---|---|---|---|---|---|
| serial-vs-g1 | A (serial) | control-api | 411 | 0.03947 | 0.07061 | 0.5542 |
| serial-vs-g1 | A (serial) | gateway-a | 1127 | 0.03803 | 0.07476 | 0.5186 |
| serial-vs-g1 | A (serial) | gateway-b | 1119 | 0.03847 | 0.08402 | 0.5093 |
<!-- p5-6:detail end -->


## Collector by statistic

<!-- p5-6:collectors begin -->
Median of each arm's used runs, per cell; the A/A cell's two halves form one column. Context for the paired tables, which hold the verdicts. nr_throttled is the count of throttled CPU periods in the steady window, read at its edges like the CPU time and therefore fractional.

| statistic | service | serial (serial-vs-g1, 5 runs) | g1 (aa, 10 runs) | g1 (g1-vs-zgc, 5 runs) | g1 (serial-vs-g1, 5 runs) | zgc (g1-vs-zgc, 5 runs) |
|---|---|---|---|---|---|---|
| ack p99 | - | 296.7 | 297.6 | 298.8 | 283.1 | 295.4 |
| ack p99.9 | - | 315.1 | 313.3 | 314.4 | 293.4 | 311.8 |
| pause count | control-api | 48.0 | 41.0 | 46.0 | 39.0 | 410.0 |
| pause total ms | control-api | 57.92 | 113.4 | 117.0 | 94.56 | 3.238 |
| pause max ms | control-api | 2.206 | 9.802 | 10.85 | 9.362 | 0.032 |
| pause p99 ms | control-api | 2.206 | 9.802 | 10.85 | 9.362 | 0.025 |
| CPU s per 1000 | control-api | 2.624 | 2.707 | 2.742 | 1.463 | 2.867 |
| throttled ms | control-api | 2.635 | 15.7 | 16.39 | 5.429 | 4.232 |
| nr_throttled | control-api | 2.0 | 2.0 | 1.0 | 1.0 | 1.0 |
| memory.current mean MiB | control-api | 264.4 | 315.3 | 301.5 | 326.6 | 352.4 |
| memory.current max MiB | control-api | 268.7 | 320.7 | 305.2 | 330.5 | 357.1 |
| RSS mean MiB | control-api | 278.7 | 330.5 | 318.5 | 338.1 | 363.5 |
| pause count | gateway-a | 158.0 | 285.5 | 299.0 | 282.0 | 328.0 |
| pause total ms | gateway-a | 442.5 | 1007.0 | 1077.0 | 661.3 | 2.386 |
| pause max ms | gateway-a | 37.2 | 12.64 | 12.83 | 8.447 | 0.026 |
| pause p99 ms | gateway-a | 4.71 | 10.77 | 10.99 | 8.326 | 0.025 |
| CPU s per 1000 | gateway-a | 10.33 | 10.79 | 10.84 | 5.074 | 11.0 |
| throttled ms | gateway-a | 260.2 | 332.2 | 409.1 | 309.1 | 468.8 |
| nr_throttled | gateway-a | 8.204 | 11.35 | 13.66 | 8.265 | 19.39 |
| memory.current mean MiB | gateway-a | 229.2 | 230.5 | 230.6 | 229.4 | 353.9 |
| memory.current max MiB | gateway-a | 234.5 | 235.6 | 236.2 | 232.8 | 360.8 |
| RSS mean MiB | gateway-a | 247.5 | 246.9 | 244.9 | 247.1 | 363.7 |
| pause count | gateway-b | 158.0 | 279.0 | 279.0 | 275.0 | 323.0 |
| pause total ms | gateway-b | 446.9 | 954.6 | 1034.0 | 635.9 | 2.394 |
| pause max ms | gateway-b | 36.53 | 11.5 | 10.83 | 10.27 | 0.026 |
| pause p99 ms | gateway-b | 4.687 | 10.56 | 10.54 | 7.825 | 0.023 |
| CPU s per 1000 | gateway-b | 10.31 | 10.54 | 10.74 | 4.942 | 10.97 |
| throttled ms | gateway-b | 280.5 | 296.9 | 236.2 | 255.0 | 578.3 |
| nr_throttled | gateway-b | 7.17 | 11.53 | 10.82 | 9.853 | 20.39 |
| memory.current mean MiB | gateway-b | 233.4 | 233.1 | 231.1 | 233.5 | 359.8 |
| memory.current max MiB | gateway-b | 238.6 | 237.9 | 236.3 | 238.5 | 364.9 |
| RSS mean MiB | gateway-b | 252.0 | 250.2 | 250.0 | 252.0 | 370.9 |
<!-- p5-6:collectors end -->


## Host states (supplementary)

<!-- p5-6:states begin -->
Supplementary, defined after the window: not preregistered, no verdict. Each used counted run is put in a host state by its dispatcher's CPU seconds per 1,000 acknowledged commands (the dispatcher's image, options and limits are the same in every arm); the runs' values split at their largest gap into 1.417 to 1.75 (fast) and 2.289 to 2.857 (slow).

| cell | arm | slow runs | fast runs |
|---|---|---|---|
| aa | A (g1) | 3 | 2 |
| aa | B (g1) | 3 | 2 |
| g1-vs-zgc | A (g1) | 4 | 1 |
| g1-vs-zgc | B (zgc) | 4 | 1 |
| serial-vs-g1 | A (serial) | 4 | 1 |
| serial-vs-g1 | B (g1) | 2 | 3 |

Medians per collector and state, every cell's runs of that collector pooled:

| collector | state | runs | dispatcher CPU s per 1000 | ack p99 ms |
|---|---|---|---|---|
| serial | slow | 4 | 2.807 | 297.1 |
| serial | fast | 1 | 1.478 | 281.1 |
| g1 | slow | 12 | 2.785 | 298.9 |
| g1 | fast | 8 | 1.458 | 281.5 |
| zgc | slow | 4 | 2.591 | 295.6 |
| zgc | fast | 1 | 1.599 | 282.4 |

| collector | state | service | runs | pause count | pause total ms | pause p99 ms | pause max ms | CPU s per 1000 | throttled ms |
|---|---|---|---|---|---|---|---|---|---|
| serial | slow | control-api | 4 | 50.0 | 63.64 | 2.343 | 2.343 | 2.653 | 1.317 |
| serial | slow | gateway-a | 4 | 158.0 | 458.6 | 4.761 | 37.81 | 10.45 | 244.3 |
| serial | slow | gateway-b | 4 | 157.5 | 457.3 | 4.774 | 37.01 | 10.5 | 245.3 |
| serial | fast | control-api | 1 | 48.0 | 32.71 | 1.462 | 1.462 | 1.45 | 42.33 |
| serial | fast | gateway-a | 1 | 159.0 | 253.6 | 4.666 | 37.11 | 4.761 | 293.7 |
| serial | fast | gateway-b | 1 | 159.0 | 247.4 | 4.5 | 36.53 | 4.687 | 290.6 |
| g1 | slow | control-api | 12 | 40.5 | 114.7 | 9.572 | 9.572 | 2.729 | 14.39 |
| g1 | slow | gateway-a | 12 | 285.5 | 1126.0 | 11.48 | 14.27 | 10.87 | 389.9 |
| g1 | slow | gateway-b | 12 | 278.5 | 1039.0 | 11.51 | 13.03 | 10.75 | 302.5 |
| g1 | fast | control-api | 8 | 44.0 | 84.15 | 10.5 | 10.5 | 1.46 | 15.03 |
| g1 | fast | gateway-a | 8 | 292.0 | 635.5 | 8.23 | 8.726 | 5.029 | 241.9 |
| g1 | fast | gateway-b | 8 | 278.0 | 635.6 | 7.942 | 8.721 | 4.917 | 222.2 |
| zgc | slow | control-api | 4 | 402.5 | 3.248 | 0.025 | 0.034 | 2.875 | 3.484 |
| zgc | slow | gateway-a | 4 | 322.5 | 2.391 | 0.025 | 0.0265 | 11.08 | 589.0 |
| zgc | slow | gateway-b | 4 | 321.0 | 2.45 | 0.024 | 0.0265 | 11.01 | 596.8 |
| zgc | fast | control-api | 1 | 515.0 | 2.945 | 0.012 | 0.025 | 1.992 | 26.31 |
| zgc | fast | gateway-a | 1 | 362.0 | 2.183 | 0.019 | 0.02 | 6.39 | 462.1 |
| zgc | fast | gateway-b | 1 | 367.0 | 2.21 | 0.019 | 0.024 | 6.322 | 344.9 |
<!-- p5-6:states end -->

