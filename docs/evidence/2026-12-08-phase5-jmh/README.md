# Phase 5: JMH micro-benchmarks (P5-10)

Raw evidence of docs/java-port/phase5/P5-10.md. `python3 -B check.py` (from anywhere inside the repository)
recomputes every number below from the JMH results under `runs/` and checks the invariants; `--write` rewrites the
generated block.

## Layout

- `design.json`: every rule fixed before the first calibration attempt (benchmark sets, calibration ladder and
  stability rule, JVM options, cells, order, statistic, decision rule, P5-5's paths), with the amendment of the
  contract that settled the calibration outcome (`held-last`) before any preregistration; it names the SHA-256 of
  the design it replaced, which the first window segment recorded.
- `params/`: the runner's parameter files (`cal-<set>-s<step>.json`, and `<cell>-first<A|B>.json` at the held step).
- `prereg.json`: the preregistration (commits A and B, the code fingerprint, held steps and each set's calibration
  outcome with its calibration-unstable rows, every parameter file's SHA-256); `diffstat.txt`: `git diff --stat A B`,
  the change measured.
- `calibration/<label>/`, `runs/<label>/`, `superseded/<label>/`: attempts as `java/benchmarks/run` wrote them:
  `run.json` (commits, jar SHA-256 per side, cpuset and its read-back, order, exit codes), `summary.json`, and per
  JMH run `runs/<NN>-<A|B>/` with `jmh.json` (JMH's JSON result), `jmh.log`, `flags.txt` (PrintFlagsFinal with the
  run's options), `host-state-before.txt` and `host-state-after.txt`.
- `window/`: the attempt ledgers (`cal-steps.jsonl`, `counted.jsonl`), window events (host marker, segments, design
  and preregistration hashes), the neutral summaries of the host-yield checks and of the quiet-window monitor, the
  attempt manifest, and `records/` for attempts that left no directory.

## Method

- Before/after set (Outbound, GoMuxFilter): commit A is the parent of P5-5's commit B; each counted pair is one runner
  attempt `java/benchmarks/run --a A --b B` (pair k runs A first when k is even); the A/A cell runs
  `--a A --b A`, two separately built jars of commit A, interleaved pair by pair with the before/after cell.
- Other benchmarks (Struct, the command fingerprint, the controls): one jar of commit B, `--a B`.
- Every benchmark JVM runs with the image's JVM options, `-XX:MaxRAM=256m` (the lab's memory limit, so the image's
  percentage caps give the lab's heap) and `-XX:+UseSerialGC` (the collector the image selects in the lab's 1-CPU
  container), pinned to the runner's `performance` CPU set; no container limit.
- Statistic: per row (benchmark, mode, threads, parameters), the median over used pairs of JMH's score per side; the
  difference B - A counts only when it is strictly greater than both the JMH error (sum of the two sides' median
  99.9 % half-widths) and the A/A range (largest |B - A| of the row over the A/A pairs).
- Calibration (before any counted run, on commit A): a set is stable at a step when every row's between-fork spread
  ((max - min) / median of the fork means) is at most 5 % (single-threaded) or 10 % (contended) in both runs of an
  attempt; a step holds after two consecutive stable attempts, an unstable attempt moves to the next step of the
  ladder (3,5,5), (3,10,5), (3,10,10), (5,10,10) (forks, warm-up and measurement iterations of 1 s). A set unstable
  at the last step ends `held-last` there: its counted runs use the last step, and the rows over their limit in a
  last-step attempt are its calibration-unstable rows, listed in `prereg.json` (recomputed by `check.py`), judged by
  the same rule as every row and labelled in the tables with their last-step spread. Every calibration attempt is
  kept in `calibration/` and the calibration table.
- `StructBench.structToJsonReference` is a library reference, on no service path; no conclusion about a service is
  drawn from it.

<!-- BEGIN GENERATED -->
### Before and after P5-5 (Outbound, GoMuxFilter)

| benchmark | params | threads | unit | A (before) | B (after) | B - A | % | JMH error | A/A range | verdict | note |
|---|---|---|---|---|---|---|---|---|---|---|---|
| GoMuxFilterBench.filter | request=match | 1 | ns/op | 190.5 | 190.6 | 0.1225 | 0.0643 | 4.653 | 2.116 | within |  |
| GoMuxFilterBench.filter | request=miss | 1 | ns/op | 151.7 | 145.2 | -6.433 | -4.24 | 4.376 | 7.952 | within | calibration-unstable, last-step fork spread 10.9 % |
| GoMuxFilterBench.filter | request=query | 1 | ns/op | 206.1 | 190.5 | -15.57 | -7.56 | 6.97 | 5.497 | beyond | calibration-unstable, last-step fork spread 8.07 % |
| GoMuxFilterBench.filterShared4 | request=match | 4 | ns/op | 475.6 | 354.2 | -121.4 | -25.5 | 50.28 | 78.4 | beyond | calibration-unstable, last-step fork spread 19.3 % |
| GoMuxFilterBench.filterShared4 | request=miss | 4 | ns/op | 495.7 | 386.2 | -109.4 | -22.1 | 64.98 | 85.04 | beyond | calibration-unstable, last-step fork spread 23.7 % |
| GoMuxFilterBench.filterShared4 | request=query | 4 | ns/op | 487.8 | 357.8 | -130.0 | -26.6 | 46.73 | 47.05 | beyond | calibration-unstable, last-step fork spread 15.6 % |
| OutboundBench.reliable_p1 | regime=empty,work=2000 | 2 | ns/op | 2722.0 | 2682.0 | -39.45 | -1.45 | 42.02 | 57.86 | within |  |
| OutboundBench.reliable_p1 | regime=full,work=2000 | 2 | ns/op | 1484.0 | 1402.0 | -81.53 | -5.49 | 48.66 | 40.85 | beyond |  |
| OutboundBench.reliable_p2 | regime=empty,work=2000 | 3 | ns/op | 4087.0 | 4066.0 | -20.27 | -0.496 | 40.55 | 50.04 | within |  |
| OutboundBench.reliable_p2 | regime=full,work=2000 | 3 | ns/op | 1357.0 | 1160.0 | -197.0 | -14.5 | 46.55 | 56.79 | beyond | calibration-unstable, last-step fork spread 12.2 % |
| OutboundBench.reliable_p4 | regime=empty,work=2000 | 5 | ns/op | 8175.0 | 7903.0 | -272.7 | -3.34 | 103.3 | 242.3 | beyond |  |
| OutboundBench.reliable_p4 | regime=full,work=2000 | 5 | ns/op | 1346.0 | 904.6 | -441.2 | -32.8 | 89.34 | 131.2 | beyond | calibration-unstable, last-step fork spread 16.9 % |
| OutboundBench.reliable_p8 | regime=empty,work=2000 | 9 | ns/op | 16900.0 | 16760.0 | -139.6 | -0.826 | 84.81 | 967.1 | within |  |
| OutboundBench.reliable_p8 | regime=full,work=2000 | 9 | ns/op | 1724.0 | 915.1 | -809.1 | -46.9 | 145.2 | 297.5 | beyond | calibration-unstable, last-step fork spread 44.3 % |
| OutboundBench.telemetry_p1 | regime=empty,work=2000 | 2 | ns/op | 1412.0 | 1413.0 | 1.529 | 0.108 | 34.37 | 39.6 | within |  |
| OutboundBench.telemetry_p1 | regime=full,work=2000 | 2 | ns/op | 1303.0 | 1318.0 | 14.26 | 1.09 | 108.5 | 71.5 | within |  |
| OutboundBench.telemetry_p2 | regime=empty,work=2000 | 3 | ns/op | 3433.0 | 3422.0 | -11.01 | -0.321 | 43.51 | 75.85 | within |  |
| OutboundBench.telemetry_p2 | regime=full,work=2000 | 3 | ns/op | 1220.0 | 1183.0 | -37.85 | -3.1 | 209.6 | 145.3 | within | calibration-unstable, last-step fork spread 25.1 % |
| OutboundBench.telemetry_p4 | regime=empty,work=2000 | 5 | ns/op | 7879.0 | 7844.0 | -35.28 | -0.448 | 82.37 | 250.9 | within |  |
| OutboundBench.telemetry_p4 | regime=full,work=2000 | 5 | ns/op | 1116.0 | 1067.0 | -48.74 | -4.37 | 213.8 | 51.11 | within | calibration-unstable, last-step fork spread 18.5 % |
| OutboundBench.telemetry_p8 | regime=empty,work=2000 | 9 | ns/op | 17790.0 | 17240.0 | -553.8 | -3.11 | 360.0 | 920.8 | within |  |
| OutboundBench.telemetry_p8 | regime=full,work=2000 | 9 | ns/op | 1491.0 | 1710.0 | 219.2 | 14.7 | 322.6 | 294.4 | within | calibration-unstable, last-step fork spread 15.5 % |

### Other benchmarks (one jar)

| benchmark | mode | params | unit | median | min | max | JMH error | runs | note |
|---|---|---|---|---|---|---|---|---|---|
| Controls.consumed | avgt |  | ns/op | 3.65 | 3.648 | 3.661 | 0.004468 | 6 |  |
| DigestBench.fingerprint | avgt | shape=64k | ns/op | 615100.0 | 611100.0 | 954100.0 | 172900.0 | 6 | calibration-unstable, last-step fork spread 195.0 % |
| DigestBench.fingerprint | avgt | shape=nested | ns/op | 49830.0 | 49630.0 | 50400.0 | 348.2 | 6 |  |
| DigestBench.fingerprint | avgt | shape=numbers | ns/op | 7077.0 | 6469.0 | 7680.0 | 723.3 | 6 | calibration-unstable, last-step fork spread 57.7 % |
| DigestBench.fingerprint | avgt | shape=small | ns/op | 518.4 | 425.6 | 594.0 | 67.68 | 6 | calibration-unstable, last-step fork spread 75.8 % |
| DigestBench.fingerprint | avgt | shape=typical | ns/op | 5359.0 | 5068.0 | 5520.0 | 166.9 | 6 | calibration-unstable, last-step fork spread 38.8 % |
| DigestBench.fingerprint | avgt | shape=unicode | ns/op | 1214.0 | 985.4 | 1274.0 | 187.2 | 6 | calibration-unstable, last-step fork spread 59.9 % |
| StructBench.jsonToStruct | avgt | shape=64k | us/op | 283.2 | 281.6 | 287.1 | 3.436 | 6 | calibration-unstable, last-step fork spread 5.25 % |
| StructBench.jsonToStruct | avgt | shape=nested | us/op | 7.749 | 7.709 | 7.781 | 0.05008 | 6 |  |
| StructBench.jsonToStruct | avgt | shape=numbers | us/op | 4.577 | 4.564 | 4.658 | 0.03757 | 6 |  |
| StructBench.jsonToStruct | avgt | shape=small | us/op | 0.1407 | 0.1395 | 0.1433 | 0.001038 | 6 | calibration-unstable, last-step fork spread 5.38 % |
| StructBench.jsonToStruct | avgt | shape=typical | us/op | 1.285 | 1.278 | 1.301 | 0.01152 | 6 | calibration-unstable, last-step fork spread 5.99 % |
| StructBench.jsonToStruct | avgt | shape=unicode | us/op | 0.5495 | 0.5463 | 0.5769 | 0.01213 | 6 | calibration-unstable, last-step fork spread 9.48 % |
| StructBench.jsonToStruct | thrpt | shape=64k | ops/us | 0.00353 | 0.003471 | 0.003562 | 3.774e-05 | 6 | calibration-unstable, last-step fork spread 5.42 % |
| StructBench.jsonToStruct | thrpt | shape=nested | ops/us | 0.1279 | 0.1272 | 0.1293 | 0.00136 | 6 |  |
| StructBench.jsonToStruct | thrpt | shape=numbers | ops/us | 0.2177 | 0.2149 | 0.2197 | 0.00165 | 6 |  |
| StructBench.jsonToStruct | thrpt | shape=small | ops/us | 7.067 | 6.843 | 7.182 | 0.08638 | 6 | calibration-unstable, last-step fork spread 6.93 % |
| StructBench.jsonToStruct | thrpt | shape=typical | ops/us | 0.7717 | 0.765 | 0.7833 | 0.007772 | 6 |  |
| StructBench.jsonToStruct | thrpt | shape=unicode | ops/us | 1.818 | 1.784 | 1.855 | 0.03575 | 6 | calibration-unstable, last-step fork spread 13.3 % |
| StructBench.structToJsonReference | avgt | shape=64k | us/op | 806.8 | 803.1 | 811.0 | 5.667 | 6 | library reference, on no service path; calibration-unstable, last-step fork spread 6.22 % |
| StructBench.structToJsonReference | avgt | shape=nested | us/op | 22.39 | 22.02 | 22.74 | 0.2688 | 6 | library reference, on no service path |
| StructBench.structToJsonReference | avgt | shape=numbers | us/op | 3.701 | 3.653 | 3.73 | 0.02581 | 6 | library reference, on no service path; calibration-unstable, last-step fork spread 9.95 % |
| StructBench.structToJsonReference | avgt | shape=small | us/op | 0.225 | 0.217 | 0.2292 | 0.003393 | 6 | library reference, on no service path; calibration-unstable, last-step fork spread 12.7 % |
| StructBench.structToJsonReference | avgt | shape=typical | us/op | 3.164 | 3.104 | 3.187 | 0.02706 | 6 | library reference, on no service path; calibration-unstable, last-step fork spread 10.4 % |
| StructBench.structToJsonReference | avgt | shape=unicode | us/op | 0.8728 | 0.8655 | 0.8806 | 0.0063 | 6 | library reference, on no service path |
| StructBench.structToJsonReference | thrpt | shape=64k | ops/us | 0.001236 | 0.001223 | 0.001243 | 1.054e-05 | 6 | library reference, on no service path |
| StructBench.structToJsonReference | thrpt | shape=nested | ops/us | 0.04495 | 0.04385 | 0.04528 | 0.0004627 | 6 | library reference, on no service path |
| StructBench.structToJsonReference | thrpt | shape=numbers | ops/us | 0.2729 | 0.2688 | 0.2776 | 0.004158 | 6 | library reference, on no service path |
| StructBench.structToJsonReference | thrpt | shape=small | ops/us | 4.402 | 4.32 | 4.534 | 0.06929 | 6 | library reference, on no service path; calibration-unstable, last-step fork spread 10.5 % |
| StructBench.structToJsonReference | thrpt | shape=typical | ops/us | 0.3168 | 0.3121 | 0.3187 | 0.002416 | 6 | library reference, on no service path; calibration-unstable, last-step fork spread 8.38 % |
| StructBench.structToJsonReference | thrpt | shape=unicode | ops/us | 1.142 | 1.13 | 1.156 | 0.01073 | 6 | library reference, on no service path |
| StructBench.structToText | avgt | shape=64k | us/op | 728.4 | 722.5 | 742.9 | 6.541 | 6 |  |
| StructBench.structToText | avgt | shape=nested | us/op | 43.59 | 43.42 | 43.76 | 0.159 | 6 | calibration-unstable, last-step fork spread 5.53 % |
| StructBench.structToText | avgt | shape=numbers | us/op | 4.399 | 4.379 | 4.493 | 0.03551 | 6 |  |
| StructBench.structToText | avgt | shape=small | us/op | 0.08607 | 0.0837 | 0.08763 | 0.001561 | 6 | calibration-unstable, last-step fork spread 7.9 % |
| StructBench.structToText | avgt | shape=typical | us/op | 2.693 | 2.655 | 2.713 | 0.02414 | 6 |  |
| StructBench.structToText | avgt | shape=unicode | us/op | 0.5934 | 0.5734 | 0.6133 | 0.007268 | 6 | calibration-unstable, last-step fork spread 6.59 % |
| StructBench.structToText | thrpt | shape=64k | ops/us | 0.001371 | 0.00134 | 0.001383 | 1.384e-05 | 6 | calibration-unstable, last-step fork spread 5.16 % |
| StructBench.structToText | thrpt | shape=nested | ops/us | 0.02292 | 0.02269 | 0.02302 | 0.0001037 | 6 |  |
| StructBench.structToText | thrpt | shape=numbers | ops/us | 0.2283 | 0.2245 | 0.2289 | 0.001169 | 6 |  |
| StructBench.structToText | thrpt | shape=small | ops/us | 11.71 | 11.45 | 11.8 | 0.143 | 6 | calibration-unstable, last-step fork spread 5.15 % |
| StructBench.structToText | thrpt | shape=typical | ops/us | 0.3708 | 0.3667 | 0.3748 | 0.003316 | 6 |  |
| StructBench.structToText | thrpt | shape=unicode | ops/us | 1.671 | 1.646 | 1.722 | 0.02163 | 6 | calibration-unstable, last-step fork spread 18.3 % |

### Attempts

| attempt | cell | pair | try | status | used | causes |
|---|---|---|---|---|---|---|
| p5-10-aa-p0-t1 | aa | 0 | 1 | valid | yes | - |
| p5-10-aa-p1-t1 | aa | 1 | 1 | valid | yes | - |
| p5-10-aa-p2-t1 | aa | 2 | 1 | valid | yes | - |
| p5-10-aa-p3-t1 | aa | 3 | 1 | valid | yes | - |
| p5-10-aa-p4-t1 | aa | 4 | 1 | valid | yes | - |
| p5-10-ab-p0-t1 | ab | 0 | 1 | valid | yes | - |
| p5-10-ab-p1-t1 | ab | 1 | 1 | valid | yes | - |
| p5-10-ab-p2-t1 | ab | 2 | 1 | valid | yes | - |
| p5-10-ab-p3-t1 | ab | 3 | 1 | valid | yes | - |
| p5-10-ab-p4-t1 | ab | 4 | 1 | valid | yes | - |
| p5-10-one-p0-t1 | one | 0 | 1 | valid | yes | - |
| p5-10-one-p1-t1 | one | 1 | 1 | valid | yes | - |
| p5-10-one-p2-t1 | one | 2 | 1 | valid | yes | - |

### Calibration

| attempt | set | step | try | result |
|---|---|---|---|---|
| p5-10-cal-ab-s0-t1 | ab | 0 | 1 | unstable |
| p5-10-cal-ab-s1-t1 | ab | 1 | 1 | unstable |
| p5-10-cal-ab-s2-t1 | ab | 2 | 1 | unstable |
| p5-10-cal-ab-s3-t1 | ab | 3 | 1 | unstable |
| p5-10-cal-one-s0-t1 | one | 0 | 1 | unstable |
| p5-10-cal-one-s1-t1 | one | 1 | 1 | unstable |
| p5-10-cal-one-s2-t1 | one | 2 | 1 | unstable |
| p5-10-cal-one-s3-t1 | one | 3 | 1 | unstable |

| set | outcome | step | calibration-unstable rows | from attempts |
|---|---|---|---|---|
| ab | held-last | 3 | 11 | p5-10-cal-ab-s3-t1 |
| one | held-last | 3 | 24 | p5-10-cal-one-s3-t1 |
<!-- END GENERATED -->
