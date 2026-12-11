# Phase 5: container memory (P5-11)

<!-- BEGIN GENERATED -->
Recommendation: `-Xmx80m` on every Java service, every Java service at 256 MiB. It held 10 of 10 attempts. This heap is 31.25 percent of the limit.
With the image's own heap setting the smallest control-api limit that held every attempt is 304 MiB.

### Memory of each Java service at idle-1000

MiB, under load / at exit, median of 3 attempts. Limits in MiB: control-api 320, dispatcher 256, gateway-a 256, gateway-b 256.

| part | control-api | dispatcher | gateway-a | gateway-b |
| --- | --- | --- | --- | --- |
| heap | 127.6 / 127.6 | 64.1 / 64.1 | 75.2 / 78.3 | 75.7 / 78.6 |
| class/metaspace | 53.2 / 53.2 | 33.5 / 34.0 | 58.0 / 58.6 | 57.8 / 58.6 |
| thread stacks | 0.5 / 2.7 | 0.5 / 2.0 | 0.6 / 2.1 | 0.6 / 2.0 |
| code cache | 21.6 / 21.9 | 14.8 / 15.2 | 24.8 / 26.1 | 24.8 / 26.0 |
| GC structures | 0.4 / 0.4 | 0.2 / 0.2 | 0.3 / 0.3 | 0.3 / 0.3 |
| Other (NIO direct buffers) | 0.0 / 0.0 | 0.0 / 0.0 | 0.1 / 0.1 | 0.1 / 0.1 |
| internal | 0.4 / 0.4 | 0.4 / 0.4 | 0.5 / 0.5 | 0.5 / 0.5 |
| other NMT categories | 43.6 / 43.7 | 38.8 / 41.8 | 49.5 / 48.7 | 49.9 / 48.6 |
| NMT committed total | 247.3 / 255.9 | 152.3 / 157.7 | 209.6 / 214.2 | 209.4 / 214.6 |
| direct buffers (jdk.DirectBufferStatistics) | 0.0 | 0.0 | 0.0 | 0.0 |
| memory_current (sampled) | 243.2 | 142.8 | 227.3 | 216.2 |
| anon (sampled) | 230.3 | 139.5 | 211.1 | 210.0 |
| file (sampled) | 0.3 | 0.3 | 0.4 | 0.3 |
| rss (sampled) | 256.2 | 165.6 | 236.9 | 235.7 |
| RSS beyond NMT committed | 8.8 | 13.4 | 28.4 | 24.2 |

### Memory of each Java service at open-1000

MiB, under load / at exit, median of 3 attempts. Limits in MiB: control-api 320, dispatcher 256, gateway-a 256, gateway-b 256.

| part | control-api | dispatcher | gateway-a | gateway-b |
| --- | --- | --- | --- | --- |
| heap | 126.4 / 126.4 | 64.1 / 64.1 | 79.4 / 79.4 | 80.3 / 80.3 |
| class/metaspace | 54.7 / 54.8 | 40.6 / 41.1 | 59.0 / 59.3 | 58.9 / 59.3 |
| thread stacks | 0.5 / 2.8 | 0.5 / 2.0 | 0.6 / 2.2 | 0.6 / 2.3 |
| code cache | 29.3 / 29.4 | 22.0 / 22.5 | 30.1 / 30.4 | 29.7 / 30.1 |
| GC structures | 0.4 / 0.4 | 0.2 / 0.2 | 0.3 / 0.3 | 0.3 / 0.3 |
| Other (NIO direct buffers) | 0.0 / 0.0 | 0.0 / 0.0 | 0.2 / 0.1 | 0.2 / 0.2 |
| internal | 0.5 / 0.5 | 0.4 / 0.4 | 0.5 / 0.5 | 0.5 / 0.5 |
| other NMT categories | 46.0 / 43.8 | 42.5 / 43.0 | 48.3 / 49.5 | 48.1 / 49.5 |
| NMT committed total | 257.3 / 258.6 | 170.3 / 173.3 | 218.1 / 221.7 | 218.7 / 222.6 |
| direct buffers (jdk.DirectBufferStatistics) | 0.0 | 0.0 | 0.0 | 0.0 |
| memory_current (sampled) | 251.8 | 172.3 | 236.6 | 229.4 |
| anon (sampled) | 246.9 | 168.8 | 229.5 | 222.6 |
| file (sampled) | 0.3 | 0.3 | 0.4 | 0.4 |
| rss (sampled) | 272.8 | 194.9 | 255.1 | 248.3 |
| RSS beyond NMT committed | 15.8 | 25.4 | 36.2 | 29.5 |

Medians of single rows do not add up exactly. Kernel memory is not measured on its own.

### Smallest control-api limit with the image's own heap setting (gateways and dispatcher at 256 MiB)

Load open-1000-short, 8 attempts per step, a step ends at its first killed or failed attempt.

| step | decision | held | killed | failed | repeated | killed service | peak memory MiB (control-api / dispatcher / gateway-a / gateway-b) | receipt p99 ms | CPU s per 1000 commands (same order) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 256 MiB | rejected | 1 | 1 | 0 | 0 | control-api 1 | 251.3 / 178.2 / 233.5 / 227.0 | 257.15 | 1.811 / 1.628 / 4.96 / 5.06 |
| 272 MiB | rejected | 1 | 1 | 0 | 0 | control-api 1 | 254.2 / 175.1 / 232.8 / 226.8 | 252.03 | 1.638 / 1.517 / 4.603 / 4.423 |
| 288 MiB | rejected | 6 | 1 | 0 | 0 | control-api 1 | 273.2 / 176.2 / 228.9 / 231.4 | 254.78 | 1.63 / 1.546 / 4.779 / 4.587 |
| 304 MiB | accepted | 8 | 0 | 0 | 0 | - | 269.9 / 180.8 / 232.0 / 227.9 | 275.58 | 3.09 / 3.159 / 10.101 / 10.101 |

### Fixed heap sizes with every Java service at 256 MiB

Load open-1000-short, 3 attempts per step, a step ends at its first killed or failed attempt.

| step | decision | held | killed | failed | repeated | killed service | peak memory MiB (control-api / dispatcher / gateway-a / gateway-b) | receipt p99 ms | CPU s per 1000 commands (same order) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| -Xmx112m | rejected | 1 | 1 | 0 | 0 | control-api 1 | 246.9 / 177.8 / 231.4 / 230.2 | 275.2 | 3.109 / 3.109 / 10.189 / 10.086 |
| -Xmx96m | accepted | 3 | 0 | 0 | 0 | - | 252.2 / 183.9 / 228.6 / 231.7 | 254.34 | 1.557 / 1.521 / 4.355 / 4.466 |
| -Xmx80m | accepted | 3 | 0 | 0 | 0 | - | 234.0 / 176.0 / 229.2 / 236.8 | 254.34 | 1.588 / 1.534 / 4.375 / 4.355 |
| -Xmx64m | accepted | 3 | 0 | 0 | 0 | - | 221.1 / 182.7 / 225.7 / 230.1 | 256.89 | 1.671 / 1.708 / 4.573 / 4.652 |
| -Xmx48m | rejected | 0 | 1 | 0 | 0 | control-api 1 | - | - | - |

### The chosen heap size again, longer

Load open-1000, 7 attempts per step, a step ends at its first killed or failed attempt.

| step | decision | held | killed | failed | repeated | killed service | peak memory MiB (control-api / dispatcher / gateway-a / gateway-b) | receipt p99 ms | CPU s per 1000 commands (same order) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| -Xmx80m | accepted | 7 | 0 | 0 | 0 | - | 236.7 / 178.2 / 229.4 / 233.0 | 274.94 | 2.941 / 3.061 / 10.042 / 9.999 |

### Smallest gateway limit with the image's own heap setting (control-api at 320 MiB)

Load open-1000-short, 3 attempts per step, a step ends at its first killed or failed attempt.

| step | decision | held | killed | failed | repeated | killed service | peak memory MiB (control-api / dispatcher / gateway-a / gateway-b) | receipt p99 ms | CPU s per 1000 commands (same order) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 224 MiB | rejected | 1 | 1 | 0 | 0 | control-api 1, gateway-a 1, gateway-b 1 | 285.9 / 180.3 / 224.0 / 224.0 | 272.89 | 2.86 / 2.916 / 9.761 / 9.497 |

### The window

46 attempts in 1 exclusive segment(s), 0 of them void or outside and repeated. 1688 quiet-window samples with 0 hits.
<!-- END GENERATED -->

- `design.json`: the rules, fixed before the first attempt. `prereg.json`: every cell with its options and limits, the
  image ids, the code fingerprint, and the SHA-256 of the design, the shared code and the two source documents.
- `runs/<label>/`: every attempt of the schedule that left a run record. `superseded/<label>/`: other attempts.
- `derived/<label>/<service>.jfr.json.gz`: the native-memory events of a budget attempt, printed with the build JDK and
  bound to the stored record by SHA-256.
- `images/`: `images.json` and the build logs.
- `window/attempts.jsonl`: one row per attempt with its result and cause. `window/` also has the invocations, the
  window events, the host-yield checks, the quiet-window samples and the runner manifest reduced to label and project.
  `window/records/<label>.json` stands for an attempt that left no run record. It is replayed as void.
- `check.py` judges every attempt again from its record, replays the schedule, and recomputes every number
  (`results.json` and the block above). `check.py --write` writes them. `make-prereg.py`, `drive.py` and `publish.py`
  made the files. `common.py` is P5-6's `check.py`.
