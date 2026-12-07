# P5-4 JMH instrument self-test

<!-- rendered by check.py --render: do not edit below -->

A/A attempt `p5-4-st-aa-3` and negative control `p5-4-st-neg-fold-3`, both built from the working tree at code fingerprint `387b5f4aaa60b7b6c1565457df25d6587c463a28243f1407e84364abc5f63a6e` (git HEAD `a604405ca01a19b21754a20ae633ee45b77f17e5`, uncommitted changes: the package itself). Raw files under `attempts/`; `check.py` recomputes every figure below.

Preregistered setting (`prereg.json`): forks 1, warm-up 2 x 500ms, measurement 3 x 500ms, JVM options `-Xms256m -Xmx256m`, CPU set `efficiency` (16,17,18,19,20,21,22,23,24,25,26,27), pairs 1 (A first), fold factor 3.

## Checks

- Both runs: 17 benchmarks, 67 results; folded: `Controls.unconsumed` only (the negative control); every Outbound regime held.
- Negative control attempt (`neg-prereg.json`, the three controls, no expected fold): exit code 1, the one reported problem is `Controls.unconsumed` below 3 x the baseline.

## A/A spread

Spread = |A - B| / mean(A, B) per result, the same jar run twice. `Controls.unconsumed` is excluded from the summary (its time is the harness floor).

| benchmark | results | median spread | max spread |
|---|---:|---:|---:|
| `benchmarks.Controls.baseline` | 1 | 0.1% | 0.1% |
| `benchmarks.Controls.consumed` | 1 | 0.3% | 0.3% |
| `benchmarks.GoMuxFilterBench.filter` | 3 | 0.4% | 0.8% |
| `benchmarks.GoMuxFilterBench.filterShared4` | 3 | 1.4% | 8.7% |
| `benchmarks.OutboundBench.reliable_p1` | 2 | 1.1% | 2.1% |
| `benchmarks.OutboundBench.reliable_p2` | 2 | 1.5% | 1.7% |
| `benchmarks.OutboundBench.reliable_p4` | 2 | 3.7% | 7.4% |
| `benchmarks.OutboundBench.reliable_p8` | 2 | 0.5% | 0.7% |
| `benchmarks.OutboundBench.telemetry_p1` | 2 | 2.4% | 4.0% |
| `benchmarks.OutboundBench.telemetry_p2` | 2 | 2.2% | 3.1% |
| `benchmarks.OutboundBench.telemetry_p4` | 2 | 40.0% | 79.5% |
| `benchmarks.OutboundBench.telemetry_p8` | 2 | 63.3% | 125.9% |
| `devicesim.DigestBench.fingerprint` | 6 | 22.5% | 68.1% |
| `gateway.delivery.StructBench.jsonToStruct` | 12 | 1.2% | 5.4% |
| `gateway.delivery.StructBench.structToJsonReference` | 12 | 2.0% | 5.3% |
| `gateway.delivery.StructBench.structToText` | 12 | 1.0% | 3.7% |

Overall: 66 results, median spread 1.2%, max 125.9%.

## Outbound regimes (A, B)

| group | regime | figure | A | B |
|---|---|---|---:|---:|
| `reliable_p1` | empty | overflow share | 0.0% | 0.0% |
| `reliable_p1` | full | overflow share | 97.7% | 98.3% |
| `reliable_p2` | empty | overflow share | 0.0% | 0.0% |
| `reliable_p2` | full | overflow share | 97.0% | 97.0% |
| `reliable_p4` | empty | overflow share | 0.0% | 0.0% |
| `reliable_p4` | full | overflow share | 98.5% | 97.2% |
| `reliable_p8` | empty | overflow share | 0.0% | 0.0% |
| `reliable_p8` | full | overflow share | 99.1% | 99.1% |
| `telemetry_p1` | empty | puts per drain | 1.00 | 1.00 |
| `telemetry_p1` | full | puts per drain | 83.60 | 88.21 |
| `telemetry_p2` | empty | puts per drain | 1.07 | 1.07 |
| `telemetry_p2` | full | puts per drain | 49.12 | 49.65 |
| `telemetry_p4` | empty | puts per drain | 1.10 | 1.14 |
| `telemetry_p4` | full | puts per drain | 173.89 | 129.72 |
| `telemetry_p8` | empty | puts per drain | 1.20 | 1.19 |
| `telemetry_p8` | full | puts per drain | 239.65 | 219.54 |

## Outbound per-side times (A, B)

Primary score = JMH's group score (mean over the group's threads); producer = push (reliable) or put (telemetry), consumer = poll (reliable) or drain (telemetry), all ns/op; |A - B| is the absolute A/A difference of the primary score. Near empty, every producer spends work x N consumeCPU tokens before each push, so the primary and producer scores there are mostly that work; near full, the producer score is the queue operation under contention.

| group | regime | score A | score B | abs A/A diff | producer A | producer B | consumer A | consumer B |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `reliable_p1` | empty | 4997 | 4986 | 10.68 | 4997 | 4986 | 4997 | 4987 |
| `reliable_p1` | full | 2421 | 2472 | 50.98 | 109.8 | 80.99 | 4732 | 4862 |
| `reliable_p2` | empty | 7571 | 7664 | 93.46 | 9085 | 9197 | 4542 | 4598 |
| `reliable_p2` | full | 2136 | 2099 | 36.85 | 341.5 | 334.1 | 5726 | 5630 |
| `reliable_p4` | empty | 1.491e+04 | 1.49e+04 | 10.46 | 1.754e+04 | 1.753e+04 | 4385 | 4382 |
| `reliable_p4` | full | 1869 | 1736 | 132.7 | 459.7 | 676.9 | 7507 | 5975 |
| `reliable_p8` | empty | 3.115e+04 | 3.136e+04 | 214.2 | 3.45e+04 | 3.474e+04 | 4313 | 4342 |
| `reliable_p8` | full | 2092 | 2085 | 6.995 | 840.7 | 852.3 | 1.21e+04 | 1.195e+04 |
| `telemetry_p1` | empty | 2573 | 2597 | 23.56 | 5128 | 5177 | 18.12 | 16.2 |
| `telemetry_p1` | full | 2190 | 2278 | 88.27 | 63.95 | 59.86 | 4316 | 4497 |
| `telemetry_p2` | empty | 6313 | 6405 | 92.04 | 9461 | 9599 | 17.25 | 17.3 |
| `telemetry_p2` | full | 1986 | 2048 | 61.53 | 255.5 | 273.7 | 5448 | 5596 |
| `telemetry_p4` | empty | 1.442e+04 | 1.449e+04 | 71.93 | 1.802e+04 | 1.811e+04 | 17.05 | 18.01 |
| `telemetry_p4` | full | 3181 | 1371 | 1810 | 351.6 | 381.4 | 1.45e+04 | 5331 |
| `telemetry_p8` | empty | 3.174e+04 | 3.15e+04 | 234.8 | 3.57e+04 | 3.544e+04 | 18.58 | 18.17 |
| `telemetry_p8` | full | 1860 | 8186 | 6325 | 798.9 | 2587 | 1.035e+04 | 5.298e+04 |

## Every result

| benchmark | mode | params | unit | A | B | spread |
|---|---|---|---|---:|---:|---:|
| `benchmarks.Controls.baseline` | avgt | - | ns/op | 0.3497 | 0.3495 | 0.1% |
| `benchmarks.Controls.consumed` | avgt | - | ns/op | 6.486 | 6.504 | 0.3% |
| `benchmarks.Controls.unconsumed` | avgt | - | ns/op | 0.3501 | 0.3496 | 0.1% |
| `benchmarks.GoMuxFilterBench.filter` | avgt | request=match | ns/op | 390.6 | 389.1 | 0.4% |
| `benchmarks.GoMuxFilterBench.filter` | avgt | request=miss | ns/op | 282.7 | 282.9 | 0.1% |
| `benchmarks.GoMuxFilterBench.filter` | avgt | request=query | ns/op | 398.5 | 395.5 | 0.8% |
| `benchmarks.GoMuxFilterBench.filterShared4` | avgt | request=match | ns/op | 480 | 476.7 | 0.7% |
| `benchmarks.GoMuxFilterBench.filterShared4` | avgt | request=miss | ns/op | 372.6 | 377.9 | 1.4% |
| `benchmarks.GoMuxFilterBench.filterShared4` | avgt | request=query | ns/op | 458.5 | 500.3 | 8.7% |
| `benchmarks.OutboundBench.reliable_p1` | avgt | regime=empty, work=2000 | ns/op | 4997 | 4986 | 0.2% |
| `benchmarks.OutboundBench.reliable_p1` | avgt | regime=full, work=2000 | ns/op | 2421 | 2472 | 2.1% |
| `benchmarks.OutboundBench.reliable_p2` | avgt | regime=empty, work=2000 | ns/op | 7571 | 7664 | 1.2% |
| `benchmarks.OutboundBench.reliable_p2` | avgt | regime=full, work=2000 | ns/op | 2136 | 2099 | 1.7% |
| `benchmarks.OutboundBench.reliable_p4` | avgt | regime=empty, work=2000 | ns/op | 1.491e+04 | 1.49e+04 | 0.1% |
| `benchmarks.OutboundBench.reliable_p4` | avgt | regime=full, work=2000 | ns/op | 1869 | 1736 | 7.4% |
| `benchmarks.OutboundBench.reliable_p8` | avgt | regime=empty, work=2000 | ns/op | 3.115e+04 | 3.136e+04 | 0.7% |
| `benchmarks.OutboundBench.reliable_p8` | avgt | regime=full, work=2000 | ns/op | 2092 | 2085 | 0.3% |
| `benchmarks.OutboundBench.telemetry_p1` | avgt | regime=empty, work=2000 | ns/op | 2573 | 2597 | 0.9% |
| `benchmarks.OutboundBench.telemetry_p1` | avgt | regime=full, work=2000 | ns/op | 2190 | 2278 | 4.0% |
| `benchmarks.OutboundBench.telemetry_p2` | avgt | regime=empty, work=2000 | ns/op | 6313 | 6405 | 1.4% |
| `benchmarks.OutboundBench.telemetry_p2` | avgt | regime=full, work=2000 | ns/op | 1986 | 2048 | 3.1% |
| `benchmarks.OutboundBench.telemetry_p4` | avgt | regime=empty, work=2000 | ns/op | 1.442e+04 | 1.449e+04 | 0.5% |
| `benchmarks.OutboundBench.telemetry_p4` | avgt | regime=full, work=2000 | ns/op | 3181 | 1371 | 79.5% |
| `benchmarks.OutboundBench.telemetry_p8` | avgt | regime=empty, work=2000 | ns/op | 3.174e+04 | 3.15e+04 | 0.7% |
| `benchmarks.OutboundBench.telemetry_p8` | avgt | regime=full, work=2000 | ns/op | 1860 | 8186 | 125.9% |
| `devicesim.DigestBench.fingerprint` | avgt | shape=64k | ns/op | 1.126e+06 | 7.213e+05 | 43.8% |
| `devicesim.DigestBench.fingerprint` | avgt | shape=nested | ns/op | 9.934e+04 | 9.811e+04 | 1.2% |
| `devicesim.DigestBench.fingerprint` | avgt | shape=numbers | ns/op | 6648 | 6613 | 0.5% |
| `devicesim.DigestBench.fingerprint` | avgt | shape=small | ns/op | 508.8 | 808.2 | 45.5% |
| `devicesim.DigestBench.fingerprint` | avgt | shape=typical | ns/op | 3130 | 6363 | 68.1% |
| `devicesim.DigestBench.fingerprint` | avgt | shape=unicode | ns/op | 906.2 | 911.5 | 0.6% |
| `gateway.delivery.StructBench.jsonToStruct` | avgt | shape=64k | us/op | 527.7 | 529.8 | 0.4% |
| `gateway.delivery.StructBench.jsonToStruct` | avgt | shape=nested | us/op | 15.02 | 15.06 | 0.3% |
| `gateway.delivery.StructBench.jsonToStruct` | avgt | shape=numbers | us/op | 7.756 | 7.667 | 1.2% |
| `gateway.delivery.StructBench.jsonToStruct` | avgt | shape=small | us/op | 0.2648 | 0.2665 | 0.6% |
| `gateway.delivery.StructBench.jsonToStruct` | avgt | shape=typical | us/op | 2.33 | 2.334 | 0.2% |
| `gateway.delivery.StructBench.jsonToStruct` | avgt | shape=unicode | us/op | 0.9661 | 0.9782 | 1.3% |
| `gateway.delivery.StructBench.jsonToStruct` | thrpt | shape=64k | ops/us | 0.001893 | 0.00191 | 0.9% |
| `gateway.delivery.StructBench.jsonToStruct` | thrpt | shape=nested | ops/us | 0.06624 | 0.06539 | 1.3% |
| `gateway.delivery.StructBench.jsonToStruct` | thrpt | shape=numbers | ops/us | 0.1331 | 0.1292 | 2.9% |
| `gateway.delivery.StructBench.jsonToStruct` | thrpt | shape=small | ops/us | 3.951 | 3.851 | 2.6% |
| `gateway.delivery.StructBench.jsonToStruct` | thrpt | shape=typical | ops/us | 0.433 | 0.4245 | 2.0% |
| `gateway.delivery.StructBench.jsonToStruct` | thrpt | shape=unicode | ops/us | 1.072 | 1.131 | 5.4% |
| `gateway.delivery.StructBench.structToJsonReference` | avgt | shape=64k | us/op | 1580 | 1547 | 2.1% |
| `gateway.delivery.StructBench.structToJsonReference` | avgt | shape=nested | us/op | 42.66 | 42.41 | 0.6% |
| `gateway.delivery.StructBench.structToJsonReference` | avgt | shape=numbers | us/op | 7.161 | 7.225 | 0.9% |
| `gateway.delivery.StructBench.structToJsonReference` | avgt | shape=small | us/op | 0.4509 | 0.4597 | 1.9% |
| `gateway.delivery.StructBench.structToJsonReference` | avgt | shape=typical | us/op | 5.814 | 5.954 | 2.4% |
| `gateway.delivery.StructBench.structToJsonReference` | avgt | shape=unicode | us/op | 1.615 | 1.549 | 4.2% |
| `gateway.delivery.StructBench.structToJsonReference` | thrpt | shape=64k | ops/us | 0.0006017 | 0.0006345 | 5.3% |
| `gateway.delivery.StructBench.structToJsonReference` | thrpt | shape=nested | ops/us | 0.02354 | 0.0236 | 0.2% |
| `gateway.delivery.StructBench.structToJsonReference` | thrpt | shape=numbers | ops/us | 0.1388 | 0.1378 | 0.7% |
| `gateway.delivery.StructBench.structToJsonReference` | thrpt | shape=small | ops/us | 2.238 | 2.17 | 3.1% |
| `gateway.delivery.StructBench.structToJsonReference` | thrpt | shape=typical | ops/us | 0.1746 | 0.1744 | 0.1% |
| `gateway.delivery.StructBench.structToJsonReference` | thrpt | shape=unicode | ops/us | 0.6314 | 0.6445 | 2.1% |
| `gateway.delivery.StructBench.structToText` | avgt | shape=64k | us/op | 1539 | 1531 | 0.5% |
| `gateway.delivery.StructBench.structToText` | avgt | shape=nested | us/op | 163.5 | 166.9 | 2.1% |
| `gateway.delivery.StructBench.structToText` | avgt | shape=numbers | us/op | 8.177 | 7.884 | 3.7% |
| `gateway.delivery.StructBench.structToText` | avgt | shape=small | us/op | 0.1746 | 0.1753 | 0.4% |
| `gateway.delivery.StructBench.structToText` | avgt | shape=typical | us/op | 4.777 | 4.773 | 0.1% |
| `gateway.delivery.StructBench.structToText` | avgt | shape=unicode | us/op | 1.062 | 1.045 | 1.6% |
| `gateway.delivery.StructBench.structToText` | thrpt | shape=64k | ops/us | 0.0006495 | 0.0006527 | 0.5% |
| `gateway.delivery.StructBench.structToText` | thrpt | shape=nested | ops/us | 0.006263 | 0.006165 | 1.6% |
| `gateway.delivery.StructBench.structToText` | thrpt | shape=numbers | ops/us | 0.123 | 0.1231 | 0.0% |
| `gateway.delivery.StructBench.structToText` | thrpt | shape=small | ops/us | 5.61 | 5.514 | 1.7% |
| `gateway.delivery.StructBench.structToText` | thrpt | shape=typical | ops/us | 0.2037 | 0.2063 | 1.3% |
| `gateway.delivery.StructBench.structToText` | thrpt | shape=unicode | ops/us | 0.9424 | 0.9358 | 0.7% |

## Superseded attempts

Earlier self-test rounds, kept in the evidence and listed here; not checked by this file (the package doc states why each round was superseded).

| attempt | git HEAD | code fingerprint | exit code |
|---|---|---|---:|
| `p5-4-st-aa-1` | `c0c75aedde8d0b7301251741b7ecd73f8ad0fe1d` | `9a891ea0661b370d237e68a2092d064f4946a3db13ea23e4be1bab5c0f670fe2` | 0 |
| `p5-4-st-aa-2` | `a604405ca01a19b21754a20ae633ee45b77f17e5` | `3aff18608e1402a924f6bd57a163d042628ee48b2e4b57a0968dc3773772f137` | 0 |
| `p5-4-st-neg-fold-1` | `c0c75aedde8d0b7301251741b7ecd73f8ad0fe1d` | `9a891ea0661b370d237e68a2092d064f4946a3db13ea23e4be1bab5c0f670fe2` | 1 |
| `p5-4-st-neg-fold-2` | `a604405ca01a19b21754a20ae633ee45b77f17e5` | `3aff18608e1402a924f6bd57a163d042628ee48b2e4b57a0968dc3773772f137` | 1 |
