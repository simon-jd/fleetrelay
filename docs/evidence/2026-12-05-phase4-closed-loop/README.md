# Closed-loop comparison, Go against Java

Rendered by `check.py --render` from the raw files in this directory; `python3 -B check.py` recomputes every figure and fails when this file differs.

- prereg.json SHA-256: `9894ca3a0116c2b173ce2b1fa06f914c487f6fb1252d052fa3fcb46e92849b9b`
- code fingerprint: `444ddfb244356e5bae7e6413f4ad760b7c072c19ae1aae58bfea772f21e360a7`
- images built from: `a41e03e4f30ed9004d98062c5790afa9df09ee16`
- window: 2026-12-05T19:50:14.084842Z to 2026-12-05T20:47:39.900049Z UTC
- background load statement: none (host yielded)

## Attempts

| Group | Pair | Try | Attempt | Runs | Status | Cause |
|---|---|---|---|---|---|---|
| p4-4-cal-go | 0 | 1 | p4-4-cal-go | p4-4-cal-go-p0-a, p4-4-cal-go-p0-b | valid |  |
| p4-4-cal-go | 1 | 1 | p4-4-cal-go | p4-4-cal-go-p1-b, p4-4-cal-go-p1-a | valid |  |
| p4-4-cal-go | 2 | 1 | p4-4-cal-go | p4-4-cal-go-p2-a, p4-4-cal-go-p2-b | valid |  |
| p4-4-cal-java | 0 | 1 | p4-4-cal-java | p4-4-cal-java-p0-a, p4-4-cal-java-p0-b | valid |  |
| p4-4-cal-java | 1 | 1 | p4-4-cal-java | p4-4-cal-java-p1-b, p4-4-cal-java-p1-a | valid |  |
| p4-4-cal-java | 2 | 1 | p4-4-cal-java | p4-4-cal-java-p2-a, p4-4-cal-java-p2-b | valid |  |
| p4-4-gj | 0 | 1 | p4-4-gj | p4-4-gj-p0-go, p4-4-gj-p0-java | valid |  |
| p4-4-gj | 1 | 1 | p4-4-gj | p4-4-gj-p1-java, p4-4-gj-p1-go | valid |  |
| p4-4-gj | 2 | 1 | p4-4-gj | p4-4-gj-p2-go, p4-4-gj-p2-java | valid |  |
| p4-4-gj | 3 | 1 | p4-4-gj | p4-4-gj-p3-java, p4-4-gj-p3-go | valid |  |
| p4-4-gj | 4 | 1 | p4-4-gj | p4-4-gj-p4-go, p4-4-gj-p4-java | valid |  |

## Calibration (A/A) and thresholds

Per-pair difference = per-run percentile of the pair's first side minus the other side (ms).

| Group | Pair | client_submit_to_succeeded_s p50 | client_submit_to_succeeded_s p95 | client_submit_to_succeeded_s p99 | created_to_routed_us p50 | created_to_routed_us p95 | created_to_routed_us p99 | routed_to_succeeded_us p50 | routed_to_succeeded_us p95 | routed_to_succeeded_us p99 | created_to_succeeded_us p50 | created_to_succeeded_us p95 | created_to_succeeded_us p99 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| go | 0 | -0.33 | -38.15 | -29.78 | -7.22 | 18.55 | 0.67 | 2.56 | -30.14 | -12.94 | 3.57 | -30.60 | -34.30 |
| go | 1 | 4.56 | -12.71 | -16.14 | 28.64 | -33.37 | -34.98 | -11.82 | -34.67 | -34.79 | 2.99 | -11.55 | -16.08 |
| go | 2 | 0.12 | 57.28 | 99.50 | -6.88 | 61.55 | 95.67 | 0.50 | 30.18 | 61.68 | -3.81 | 61.92 | 93.28 |
| java | 0 | -28.02 | -131.96 | -126.63 | 9.33 | -93.98 | -137.75 | -6.14 | -204.04 | -207.69 | -31.18 | -132.72 | -139.84 |
| java | 1 | 6.85 | 10.33 | -47.80 | -3.33 | 15.04 | -46.59 | 2.29 | 7.53 | 4.00 | 7.78 | 5.62 | -56.73 |
| java | 2 | -0.39 | 29.22 | 63.13 | 8.99 | 51.21 | 52.76 | -5.88 | 3.58 | 10.67 | 2.06 | 34.94 | 66.44 |
| go | pooled A - pooled B | -0.62 | 22.24 | 34.93 | -14.75 | 31.16 | 76.85 | 3.62 | 28.56 | -6.12 | 0.47 | 33.13 | 42.35 |
| java | pooled A - pooled B | -7.16 | -90.35 | -74.99 | 4.72 | -42.40 | -98.12 | -5.18 | -59.26 | -186.53 | -8.71 | -84.04 | -78.75 |
| **threshold** | median_of_per_run | 28.02 | 131.96 | 126.63 | 28.64 | 93.98 | 137.75 | 11.82 | 204.04 | 207.69 | 31.18 | 132.72 | 139.84 |
| **threshold** | pooled | 28.02 | 131.96 | 126.63 | 28.64 | 93.98 | 137.75 | 11.82 | 204.04 | 207.69 | 31.18 | 132.72 | 139.84 |

### Calibration runs (ms, descriptive)

| Group | Pair | Run | Commands | Failures | Timeouts | client p50/p95/p99 | created-to-routed p50/p95/p99 | routed-to-SUCCEEDED p50/p95/p99 | created-to-SUCCEEDED p50/p95/p99 |
|---|---|---|---|---|---|---|---|---|---|
| cal-go A | 0 | p4-4-cal-go-p0-a | 100 | 0 | 0 | 248.9/294.5/305.5 | 179.4/231.3/236.4 | 48.8/86.7/113.2 | 236.3/280.1/286.9 |
| cal-go B | 0 | p4-4-cal-go-p0-b | 100 | 0 | 0 | 249.2/332.6/335.2 | 186.6/212.7/235.8 | 46.2/116.8/126.1 | 232.7/310.7/321.2 |
| cal-go B | 1 | p4-4-cal-go-p1-b | 100 | 0 | 0 | 250.0/293.2/297.0 | 194.7/211.8/216.1 | 38.2/66.1/69.6 | 235.9/275.5/276.4 |
| cal-go A | 1 | p4-4-cal-go-p1-a | 100 | 0 | 0 | 245.4/305.9/313.1 | 166.0/245.2/251.1 | 50.0/100.8/104.3 | 232.9/287.0/292.5 |
| cal-go A | 2 | p4-4-cal-go-p2-a | 100 | 0 | 0 | 249.0/337.7/382.6 | 184.3/278.5/316.6 | 46.6/85.4/125.0 | 234.3/324.2/364.6 |
| cal-go B | 2 | p4-4-cal-go-p2-b | 100 | 0 | 0 | 248.9/280.4/283.1 | 191.2/216.9/221.0 | 46.1/55.2/63.3 | 238.1/262.3/271.3 |
| cal-java A | 0 | p4-4-cal-java-p0-a | 100 | 0 | 0 | 256.7/294.3/311.5 | 190.8/218.7/228.6 | 45.9/79.8/87.9 | 239.7/280.4/283.8 |
| cal-java B | 0 | p4-4-cal-java-p0-b | 100 | 0 | 0 | 284.7/426.2/438.1 | 181.5/312.6/366.4 | 52.1/283.9/295.6 | 270.8/413.1/423.7 |
| cal-java B | 1 | p4-4-cal-java-p1-b | 100 | 0 | 0 | 256.4/291.0/307.9 | 178.9/234.4/242.1 | 51.7/102.2/111.3 | 242.2/277.1/289.6 |
| cal-java A | 1 | p4-4-cal-java-p1-a | 100 | 0 | 0 | 249.6/280.6/355.7 | 182.2/219.3/288.7 | 49.4/94.7/107.3 | 234.4/271.5/346.4 |
| cal-java A | 2 | p4-4-cal-java-p2-a | 100 | 0 | 0 | 251.1/318.1/356.8 | 197.6/260.4/265.2 | 40.5/82.9/95.1 | 240.8/302.6/338.7 |
| cal-java B | 2 | p4-4-cal-java-p2-b | 100 | 0 | 0 | 251.5/288.9/293.7 | 188.6/209.2/212.5 | 46.4/79.3/84.4 | 238.8/267.7/272.2 |

### Host load per calibration run

| Run | busy fraction (all CPUs) | max load1 | host-state before | host-state after |
|---|---|---|---|---|
| p4-4-cal-go-p0-a | 0.063 | 2.38 | 2.08/2.94/3.26 | 2.22/2.64/3.09 |
| p4-4-cal-go-p0-b | 0.063 | 2.91 | 2.12/2.61/3.08 | 2.68/2.74/3.06 |
| p4-4-cal-go-p1-b | 0.061 | 3.97 | 2.47/2.69/3.05 | 3.39/2.84/3.04 |
| p4-4-cal-go-p1-a | 0.062 | 1.95 | 3.39/2.84/3.04 | 1.97/2.49/2.88 |
| p4-4-cal-go-p2-a | 0.063 | 4.11 | 1.97/2.49/2.88 | 3.27/2.93/2.99 |
| p4-4-cal-go-p2-b | 0.065 | 4.04 | 3.27/2.93/2.99 | 3.65/3.13/3.05 |
| p4-4-cal-java-p0-a | 0.061 | 2.62 | 2.99/3.01/3.01 | 2.41/2.77/2.92 |
| p4-4-cal-java-p0-b | 0.064 | 2.23 | 2.30/2.74/2.91 | 2.03/2.43/2.77 |
| p4-4-cal-java-p1-b | 0.069 | 3.35 | 1.94/2.41/2.76 | 3.33/2.80/2.85 |
| p4-4-cal-java-p1-a | 0.067 | 3.77 | 3.22/2.78/2.85 | 3.28/3.25/3.04 |
| p4-4-cal-java-p2-a | 0.065 | 2.92 | 3.28/3.25/3.04 | 5.10/3.72/3.24 |
| p4-4-cal-java-p2-b | 0.067 | 2.04 | 5.10/3.72/3.24 | 2.13/3.02/3.05 |

### Timings (ms), the preregistered rule

| Statistic | Timing | Pct | Go | Java | Java - Go | Threshold | Verdict |
|---|---|---|---|---|---|---|---|
| median_of_per_run | client_submit_to_succeeded_s | p50 | 250.46 | 251.36 | 0.90 | 28.02 | within noise |
| median_of_per_run | client_submit_to_succeeded_s | p95 | 330.04 | 310.57 | -19.48 | 131.96 | within noise |
| median_of_per_run | client_submit_to_succeeded_s | p99 | 335.92 | 315.38 | -20.54 | 126.63 | within noise |
| median_of_per_run | created_to_routed_us | p50 | 189.98 | 184.25 | -5.73 | 28.64 | within noise |
| median_of_per_run | created_to_routed_us | p95 | 254.42 | 222.14 | -32.28 | 93.98 | within noise |
| median_of_per_run | created_to_routed_us | p99 | 272.29 | 244.03 | -28.26 | 137.75 | within noise |
| median_of_per_run | routed_to_succeeded_us | p50 | 46.67 | 50.49 | 3.83 | 11.82 | within noise |
| median_of_per_run | routed_to_succeeded_us | p95 | 90.20 | 91.27 | 1.06 | 204.04 | within noise |
| median_of_per_run | routed_to_succeeded_us | p99 | 118.68 | 99.14 | -19.54 | 207.69 | within noise |
| median_of_per_run | created_to_succeeded_us | p50 | 237.73 | 237.80 | 0.07 | 31.18 | within noise |
| median_of_per_run | created_to_succeeded_us | p95 | 310.37 | 286.87 | -23.51 | 132.72 | within noise |
| median_of_per_run | created_to_succeeded_us | p99 | 326.79 | 297.07 | -29.72 | 139.84 | within noise |
| pooled | client_submit_to_succeeded_s | p50 | 250.27 | 252.19 | 1.92 | 28.02 | within noise |
| pooled | client_submit_to_succeeded_s | p95 | 337.05 | 322.42 | -14.62 | 131.96 | within noise |
| pooled | client_submit_to_succeeded_s | p99 | 377.99 | 349.93 | -28.06 | 126.63 | within noise |
| pooled | created_to_routed_us | p50 | 189.10 | 184.27 | -4.83 | 28.64 | within noise |
| pooled | created_to_routed_us | p95 | 269.60 | 233.71 | -35.90 | 93.98 | within noise |
| pooled | created_to_routed_us | p99 | 296.93 | 283.30 | -13.63 | 137.75 | within noise |
| pooled | routed_to_succeeded_us | p50 | 46.38 | 50.85 | 4.47 | 11.82 | within noise |
| pooled | routed_to_succeeded_us | p95 | 101.55 | 99.14 | -2.40 | 204.04 | within noise |
| pooled | routed_to_succeeded_us | p99 | 124.93 | 141.34 | 16.41 | 207.69 | within noise |
| pooled | created_to_succeeded_us | p50 | 238.62 | 239.43 | 0.81 | 31.18 | within noise |
| pooled | created_to_succeeded_us | p95 | 326.83 | 304.10 | -22.73 | 132.72 | within noise |
| pooled | created_to_succeeded_us | p99 | 351.38 | 337.96 | -13.42 | 139.84 | within noise |

### Per run (ms)

| Side | Pair | Run | Commands | Failures | Timeouts | client p50/p95/p99 | created-to-routed p50/p95/p99 | routed-to-SUCCEEDED p50/p95/p99 | created-to-SUCCEEDED p50/p95/p99 |
|---|---|---|---|---|---|---|---|---|---|
| go | 0 | p4-4-gj-p0-go | 100 | 0 | 0 | 251.7/330.0/335.9 | 201.2/254.4/272.3 | 37.6/90.2/124.5 | 243.6/310.4/326.8 |
| go | 1 | p4-4-gj-p1-go | 100 | 0 | 0 | 246.1/285.5/290.4 | 186.3/215.9/220.9 | 46.7/56.6/57.5 | 233.8/268.3/271.6 |
| go | 2 | p4-4-gj-p2-go | 100 | 0 | 0 | 250.5/276.3/284.5 | 190.0/209.8/214.5 | 45.3/57.3/59.2 | 237.7/262.9/266.7 |
| go | 3 | p4-4-gj-p3-go | 100 | 0 | 0 | 248.2/357.7/422.2 | 176.5/290.9/303.0 | 48.8/102.1/118.7 | 230.0/338.0/407.7 |
| go | 4 | p4-4-gj-p4-go | 100 | 0 | 0 | 264.7/362.1/378.0 | 202.7/291.5/303.9 | 48.4/124.0/133.7 | 249.5/343.1/359.9 |
| java | 0 | p4-4-gj-p0-java | 100 | 0 | 0 | 249.2/295.5/315.4 | 184.2/205.8/236.9 | 52.8/91.3/99.1 | 233.9/284.2/292.4 |
| java | 1 | p4-4-gj-p1-java | 100 | 0 | 0 | 251.4/287.0/306.3 | 184.8/212.7/231.8 | 50.5/67.9/75.5 | 235.1/279.1/283.1 |
| java | 2 | p4-4-gj-p2-java | 100 | 0 | 0 | 256.7/330.0/344.9 | 177.1/235.2/255.7 | 48.1/113.3/150.7 | 245.2/316.7/327.9 |
| java | 3 | p4-4-gj-p3-java | 100 | 0 | 0 | 252.9/349.9/360.5 | 183.8/283.3/301.4 | 52.6/113.7/141.3 | 242.2/338.0/341.8 |
| java | 4 | p4-4-gj-p4-java | 100 | 0 | 0 | 249.2/310.6/315.0 | 184.4/222.1/244.0 | 48.9/73.1/82.4 | 237.8/286.9/297.1 |

### Resources over the counted windows

| Side | Service | CPU s median (min-max) | peak RSS KiB (max) |
|---|---|---|---|
| go | control-api | 0.787 (0.259-0.883) | 17076 |
| go | device-1 | 0.078 (0.022-0.079) | 16620 |
| go | device-2 | 0.079 (0.021-0.087) | 16264 |
| go | device-3 | 0.080 (0.021-0.088) | 16560 |
| go | device-4 | 0.081 (0.021-0.094) | 16340 |
| go | dispatcher | 0.364 (0.134-0.397) | 17272 |
| go | gateway-a | 0.302 (0.135-0.319) | 21004 |
| go | gateway-b | 0.098 (0.071-0.106) | 15304 |
| go | postgres | 1.318 (0.589-1.387) | 27380 |
| go | redis | 0.294 (0.173-0.341) | 24528 |
| java | control-api | 0.768 (0.745-0.801) | 229728 |
| java | device-1 | 0.064 (0.058-0.069) | 16280 |
| java | device-2 | 0.063 (0.059-0.071) | 16276 |
| java | device-3 | 0.064 (0.057-0.071) | 16332 |
| java | device-4 | 0.064 (0.058-0.070) | 16456 |
| java | dispatcher | 0.492 (0.440-0.564) | 208408 |
| java | gateway-a | 0.501 (0.474-0.589) | 222204 |
| java | gateway-b | 0.154 (0.143-0.166) | 193124 |
| java | postgres | 1.138 (1.064-1.297) | 27412 |
| java | redis | 0.260 (0.223-0.288) | 24564 |

### PostgreSQL connections per service (F10)

| Side | Service | steady (median of per-run mean) | peak |
|---|---|---|---|
| go | control-api | 4.00 | 4 |
| go | dispatcher | 3.00 | 3 |
| java | control-api | 4.00 | 4 |
| java | dispatcher | 3.00 | 3 |

### Host load per counted run

| Run | busy fraction (all CPUs) | max load1 | host-state before | host-state after |
|---|---|---|---|---|
| p4-4-gj-p0-go | 0.066 | 2.67 | 2.18/2.99/3.04 | 2.50/2.74/2.93 |
| p4-4-gj-p1-go | 0.061 | 1.98 | 4.64/3.10/2.98 | 1.91/2.47/2.75 |
| p4-4-gj-p2-go | 0.066 | 2.75 | 1.91/2.47/2.75 | 2.28/2.53/2.73 |
| p4-4-gj-p3-go | 0.064 | 2.03 | 2.94/2.73/2.75 | 4.05/2.80/2.75 |
| p4-4-gj-p4-go | 0.064 | 3.14 | 4.05/2.80/2.75 | 2.81/2.73/2.72 |
| p4-4-gj-p0-java | 0.064 | 1.68 | 2.78/2.79/2.94 | 1.61/2.40/2.78 |
| p4-4-gj-p1-java | 0.063 | 2.70 | 1.64/2.39/2.78 | 4.64/3.10/2.98 |
| p4-4-gj-p2-java | 0.063 | 2.22 | 2.49/2.57/2.75 | 2.02/2.41/2.67 |
| p4-4-gj-p3-java | 0.062 | 3.22 | 1.94/2.39/2.66 | 2.94/2.73/2.75 |
| p4-4-gj-p4-java | 0.062 | 4.12 | 2.58/2.69/2.71 | 3.34/3.34/2.98 |
