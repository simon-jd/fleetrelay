# Phase 5: startup with a plain JVM, a CDS archive and an AOT cache (P5-9)

Raw evidence of docs/java-port/phase5/P5-9.md. `python3 -B check.py` recomputes every number below from
`startup.json`, the cgroup samples and the images files, and checks the invariants;
`--write` rewrites the generated block.

## Layout

- `design.json`: every rule fixed before the first calibration attempt. `reductions` lists what this window does not
  measure and why; `choice` is the rule for the recommended image.
- `images/`: the four images files of the window: `plain.json` (the base image set), `cds.json` and `aot.json` (the
  variants, built from the same tree with `JVM_CACHE`), `plainref.json` (one unmeasured image built with `--base`,
  so that the images tool records the plain images' `app_sha256`).
- `calibration/cal-prereg.json`: the cells the calibration attempts were compared with (the variant mode always
  compares with a cell); `calibration/<label>/`: the plain-against-CDS and plain-against-AOT pairs run before the
  preregistration and the three descriptive class-load runs (one per variant; each Java service's class-load log and
  its summary in `jvm/` and run.json).
- `prereg.json`: one cell per comparison and measurement (variant key `image_set`, each variant's images file and
  image ids, the tool's parameters).
- `runs/<label>/`: counted attempts as the tools wrote them (`run.json`, `startup.json`, `startup-polls.jsonl`, host
  state, samplers; memory halves with their cgroup samples).
- `window/`: ledgers, window events, the neutral summaries of the host-yield checks and the quiet-window monitor, the
  attempt manifest, `records/` for attempts that left no directory, and `window.json` when a segment started
  although the other project had not yielded (its background-load statement).

## Method

- Every repetition is a fresh container (cold start); no repetition is dropped as warm-up. Coordinated omission does
  not apply: no open-loop latency is reported.
- Each counted attempt runs 4 repetitions per variant in AB/BA order (fixed in the design); a cell has five attempts;
  the A/A cell (plain against plain) gives the noise range.
- Statistic: per attempt and side the median and p90; per cell the median of the attempts' medians; a difference
  counts only when strictly greater than the A/A noise range of the same statistic. The p90 columns are, per cell
  and side, the median of the attempts' nearest-rank p90s; they are reported, not judged.
- Calibration attempts are kept like counted ones: an attempt with a quiet-window hit is void and repeated (P5-9
  AM3); the attempts table lists every attempt with its status and causes.
- Gateway failover, SIGTERM to exit and the start against a paused PostgreSQL are not measured (`reductions`).
- Image and archive sizes: per service and variant, the image size `docker image inspect` reports for the
  record's image id, recorded for every image id of the plain, cds and aot images files in
  window/image-sizes.json before the counted runs (with the docker version), and archive.bytes from the images
  files (plain records no archive). A variant record's size_bytes must equal the recorded size of its image id.
  The archive difference is the variant's bytes when plain records no archive. The sizes are a cost figure; the
  decision rule applies to the timed rows only.
- Memory: per run and application service (control-api, dispatcher, gateway-a, gateway-b), the mean
  memory.current (MiB) of the cgroup samples inside the pre-idle window; per side the median of the five
  pairs; the A/A noise rule. The cell is idle with sessions 0, a 60 s pre-idle and duration_seconds 1 (the
  runner requires a positive hold; the hold sends no commands and is not the measured window).

<!-- BEGIN GENERATED -->
### Startup (median of the attempts' medians, ms; p90: median of the attempts' p90s, not judged)

| measurement | service | statistic | comparison | plain | variant | variant - plain | A/A noise | verdict | plain p90 | variant p90 |
|---|---|---|---|---|---|---|---|---|---|---|
| first-command | stack | submit_to_succeeded_ms | plain-vs-cds | 639.9 | 585.6 | -54.2 | 53.5 | beyond | 784.7 | 700.3 |
| first-command | stack | submit_to_succeeded_ms | plain-vs-aot | 632.8 | 551.2 | -81.6 | 53.5 | beyond | 702.1 | 668.7 |
| first-command | stack | all_ready_to_succeeded_ms | plain-vs-cds | 655.7 | 598.4 | -57.3 | 50.7 | beyond | 793.6 | 712.8 |
| first-command | stack | all_ready_to_succeeded_ms | plain-vs-aot | 648.2 | 563.3 | -84.9 | 50.7 | beyond | 718.3 | 680.8 |
| readyz | control-api | started_at_to_ready_ms | plain-vs-cds | 4056.2 | 2959.3 | -1097.0 | 188.8 | beyond | 4181.2 | 3069.8 |
| readyz | control-api | started_at_to_ready_ms | plain-vs-aot | 3971.6 | 2875.5 | -1096.2 | 188.8 | beyond | 5119.7 | 3459.4 |
| readyz | control-api | first_log_line_ms | plain-vs-cds | 110.7 | 109.4 | -1.3 | 9.2 | within | 118.4 | 116.4 |
| readyz | control-api | first_log_line_ms | plain-vs-aot | 112.1 | 111.9 | -0.2 | 9.2 | within | 114.6 | 147.1 |
| readyz | dispatcher | started_at_to_ready_ms | plain-vs-cds | 3036.4 | 2840.1 | -196.3 | 184.3 | beyond | 3165.5 | 2903.3 |
| readyz | dispatcher | started_at_to_ready_ms | plain-vs-aot | 3043.0 | 2892.2 | -150.9 | 184.3 | within | 3117.7 | 3091.8 |
| readyz | dispatcher | first_log_line_ms | plain-vs-cds | 135.2 | 160.9 | 25.7 | 20.4 | beyond | 164.3 | 176.7 |
| readyz | dispatcher | first_log_line_ms | plain-vs-aot | 162.5 | 127.5 | -35.0 | 20.4 | beyond | 183.5 | 160.1 |
| readyz | gateway-a | started_at_to_ready_ms | plain-vs-cds | 4103.9 | 2963.9 | -1140.0 | 88.7 | beyond | 4182.3 | 3098.7 |
| readyz | gateway-a | started_at_to_ready_ms | plain-vs-aot | 3996.4 | 2925.6 | -1070.8 | 88.7 | beyond | 4107.1 | 3078.6 |
| readyz | gateway-a | first_log_line_ms | plain-vs-cds | 97.8 | 100.3 | 2.5 | 5.2 | within | 108.0 | 106.6 |
| readyz | gateway-a | first_log_line_ms | plain-vs-aot | 100.7 | 99.2 | -1.4 | 5.2 | within | 103.5 | 108.2 |

Logging effect (P5-9 AM1.7: the first-log-line difference is beyond the A/A noise, the start-to-/readyz difference within):

- dispatcher plain-vs-aot: first log line -35.0 ms, /readyz -150.9 ms

### Recommended image (the design's choice rule)

| variant | services with a shorter start to /readyz | rows that are longer | saving over the three services (ms) | three images (bytes) | qualifies |
|---|---|---|---|---|---|
| cds | control-api, dispatcher, gateway-a | - | 2433.3 | 1875046068 | true |
| aot | control-api, gateway-a | - | 2317.9 | 1941859122 | true |

Recommended: cds (both qualify; the savings differ by no more than the noise, and its images are smaller). Sum of the three noise ranges: 461.8 ms.

### Memory (mean memory.current over the pre-idle window, MiB)

| comparison | service | side | variant | median | A/A noise | verdict |
|---|---|---|---|---|---|---|
| aa | control-api | A | plain | 168.7 | 11.5 | within |
| aa | control-api | B | plain | 170.0 | 11.5 | within |
| plain-vs-cds | control-api | A | plain | 171.1 | 11.5 | within |
| plain-vs-cds | control-api | B | cds | 167.6 | 11.5 | within |
| plain-vs-aot | control-api | A | plain | 170.8 | 11.5 | within |
| plain-vs-aot | control-api | B | aot | 172.5 | 11.5 | within |
| aa | dispatcher | A | plain | 130.3 | 8.3 | within |
| aa | dispatcher | B | plain | 133.5 | 8.3 | within |
| plain-vs-cds | dispatcher | A | plain | 131.5 | 8.3 | within |
| plain-vs-cds | dispatcher | B | cds | 129.7 | 8.3 | within |
| plain-vs-aot | dispatcher | A | plain | 129.1 | 8.3 | within |
| plain-vs-aot | dispatcher | B | aot | 129.2 | 8.3 | within |
| aa | gateway-a | A | plain | 180.4 | 11.3 | within |
| aa | gateway-a | B | plain | 175.6 | 11.3 | within |
| plain-vs-cds | gateway-a | A | plain | 173.0 | 11.3 | beyond |
| plain-vs-cds | gateway-a | B | cds | 157.4 | 11.3 | beyond |
| plain-vs-aot | gateway-a | A | plain | 176.2 | 11.3 | within |
| plain-vs-aot | gateway-a | B | aot | 175.5 | 11.3 | within |
| aa | gateway-b | A | plain | 159.1 | 6.6 | within |
| aa | gateway-b | B | plain | 155.5 | 6.6 | within |
| plain-vs-cds | gateway-b | A | plain | 163.3 | 6.6 | beyond |
| plain-vs-cds | gateway-b | B | cds | 146.9 | 6.6 | beyond |
| plain-vs-aot | gateway-b | A | plain | 160.9 | 6.6 | beyond |
| plain-vs-aot | gateway-b | B | aot | 171.3 | 6.6 | beyond |

### Image and archive sizes (bytes)

| service | variant | image bytes | archive bytes | image - plain | archive - plain |
|---|---|---|---|---|---|
| control-api | plain | 581468138 | - | - | - |
| control-api | cds | 638717669 | 44949504 | 57249531 | 44949504 |
| control-api | aot | 662821530 | 65118208 | 81353392 | 65118208 |
| dispatcher | plain | 581637668 | - | - | - |
| dispatcher | cds | 595404910 | 10764288 | 13767242 | 10764288 |
| dispatcher | aot | 614051066 | 25731072 | 32413398 | 25731072 |
| gateway-a | plain | 587308605 | - | - | - |
| gateway-a | cds | 640923489 | 42090496 | 53614884 | 42090496 |
| gateway-a | aot | 664986526 | 62197760 | 77677921 | 62197760 |

Image bytes: `docker image inspect` (docker 29.10.1) of every image id of the plain, cds
and aot images files, recorded in window/image-sizes.json before the counted runs. Archive bytes: the
images files' archive.bytes. The sizes are a cost figure next to the timed rows; the decision rule
applies to the timed rows only.

### Archive use (descriptive class-load runs before the preregistration)

| variant | service | archive mapped | app classes from archive | app classes | share | window app_sha256 | P5-2 app_sha256 | P5-2 share | same application as P5-2 |
|---|---|---|---|---|---|---|---|---|---|
| aot | control-api | yes | 4834 | 6156 | 0.785250 | 883367a25171fdca6a253a46c2ba466fb712e2036c83e8324193d1f2bbb21b43 | 7cff9c9f4e02f344c3e52e9cb44d0d121fee9de49667a60e15e885adb13db678 | 0.792719 | yes |
| aot | dispatcher | yes | 843 | 3959 | 0.212933 | eaba912a7aaddc8fbbbf9cdb526590bc66111e4ba999ee1a9e315f806966de98 | 101667ad3a7feaa81f75da18539f7b0fd9049c443a2996a06dc9d89080dfd41e | 0.265011 | yes |
| aot | gateway-a | yes | 4540 | 6904 | 0.657590 | 03a3a476e80d5239036cca90d11b643f047ab5c3e95971531749216346315c0e | b318b7798a4d322404077f3b9e2c81fb4f94f806e9243aea75196c28addad48e | 0.683632 | yes |
| cds | control-api | yes | 4670 | 5991 | 0.779503 | 883367a25171fdca6a253a46c2ba466fb712e2036c83e8324193d1f2bbb21b43 | 7cff9c9f4e02f344c3e52e9cb44d0d121fee9de49667a60e15e885adb13db678 | 0.787123 | yes |
| cds | dispatcher | yes | 821 | 3937 | 0.208534 | eaba912a7aaddc8fbbbf9cdb526590bc66111e4ba999ee1a9e315f806966de98 | 101667ad3a7feaa81f75da18539f7b0fd9049c443a2996a06dc9d89080dfd41e | 0.258801 | yes |
| cds | gateway-a | yes | 4305 | 6668 | 0.645621 | 03a3a476e80d5239036cca90d11b643f047ab5c3e95971531749216346315c0e | b318b7798a4d322404077f3b9e2c81fb4f94f806e9243aea75196c28addad48e | 0.672349 | yes |
| plain | control-api | no | 0 | 5991 | 0.000000 | 883367a25171fdca6a253a46c2ba466fb712e2036c83e8324193d1f2bbb21b43 | 7cff9c9f4e02f344c3e52e9cb44d0d121fee9de49667a60e15e885adb13db678 | 0.000000 | yes |
| plain | dispatcher | no | 0 | 3937 | 0.000000 | eaba912a7aaddc8fbbbf9cdb526590bc66111e4ba999ee1a9e315f806966de98 | 101667ad3a7feaa81f75da18539f7b0fd9049c443a2996a06dc9d89080dfd41e | 0.000000 | yes |
| plain | gateway-a | no | 0 | 6668 | 0.000000 | 03a3a476e80d5239036cca90d11b643f047ab5c3e95971531749216346315c0e | b318b7798a4d322404077f3b9e2c81fb4f94f806e9243aea75196c28addad48e | 0.000000 | yes |

Archive lines the JVM marked unusable (not counted against a variant):

- cds/control-api: JDK default archive /opt/java/openjdk/lib/server/classes.jsa: An error has occurred while processing the shared archive file. Run with -Xlog:aot,cds for details. (filed under the dynamic archive /app/cache/app.jsa opened after it, P5-9 AM2)
- cds/control-api: JDK default archive /opt/java/openjdk/lib/server/classes.jsa: Mismatched values for property jdk.module.enable.native.access: ALL-UNNAMED specified during runtime but not during dump time (filed under the dynamic archive /app/cache/app.jsa opened after it, P5-9 AM2)
- cds/control-api: JDK default archive /opt/java/openjdk/lib/server/classes.jsa: Disabling optimized module handling (filed under the dynamic archive /app/cache/app.jsa opened after it, P5-9 AM2)
- cds/dispatcher: JDK default archive /opt/java/openjdk/lib/server/classes.jsa: An error has occurred while processing the shared archive file. Run with -Xlog:aot,cds for details. (filed under the dynamic archive /app/cache/app.jsa opened after it, P5-9 AM2)
- cds/dispatcher: JDK default archive /opt/java/openjdk/lib/server/classes.jsa: Mismatched values for property jdk.module.enable.native.access: ALL-UNNAMED specified during runtime but not during dump time (filed under the dynamic archive /app/cache/app.jsa opened after it, P5-9 AM2)
- cds/dispatcher: JDK default archive /opt/java/openjdk/lib/server/classes.jsa: Disabling optimized module handling (filed under the dynamic archive /app/cache/app.jsa opened after it, P5-9 AM2)
- cds/gateway-a: JDK default archive /opt/java/openjdk/lib/server/classes.jsa: An error has occurred while processing the shared archive file. Run with -Xlog:aot,cds for details. (filed under the dynamic archive /app/cache/app.jsa opened after it, P5-9 AM2)
- cds/gateway-a: JDK default archive /opt/java/openjdk/lib/server/classes.jsa: Mismatched values for property jdk.module.enable.native.access: ALL-UNNAMED specified during runtime but not during dump time (filed under the dynamic archive /app/cache/app.jsa opened after it, P5-9 AM2)
- cds/gateway-a: JDK default archive /opt/java/openjdk/lib/server/classes.jsa: Disabling optimized module handling (filed under the dynamic archive /app/cache/app.jsa opened after it, P5-9 AM2)
- plain/control-api: JDK default archive /opt/java/openjdk/lib/server/classes.jsa: Mismatched values for property jdk.module.enable.native.access: ALL-UNNAMED specified during runtime but not during dump time
- plain/dispatcher: JDK default archive /opt/java/openjdk/lib/server/classes.jsa: Mismatched values for property jdk.module.enable.native.access: ALL-UNNAMED specified during runtime but not during dump time
- plain/gateway-a: JDK default archive /opt/java/openjdk/lib/server/classes.jsa: Mismatched values for property jdk.module.enable.native.access: ALL-UNNAMED specified during runtime but not during dump time

### Not measured (decided before the first calibration attempt)

- failover: Gateway failover recovery. The failover timer kills gateway-a and does not restart it. Recovery then runs on gateway-b, which is already up. An archive acts only when a JVM starts, so this timer cannot show what an archive saves. The time a restarted gateway needs is bounded by the start-to-/readyz and first-command rows.
- sigterm: SIGTERM to exit. An archive is read when the JVM starts and loads classes; the stop path does not depend on it. The earlier figure for the plain image stays a carry-over.
- silent-pg: Start against a paused PostgreSQL. This part was descriptive and had no decision rule. The instruments self-test (P5-1) already recorded it for the plain images of two services: control-api exits after about 12 s and gateway-a is still up after 300 s. The dispatcher and the two archive variants are not measured.

### Window

| segment | start | end | quiet samples | quiet hits | last host-yield check (UTC) | yielded at the last check | background load |
|---|---|---|---|---|---|---|---|
| s1 | 2026-12-11T18:04:14.962684Z | 2026-12-11T21:19:06.203471Z | 2288 | 0 | 2026-12-11T18:03:59.909728Z | true | - |

Groups voided by the quiet-window summary: 0.

### Attempts

| attempt | kind | cell | k | try | status | used | causes |
|---|---|---|---|---|---|---|---|
| p5-9-cal-2-r17-cds-t1 | cal-r17 | r17-cds | - | 1 | valid | yes | - |
| p5-9-cal-2-r17-cds-t2 | cal-r17 | r17-cds | - | 2 | valid | yes | - |
| p5-9-cal-2-r17-aot-t1 | cal-r17 | r17-aot | - | 1 | valid | yes | - |
| p5-9-cal-2-r17-aot-t2 | cal-r17 | r17-aot | - | 2 | valid | yes | - |
| p5-9-cal-2-classload-aot-t1 | classload | classload.aot | - | 1 | valid | yes | - |
| p5-9-cal-2-classload-cds-t1 | classload | classload.cds | - | 1 | valid | yes | - |
| p5-9-cal-2-classload-plain-t1 | classload | classload.plain | - | 1 | valid | yes | - |
| p5-9-aa-first-command-k0-t1 | counted | aa.first-command | 0 | 1 | valid | yes | - |
| p5-9-aa-first-command-k1-t1 | counted | aa.first-command | 1 | 1 | valid | yes | - |
| p5-9-aa-first-command-k2-t1 | counted | aa.first-command | 2 | 1 | valid | yes | - |
| p5-9-aa-first-command-k3-t1 | counted | aa.first-command | 3 | 1 | valid | yes | - |
| p5-9-aa-first-command-k4-t1 | counted | aa.first-command | 4 | 1 | valid | yes | - |
| p5-9-aa-memory-t1-p0 | counted | aa.memory | 0 | 1 | valid | yes | - |
| p5-9-aa-memory-t1-p1 | counted | aa.memory | 1 | 1 | valid | yes | - |
| p5-9-aa-memory-t1-p2 | counted | aa.memory | 2 | 1 | valid | yes | - |
| p5-9-aa-memory-t1-p3 | counted | aa.memory | 3 | 1 | valid | yes | - |
| p5-9-aa-memory-t1-p4 | counted | aa.memory | 4 | 1 | valid | yes | - |
| p5-9-aa-readyz-control-api-k0-t1 | counted | aa.readyz.control-api | 0 | 1 | valid | yes | - |
| p5-9-aa-readyz-control-api-k1-t1 | counted | aa.readyz.control-api | 1 | 1 | valid | yes | - |
| p5-9-aa-readyz-control-api-k2-t1 | counted | aa.readyz.control-api | 2 | 1 | valid | yes | - |
| p5-9-aa-readyz-control-api-k3-t1 | counted | aa.readyz.control-api | 3 | 1 | valid | yes | - |
| p5-9-aa-readyz-control-api-k4-t1 | counted | aa.readyz.control-api | 4 | 1 | valid | yes | - |
| p5-9-aa-readyz-dispatcher-k0-t1 | counted | aa.readyz.dispatcher | 0 | 1 | valid | yes | - |
| p5-9-aa-readyz-dispatcher-k1-t1 | counted | aa.readyz.dispatcher | 1 | 1 | valid | yes | - |
| p5-9-aa-readyz-dispatcher-k2-t1 | counted | aa.readyz.dispatcher | 2 | 1 | valid | yes | - |
| p5-9-aa-readyz-dispatcher-k3-t1 | counted | aa.readyz.dispatcher | 3 | 1 | valid | yes | - |
| p5-9-aa-readyz-dispatcher-k4-t1 | counted | aa.readyz.dispatcher | 4 | 1 | valid | yes | - |
| p5-9-aa-readyz-gateway-a-k0-t1 | counted | aa.readyz.gateway-a | 0 | 1 | valid | yes | - |
| p5-9-aa-readyz-gateway-a-k1-t1 | counted | aa.readyz.gateway-a | 1 | 1 | valid | yes | - |
| p5-9-aa-readyz-gateway-a-k2-t1 | counted | aa.readyz.gateway-a | 2 | 1 | valid | yes | - |
| p5-9-aa-readyz-gateway-a-k3-t1 | counted | aa.readyz.gateway-a | 3 | 1 | valid | yes | - |
| p5-9-aa-readyz-gateway-a-k4-t1 | counted | aa.readyz.gateway-a | 4 | 1 | valid | yes | - |
| p5-9-aot-first-command-k0-t1 | counted | plain-vs-aot.first-command | 0 | 1 | valid | yes | - |
| p5-9-aot-first-command-k1-t1 | counted | plain-vs-aot.first-command | 1 | 1 | valid | yes | - |
| p5-9-aot-first-command-k2-t1 | counted | plain-vs-aot.first-command | 2 | 1 | valid | yes | - |
| p5-9-aot-first-command-k3-t1 | counted | plain-vs-aot.first-command | 3 | 1 | valid | yes | - |
| p5-9-aot-first-command-k4-t1 | counted | plain-vs-aot.first-command | 4 | 1 | valid | yes | - |
| p5-9-aot-memory-t1-p0 | counted | plain-vs-aot.memory | 0 | 1 | valid | yes | - |
| p5-9-aot-memory-t1-p1 | counted | plain-vs-aot.memory | 1 | 1 | valid | yes | - |
| p5-9-aot-memory-t1-p2 | counted | plain-vs-aot.memory | 2 | 1 | valid | yes | - |
| p5-9-aot-memory-t1-p3 | counted | plain-vs-aot.memory | 3 | 1 | valid | yes | - |
| p5-9-aot-memory-t1-p4 | counted | plain-vs-aot.memory | 4 | 1 | valid | yes | - |
| p5-9-aot-readyz-control-api-k0-t1 | counted | plain-vs-aot.readyz.control-api | 0 | 1 | valid | yes | - |
| p5-9-aot-readyz-control-api-k1-t1 | counted | plain-vs-aot.readyz.control-api | 1 | 1 | valid | yes | - |
| p5-9-aot-readyz-control-api-k2-t1 | counted | plain-vs-aot.readyz.control-api | 2 | 1 | valid | yes | - |
| p5-9-aot-readyz-control-api-k3-t1 | counted | plain-vs-aot.readyz.control-api | 3 | 1 | valid | yes | - |
| p5-9-aot-readyz-control-api-k4-t1 | counted | plain-vs-aot.readyz.control-api | 4 | 1 | valid | yes | - |
| p5-9-aot-readyz-dispatcher-k0-t1 | counted | plain-vs-aot.readyz.dispatcher | 0 | 1 | valid | yes | - |
| p5-9-aot-readyz-dispatcher-k1-t1 | counted | plain-vs-aot.readyz.dispatcher | 1 | 1 | valid | yes | - |
| p5-9-aot-readyz-dispatcher-k2-t1 | counted | plain-vs-aot.readyz.dispatcher | 2 | 1 | valid | yes | - |
| p5-9-aot-readyz-dispatcher-k3-t1 | counted | plain-vs-aot.readyz.dispatcher | 3 | 1 | valid | yes | - |
| p5-9-aot-readyz-dispatcher-k4-t1 | counted | plain-vs-aot.readyz.dispatcher | 4 | 1 | valid | yes | - |
| p5-9-aot-readyz-gateway-a-k0-t1 | counted | plain-vs-aot.readyz.gateway-a | 0 | 1 | valid | yes | - |
| p5-9-aot-readyz-gateway-a-k1-t1 | counted | plain-vs-aot.readyz.gateway-a | 1 | 1 | valid | yes | - |
| p5-9-aot-readyz-gateway-a-k2-t1 | counted | plain-vs-aot.readyz.gateway-a | 2 | 1 | valid | yes | - |
| p5-9-aot-readyz-gateway-a-k3-t1 | counted | plain-vs-aot.readyz.gateway-a | 3 | 1 | valid | yes | - |
| p5-9-aot-readyz-gateway-a-k4-t1 | counted | plain-vs-aot.readyz.gateway-a | 4 | 1 | valid | yes | - |
| p5-9-cds-first-command-k0-t1 | counted | plain-vs-cds.first-command | 0 | 1 | valid | yes | - |
| p5-9-cds-first-command-k1-t1 | counted | plain-vs-cds.first-command | 1 | 1 | valid | yes | - |
| p5-9-cds-first-command-k2-t1 | counted | plain-vs-cds.first-command | 2 | 1 | valid | yes | - |
| p5-9-cds-first-command-k3-t1 | counted | plain-vs-cds.first-command | 3 | 1 | valid | yes | - |
| p5-9-cds-first-command-k4-t1 | counted | plain-vs-cds.first-command | 4 | 1 | valid | yes | - |
| p5-9-cds-memory-t1-p0 | counted | plain-vs-cds.memory | 0 | 1 | valid | yes | - |
| p5-9-cds-memory-t1-p1 | counted | plain-vs-cds.memory | 1 | 1 | valid | yes | - |
| p5-9-cds-memory-t1-p2 | counted | plain-vs-cds.memory | 2 | 1 | valid | yes | - |
| p5-9-cds-memory-t1-p3 | counted | plain-vs-cds.memory | 3 | 1 | valid | yes | - |
| p5-9-cds-memory-t1-p4 | counted | plain-vs-cds.memory | 4 | 1 | valid | yes | - |
| p5-9-cds-readyz-control-api-k0-t1 | counted | plain-vs-cds.readyz.control-api | 0 | 1 | valid | yes | - |
| p5-9-cds-readyz-control-api-k1-t1 | counted | plain-vs-cds.readyz.control-api | 1 | 1 | valid | yes | - |
| p5-9-cds-readyz-control-api-k2-t1 | counted | plain-vs-cds.readyz.control-api | 2 | 1 | valid | yes | - |
| p5-9-cds-readyz-control-api-k3-t1 | counted | plain-vs-cds.readyz.control-api | 3 | 1 | valid | yes | - |
| p5-9-cds-readyz-control-api-k4-t1 | counted | plain-vs-cds.readyz.control-api | 4 | 1 | valid | yes | - |
| p5-9-cds-readyz-dispatcher-k0-t1 | counted | plain-vs-cds.readyz.dispatcher | 0 | 1 | valid | yes | - |
| p5-9-cds-readyz-dispatcher-k1-t1 | counted | plain-vs-cds.readyz.dispatcher | 1 | 1 | valid | yes | - |
| p5-9-cds-readyz-dispatcher-k2-t1 | counted | plain-vs-cds.readyz.dispatcher | 2 | 1 | valid | yes | - |
| p5-9-cds-readyz-dispatcher-k3-t1 | counted | plain-vs-cds.readyz.dispatcher | 3 | 1 | valid | yes | - |
| p5-9-cds-readyz-dispatcher-k4-t1 | counted | plain-vs-cds.readyz.dispatcher | 4 | 1 | valid | yes | - |
| p5-9-cds-readyz-gateway-a-k0-t1 | counted | plain-vs-cds.readyz.gateway-a | 0 | 1 | valid | yes | - |
| p5-9-cds-readyz-gateway-a-k1-t1 | counted | plain-vs-cds.readyz.gateway-a | 1 | 1 | valid | yes | - |
| p5-9-cds-readyz-gateway-a-k2-t1 | counted | plain-vs-cds.readyz.gateway-a | 2 | 1 | valid | yes | - |
| p5-9-cds-readyz-gateway-a-k3-t1 | counted | plain-vs-cds.readyz.gateway-a | 3 | 1 | valid | yes | - |
| p5-9-cds-readyz-gateway-a-k4-t1 | counted | plain-vs-cds.readyz.gateway-a | 4 | 1 | valid | yes | - |
| p5-9-cal-classload-aot-t1 | superseded | - | - | 1 | superseded | no | not a calibration or counted attempt of this window |
| p5-9-cal-classload-aot-t2 | superseded | - | - | 2 | superseded | no | not a calibration or counted attempt of this window |
| p5-9-cal-classload-aot-t3 | superseded | - | - | 3 | superseded | no | not a calibration or counted attempt of this window |
| p5-9-cal-classload-aot-t4 | superseded | - | - | 4 | superseded | no | not a calibration or counted attempt of this window |
| p5-9-cal-classload-aot-t5 | superseded | - | - | 5 | superseded | no | not a calibration or counted attempt of this window |
| p5-9-cal-classload-aot-t6 | superseded | - | - | 6 | superseded | no | not a calibration or counted attempt of this window |
| p5-9-cal-classload-aot-t7 | superseded | - | - | 7 | superseded | no | not a calibration or counted attempt of this window |
| p5-9-cal-classload-aot-t8 | superseded | - | - | 8 | superseded | no | not a calibration or counted attempt of this window |
| p5-9-cal-r17-aot-t1 | superseded | r17-aot | - | 1 | superseded | no | not a calibration or counted attempt of this window |
| p5-9-cal-r17-aot-t2 | superseded | r17-aot | - | 2 | superseded | no | not a calibration or counted attempt of this window |
| p5-9-cal-r17-cds-t1 | superseded | r17-cds | - | 1 | superseded | no | not a calibration or counted attempt of this window |
| p5-9-cal-r17-cds-t2 | superseded | r17-cds | - | 2 | superseded | no | not a calibration or counted attempt of this window |
| p5-9-cal2-r17-aot-t1 | superseded | r17-aot | - | 1 | superseded | no | not a calibration or counted attempt of this window |
| p5-9-cal2-r17-aot-t2 | superseded | r17-aot | - | 2 | superseded | no | not a calibration or counted attempt of this window |
| p5-9-cal2-r17-cds-t1 | superseded | r17-cds | - | 1 | superseded | no | not a calibration or counted attempt of this window |
| p5-9-cal2-r17-cds-t2 | superseded | r17-cds | - | 2 | superseded | no | not a calibration or counted attempt of this window |
<!-- END GENERATED -->
