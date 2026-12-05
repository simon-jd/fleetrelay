# Loadgen self-test

plan 0214b9d6da5a537d8145fedc9bb1039479406d94439672e8c2f1e57683cc49b1
jar c0e0c835ac8570365c4743b1a7ff649d57eb3b0252f37b76444446b4b59ffd26
fingerprint ae4f2528157a2f877875a5fdd688b6f2f5ca7925545cc83ed1f053a091f3536f

Instrument checks at low rates, not service results. Each attempt directory holds the raw files:
run.json (git SHA, git status, code fingerprint, image ids, cpusets and limits, the stack overrides,
the exact loadgen argv and CPU pin, the cause of a failure), host-state-before.txt and
host-state-after.txt (machine, CPU topology, load), samplers/ (the stack's cgroup, host and
PostgreSQL samplers) and loadgen/ (summary.json, the HdrHistogram interval logs, cpu.csv, conn.csv,
gc.log, loadgen.log and check.json) and services/ (events.jsonl: the oom, kill, die, start and restart
events of the attempt's service containers while the loadgen ran; state.json: each container's restart
count and OOM flag afterwards). jar.json records the JDK and every jar's SHA-256, images.json the image
builds. check.py recomputes every figure and verdict below from those files. The instrument column is
within or beyond for a run that reached its measured window, not_reached for one that ended before it,
beyond for one that reached it without writing summary.json, and unknown when nothing dates the window.

## Plan

| cell | mode | sessions | rate | warmup_s | steady_s | duration_s | timeout_ms | clients | rest_read | gateway_mem_limit_mib |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| {side}-open-100 | open | 100 | 20 | 10 | 30 |  | 10000 |  |  |  |
| {side}-open-1000 | open | 1000 | 50 | 10 | 30 |  | 10000 |  |  | 2048 |
| {side}-open-5000 | open | 5000 | 100 | 10 | 30 |  | 10000 |  |  | 2048 |
| {side}-idle-100 | idle | 100 |  |  |  | 30 |  |  |  |  |
| {side}-idle-1000 | idle | 1000 |  |  |  | 30 |  |  |  | 2048 |
| {side}-idle-2500 | idle | 2500 |  |  |  | 30 |  |  |  | 2048 |
| {side}-rest | rest |  |  |  |  | 30 |  | 8 | true |  |

## Attempts

| label | side | device_side | cell | start | result | cause | instrument | service events |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| p4-3-r6-go-open-100 | go | go | go-open-100 | 2026-12-05T13:05:53.084709Z | passed |  | within | none |
| p4-3-r6-go-open-1000 | go | go | go-open-1000 | 2026-12-05T13:06:54.882066Z | passed |  | within | none |
| p4-3-r6-go-open-5000 | go | go | go-open-5000 | 2026-12-05T13:08:02.935211Z | passed |  | within | none |
| p4-3-r6-go-idle-100 | go | go | go-idle-100 | 2026-12-05T13:09:42.169420Z | passed |  | within | none |
| p4-3-r6-go-idle-1000 | go | go | go-idle-1000 | 2026-12-05T13:10:31.583610Z | passed |  | within | none |
| p4-3-r6-go-idle-2500 | go | go | go-idle-2500 | 2026-12-05T13:11:23.928850Z | passed |  | within | none |
| p4-3-r6-go-rest | go | go | go-rest | 2026-12-05T13:12:24.108489Z | passed |  | within | none |
| p4-3-r6-java-open-100 | java | go | java-open-100 | 2026-12-05T13:13:14.154311Z | passed |  | within | none |
| p4-3-r6-java-open-1000 | java | go | java-open-1000 | 2026-12-05T13:14:20.943824Z | passed |  | within | control-api: die 1, oom 1, start 1, restart_count 1 |
| p4-3-r6-java-open-5000 | java | go | java-open-5000 | 2026-12-05T13:15:42.943179Z | passed |  | within | control-api: die 1, oom 1, start 1, restart_count 1 |
| p4-3-r6-java-idle-100 | java | go | java-idle-100 | 2026-12-05T13:17:40.011761Z | passed |  | within | none |
| p4-3-r6-java-idle-1000 | java | go | java-idle-1000 | 2026-12-05T13:18:35.580363Z | passed |  | within | none |
| p4-3-r6-java-idle-2500 | java | go | java-idle-2500 | 2026-12-05T13:19:35.824891Z | failed | the run ended before its measured window | not_reached | control-api: die 5, oom 4, start 5, restart_count 5 |
| p4-3-r6-java-rest | java | go | java-rest | 2026-12-05T13:20:43.556613Z | passed |  | within | none |
| p4-3-r6b-java-idle-2500 | java | go | java-idle-2500 | 2026-12-05T13:22:17.753643Z | failed | the run ended before its measured window | not_reached | control-api: die 5, oom 3, start 5, restart_count 5 |
| p4-3-r6c-java-idle-2500 | java | go | java-idle-2500 | 2026-12-05T13:23:23.111527Z | failed | the run ended before its measured window | not_reached | control-api: die 5, oom 4, start 5, restart_count 5 |
| p4-3-r6d-java-idle-2500 | java | go | java-idle-2500 | 2026-12-05T13:24:27.933156Z | failed | the run ended before its measured window | not_reached | control-api: die 5, oom 3, start 5, restart_count 5 |

## Superseded attempts

Attempts made on earlier code. They are published and listed here, and they are not counted.

| label | side | cell | start | result | cause | fingerprint |
| --- | --- | --- | --- | --- | --- | --- |
| p4-3-d0-smoke-go-open-100 | go |  | 2026-12-05T04:06:09.908485Z | passed |  | 881afce56c69 |
| p4-3-d1-go-open-100 | go | go-open-100 | 2026-12-05T04:07:17.230989Z | failed | conn.csv: second 2321163 sum 0 != sessions 100 | 881afce56c69 |
| p4-3-d1-go-open-1000 | go | go-open-1000 | 2026-12-05T04:08:15.897401Z | failed | conn.csv: second 2321225 sum 28 != sessions 1000 | 881afce56c69 |
| p4-3-d1-go-open-5000 | go | go-open-5000 | 2026-12-05T04:09:18.046477Z | failed | receipt.hlog: no intervals; ack.hlog: no intervals; conn.csv: second 2321277 sum 2500 != sessions 5000; conn.csv: second 2321278 sum 81 != sessions 5000; conn.csv: second 2321279 sum 40 != sessions 5000; conn.csv: second 2321280 sum 40 != sessions 5000; conn.csv: second 2321281 sum 2039 != sessions 5000; conn.csv: second 2321282 sum 4977 != sessions 5000; conn.csv: second 2321283 sum 4963 != sessions 5000; conn.csv: second 2321284 sum 4963 != sessions 5000; conn.csv: second 2321304 sum 2069 != sessions 5000; conn.csv: second 2321305 sum 2069 != sessions 5000; conn.csv: second 2321306 sum 3341 != sessions 5000 | 881afce56c69 |
| p4-3-d1-go-idle-100 | go | go-idle-100 | 2026-12-05T04:10:39.397639Z | failed | conn.csv: second 2321354 sum 0 != sessions 100 | 881afce56c69 |
| p4-3-d1-go-idle-1000 | go | go-idle-1000 | 2026-12-05T04:11:27.547676Z | failed | conn.csv: second 2321403 sum 0 != sessions 1000 | 881afce56c69 |
| p4-3-d1-go-idle-2500 | go | go-idle-2500 | 2026-12-05T04:12:16.395855Z | failed | conn.csv: second 2321451 sum 0 != sessions 2500 | 881afce56c69 |
| p4-3-d1-go-rest | go | go-rest | 2026-12-05T04:13:04.816797Z | passed |  | 881afce56c69 |
| p4-3-d1-java-open-100 | java | java-open-100 | 2026-12-05T04:13:53.759665Z | passed |  | 881afce56c69 |
| p4-3-d1-java-open-1000 | java | java-open-1000 | 2026-12-05T04:14:58.044081Z | failed | loadgen exit 1; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; summary.json: clock check start is missing; the run is void; summary.json: clock check end is missing; the run is void; conn.csv: steady_from_ns is missing | 881afce56c69 |
| p4-3-d1-java-open-5000 | java | java-open-5000 | 2026-12-05T04:15:51.811574Z | failed | loadgen exit 1; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; summary.json: clock check start is missing; the run is void; summary.json: clock check end is missing; the run is void; conn.csv: steady_from_ns is missing | 881afce56c69 |
| p4-3-d1-java-idle-100 | java | java-idle-100 | 2026-12-05T04:17:25.996145Z | failed | conn.csv: second 2321765 sum 0 != sessions 100 | 881afce56c69 |
| p4-3-d1-java-idle-1000 | java | java-idle-1000 | 2026-12-05T04:18:18.518466Z | failed | conn.csv: second 2321819 sum 0 != sessions 1000 | 881afce56c69 |
| p4-3-d1-java-idle-2500 | java | java-idle-2500 | 2026-12-05T04:19:13.068920Z | failed | conn.csv: sessions_connected_ns is missing | 881afce56c69 |
| p4-3-d1-java-rest | java | java-rest | 2026-12-05T04:20:05.554243Z | passed |  | 881afce56c69 |
| p4-3-d2-diag-go-open-5000-m1024 | go |  | 2026-12-05T04:49:31.618730Z | failed | receipt.hlog: no intervals; ack.hlog: no intervals | 0555b1c2cdbf |
| p4-3-d2-diag-java-open-5000-m2048 | java |  | 2026-12-05T04:50:57.187117Z | failed | loadgen exit 1; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; summary.json: clock check start is missing; the run is void; summary.json: clock check end is missing; the run is void; conn.csv: sessions_closing_ns is missing; cpu.csv: missing | 0555b1c2cdbf |
| p4-3-d3-diag-go-open-5000-m1024 | go |  | 2026-12-05T04:57:41.952352Z | passed |  | c1834231c2a7 |
| p4-3-d3-diag-java-open-5000-m2048 | java |  | 2026-12-05T04:59:24.943649Z | failed | loadgen exit 1; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; summary.json: clock check start is missing; the run is void; summary.json: clock check end is missing; the run is void; conn.csv: sessions_closing_ns is missing; cpu.csv: missing | c1834231c2a7 |
| p4-3-d4-diag-java-open-5000-m2048 | java |  | 2026-12-05T05:30:30.424135Z | passed |  | e3a52724a363 |
| p4-3-d5-go-open-100 | go | go-open-100 | 2026-12-05T05:39:05.160896Z | passed |  | e3a52724a363 |
| p4-3-d5-go-open-1000 | go | go-open-1000 | 2026-12-05T05:40:05.002225Z | passed |  | e3a52724a363 |
| p4-3-d5-go-open-5000 | go | go-open-5000 | 2026-12-05T05:41:12.261412Z | passed |  | e3a52724a363 |
| p4-3-d5-go-idle-100 | go | go-idle-100 | 2026-12-05T05:42:51.410556Z | passed |  | e3a52724a363 |
| p4-3-d5-go-idle-1000 | go | go-idle-1000 | 2026-12-05T05:43:39.703077Z | passed |  | e3a52724a363 |
| p4-3-d5-go-idle-2500 | go | go-idle-2500 | 2026-12-05T05:44:31.487803Z | passed |  | e3a52724a363 |
| p4-3-d5-go-rest | go | go-rest | 2026-12-05T05:45:29.519683Z | passed |  | e3a52724a363 |
| p4-3-d5-java-open-100 | java | java-open-100 | 2026-12-05T05:47:09.230456Z | passed |  | e3a52724a363 |
| p4-3-d5-java-open-1000 | java | java-open-1000 | 2026-12-05T05:48:15.067350Z | passed |  | e3a52724a363 |
| p4-3-d5-java-open-5000 | java | java-open-5000 | 2026-12-05T05:49:26.879800Z | passed |  | e3a52724a363 |
| p4-3-d5-java-idle-100 | java | java-idle-100 | 2026-12-05T05:51:15.145297Z | passed |  | e3a52724a363 |
| p4-3-d5-java-idle-1000 | java | java-idle-1000 | 2026-12-05T05:52:08.627190Z | passed |  | e3a52724a363 |
| p4-3-d5-java-idle-2500 | java | java-idle-2500 | 2026-12-05T05:53:05.805363Z | passed |  | e3a52724a363 |
| p4-3-d5-java-rest | java | java-rest | 2026-12-05T05:54:09.061939Z | passed |  | e3a52724a363 |
| p4-3-d6-go-open-1000 | go | go-open-1000 | 2026-12-05T06:28:57.619705Z | passed |  | f7d313d1f79a |
| p4-3-d6-go-open-5000 | go | go-open-5000 | 2026-12-05T06:30:10.610118Z | passed |  | 64627b171c7e |
| p4-3-d6-go-idle-100 | go | go-idle-100 | 2026-12-05T06:31:51.321167Z | passed |  | 64627b171c7e |
| p4-3-d6-go-idle-1000 | go | go-idle-1000 | 2026-12-05T06:32:39.463546Z | failed | conn.csv: second 2329878 sum 920 != sessions 1000 | 64627b171c7e |
| p4-3-d6-go-idle-2500 | go | go-idle-2500 | 2026-12-05T06:33:31.460917Z | passed |  | 64627b171c7e |
| p4-3-d6-go-rest | go | go-rest | 2026-12-05T06:34:30.128292Z | passed |  | 64627b171c7e |
| p4-3-r1-go-open-100 | go | go-open-100 | 2026-12-05T06:36:20.971978Z | passed |  | 64627b171c7e |
| p4-3-r1-go-open-1000 | go | go-open-1000 | 2026-12-05T06:37:21.511476Z | passed |  | 64627b171c7e |
| p4-3-r1-go-open-5000 | go | go-open-5000 | 2026-12-05T06:38:31.409254Z | passed |  | 64627b171c7e |
| p4-3-r1-go-idle-100 | go | go-idle-100 | 2026-12-05T06:40:12.338796Z | passed |  | 64627b171c7e |
| p4-3-r1-go-idle-1000 | go | go-idle-1000 | 2026-12-05T06:41:01.105206Z | passed |  | 64627b171c7e |
| p4-3-r1-go-idle-2500 | go | go-idle-2500 | 2026-12-05T06:41:55.148226Z | passed |  | 64627b171c7e |
| p4-3-r1-go-rest | go | go-rest | 2026-12-05T06:42:54.641417Z | passed |  | 64627b171c7e |
| p4-3-r1-java-open-100 | java | java-open-100 | 2026-12-05T06:43:44.845572Z | passed |  | 64627b171c7e |
| p4-3-r1-java-open-1000 | java | java-open-1000 | 2026-12-05T06:44:50.320188Z | failed | loadgen exit 1; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; summary.json: clock check start is missing; the run is void; summary.json: clock check end is missing; the run is void | 64627b171c7e |
| p4-3-r1-java-open-5000 | java | java-open-5000 | 2026-12-05T06:45:19.737520Z | passed |  | 64627b171c7e |
| p4-3-r1-java-idle-100 | java | java-idle-100 | 2026-12-05T06:47:05.840702Z | passed |  | 64627b171c7e |
| p4-3-r1-java-idle-1000 | java | java-idle-1000 | 2026-12-05T06:48:00.984998Z | failed | conn.csv: second 2330804 sum 997 != sessions 1000 | 64627b171c7e |
| p4-3-r1-java-idle-2500 | java | java-idle-2500 | 2026-12-05T06:48:59.277814Z | passed |  | 64627b171c7e |
| p4-3-r1-java-rest | java | java-rest | 2026-12-05T06:50:03.024996Z | passed |  | 64627b171c7e |
| p4-3-r2-go-open-100 | go | go-open-100 | 2026-12-05T06:56:22.642800Z | passed |  | 8791dbee4a86 |
| p4-3-r2-go-open-1000 | go | go-open-1000 | 2026-12-05T06:57:25.648491Z | passed |  | 8791dbee4a86 |
| p4-3-r2-go-open-5000 | go | go-open-5000 | 2026-12-05T06:58:32.843292Z | passed |  | 8791dbee4a86 |
| p4-3-r2-go-idle-100 | go | go-idle-100 | 2026-12-05T07:00:10.886787Z | passed |  | 8791dbee4a86 |
| p4-3-r2-go-idle-1000 | go | go-idle-1000 | 2026-12-05T07:00:59.157558Z | passed |  | 8791dbee4a86 |
| p4-3-r2-go-idle-2500 | go | go-idle-2500 | 2026-12-05T07:01:51.287669Z | passed |  | 8791dbee4a86 |
| p4-3-r2-go-rest | go | go-rest | 2026-12-05T07:02:49.776665Z | passed |  | 8791dbee4a86 |
| p4-3-r2-java-open-100 | java | java-open-100 | 2026-12-05T07:03:38.950241Z | passed |  | 8791dbee4a86 |
| p4-3-r2-java-open-1000 | java | java-open-1000 | 2026-12-05T07:04:45.003663Z | passed |  | 8791dbee4a86 |
| p4-3-r2-java-open-5000 | java | java-open-5000 | 2026-12-05T07:05:58.521047Z | failed | loadgen exit 1; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; summary.json: clock check start is missing; the run is void; summary.json: clock check end is missing; the run is void; conn.csv: steady_from_ns is missing | 8791dbee4a86 |
| p4-3-r2-java-idle-100 | java | java-idle-100 | 2026-12-05T07:08:53.625903Z | passed |  | 8791dbee4a86 |
| p4-3-r2-java-idle-1000 | java | java-idle-1000 | 2026-12-05T07:09:46.197541Z | passed |  | 8791dbee4a86 |
| p4-3-r2-java-idle-2500 | java | java-idle-2500 | 2026-12-05T07:10:43.548015Z | passed |  | 8791dbee4a86 |
| p4-3-r2-java-rest | java | java-rest | 2026-12-05T07:11:49.996444Z | passed |  | 8791dbee4a86 |
| p4-3-r2b-java-open-5000 | java | java-open-5000 | 2026-12-05T07:13:16.802620Z | passed |  | 8791dbee4a86 |
| p4-3-r3-go-open-100 | go | go-open-100 | 2026-12-05T08:27:58.461111Z | passed |  | 74238d07e336 |
| p4-3-r3-go-open-1000 | go | go-open-1000 | 2026-12-05T08:28:59.174056Z | passed |  | 74238d07e336 |
| p4-3-r3-go-open-5000 | go | go-open-5000 | 2026-12-05T08:30:06.479958Z | passed |  | 74238d07e336 |
| p4-3-r3-go-idle-100 | go | go-idle-100 | 2026-12-05T08:31:45.808387Z | passed |  | 74238d07e336 |
| p4-3-r3-go-idle-1000 | go | go-idle-1000 | 2026-12-05T08:32:34.731077Z | passed |  | 74238d07e336 |
| p4-3-r3-go-idle-2500 | go | go-idle-2500 | 2026-12-05T08:33:27.085087Z | passed |  | 74238d07e336 |
| p4-3-r3-go-rest | go | go-rest | 2026-12-05T08:34:25.617058Z | passed |  | 74238d07e336 |
| p4-3-r3-java-open-100 | java | java-open-100 | 2026-12-05T08:35:14.681461Z | passed |  | 74238d07e336 |
| p4-3-r3-java-open-1000 | java | java-open-1000 | 2026-12-05T08:36:23.387383Z | passed |  | 74238d07e336 |
| p4-3-r3-java-open-5000 | java | java-open-5000 | 2026-12-05T08:37:43.771197Z | failed | loadgen exit 1; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; summary.json: clock check start is missing; the run is void; summary.json: clock check end is missing; the run is void; conn.csv: steady_from_ns is missing | 74238d07e336 |
| p4-3-r3-java-idle-100 | java | java-idle-100 | 2026-12-05T08:40:41.525520Z | passed |  | 74238d07e336 |
| p4-3-r3-java-idle-1000 | java | java-idle-1000 | 2026-12-05T08:41:36.277111Z | passed |  | 74238d07e336 |
| p4-3-r3-java-idle-2500 | java | java-idle-2500 | 2026-12-05T08:42:34.055380Z | failed | conn.csv: sessions_connected_ns is missing | 74238d07e336 |
| p4-3-r3-java-rest | java | java-rest | 2026-12-05T08:43:40.001291Z | passed |  | 74238d07e336 |
| p4-3-r4-go-open-100 | go | go-open-100 | 2026-12-05T08:48:40.617508Z | passed |  | cfc263a71422 |
| p4-3-r4-go-open-1000 | go | go-open-1000 | 2026-12-05T08:49:41.143098Z | passed |  | cfc263a71422 |
| p4-3-r4-go-open-5000 | go | go-open-5000 | 2026-12-05T08:50:48.286884Z | passed |  | cfc263a71422 |
| p4-3-r4-go-idle-100 | go | go-idle-100 | 2026-12-05T08:52:27.993146Z | passed |  | cfc263a71422 |
| p4-3-r4-go-idle-1000 | go | go-idle-1000 | 2026-12-05T08:53:16.683567Z | passed |  | cfc263a71422 |
| p4-3-r4-go-idle-2500 | go | go-idle-2500 | 2026-12-05T08:54:09.166490Z | passed |  | cfc263a71422 |
| p4-3-r4-go-rest | go | go-rest | 2026-12-05T08:55:07.626350Z | passed |  | cfc263a71422 |
| p4-3-r4-java-open-100 | java | java-open-100 | 2026-12-05T08:55:56.856803Z | passed |  | cfc263a71422 |
| p4-3-r4-java-open-1000 | java | java-open-1000 | 2026-12-05T08:57:05.396213Z | failed | loadgen exit 1; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; summary.json: clock check start is missing; the run is void; summary.json: clock check end is missing; the run is void | cfc263a71422 |
| p4-3-r4-java-open-5000 | java | java-open-5000 | 2026-12-05T08:57:38.219412Z | failed | loadgen exit 1; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; receipt.hlog: missing; ack.hlog: missing; lag.hlog: missing; summary.json: clock check start is missing; the run is void; summary.json: clock check end is missing; the run is void; conn.csv: steady_from_ns is missing | cfc263a71422 |
| p4-3-r4-java-idle-100 | java | java-idle-100 | 2026-12-05T09:00:37.803846Z | passed |  | cfc263a71422 |
| p4-3-r4-java-idle-1000 | java | java-idle-1000 | 2026-12-05T09:01:33.874021Z | passed |  | cfc263a71422 |
| p4-3-r4-java-idle-2500 | java | java-idle-2500 | 2026-12-05T09:02:31.411795Z | passed |  | cfc263a71422 |
| p4-3-r4-java-rest | java | java-rest | 2026-12-05T09:03:37.322745Z | passed |  | cfc263a71422 |
| p4-3-r5-go-open-100 | go | go-open-100 | 2026-12-05T11:31:04.565051Z | passed |  | 98b294c71def |
| p4-3-r5-go-open-1000 | go | go-open-1000 | 2026-12-05T11:32:07.226330Z | passed |  | 98b294c71def |
| p4-3-r5-go-open-5000 | go | go-open-5000 | 2026-12-05T11:33:16.192291Z | passed |  | 98b294c71def |
| p4-3-r5-go-idle-100 | go | go-idle-100 | 2026-12-05T11:34:57.518858Z | passed |  | 98b294c71def |
| p4-3-r5-go-idle-1000 | go | go-idle-1000 | 2026-12-05T11:35:48.165090Z | passed |  | 98b294c71def |
| p4-3-r5-go-idle-2500 | go | go-idle-2500 | 2026-12-05T11:36:42.108879Z | passed |  | 98b294c71def |
| p4-3-r5-go-rest | go | go-rest | 2026-12-05T11:37:43.211747Z | passed |  | 98b294c71def |
| p4-3-r5-java-open-100 | java | java-open-100 | 2026-12-05T11:38:34.211158Z | passed |  | 98b294c71def |
| p4-3-r5-java-open-1000 | java | java-open-1000 | 2026-12-05T11:39:41.758073Z | failed | loadgen exit 1; loadgen failure: lease acquire failed: HTTP -1; the run ended before its measured window | 98b294c71def |
| p4-3-r5-java-open-5000 | java | java-open-5000 | 2026-12-05T11:40:13.888953Z | failed | loadgen exit 1; loadgen failure: lease acquire failed: HTTP -1; the run ended before its measured window | 98b294c71def |
| p4-3-r5-java-idle-100 | java | java-idle-100 | 2026-12-05T11:41:37.417692Z | passed |  | 98b294c71def |
| p4-3-r5-java-idle-1000 | java | java-idle-1000 | 2026-12-05T11:42:32.378319Z | passed |  | 98b294c71def |
| p4-3-r5-java-idle-2500 | java | java-idle-2500 | 2026-12-05T11:43:31.397107Z | passed |  | 98b294c71def |
| p4-3-r5-java-rest | java | java-rest | 2026-12-05T11:44:39.119125Z | passed |  | 98b294c71def |
| p4-3-r5b-java-open-1000 | java | java-open-1000 | 2026-12-05T12:14:05.483774Z | passed |  | 98b294c71def |
| p4-3-r5b-java-open-5000 | java | java-open-5000 | 2026-12-05T12:15:22.442784Z | passed |  | 98b294c71def |

## Levels

go-open-100: within
go-open-1000: within
go-open-5000: within
go-idle-100: within
go-idle-1000: within
go-idle-2500: within
go-rest: within
java-open-100: within
java-open-1000: within
java-open-5000: within
java-idle-100: within
java-idle-1000: within
java-idle-2500: failed: the run ended before its measured window
java-rest: within

## Figures

p4-3-r6-go-idle-100 idle sessions=100
p4-3-r6-go-idle-1000 idle sessions=1000
p4-3-r6-go-idle-2500 idle sessions=2500
p4-3-r6-go-open-100 open steady_receipt_count=600 steady_receipt_p99=254719
p4-3-r6-go-open-1000 open steady_receipt_count=1500 steady_receipt_p99=251007
p4-3-r6-go-open-5000 open steady_receipt_count=3000 steady_receipt_p99=260223
p4-3-r6-go-rest rest requests_per_second=1625.162473 p50=4187 count=48763 elapsed_seconds=30.005000
p4-3-r6-java-idle-100 idle sessions=100
p4-3-r6-java-idle-1000 idle sessions=1000
p4-3-r6-java-open-100 open steady_receipt_count=600 steady_receipt_p99=262015
p4-3-r6-java-open-1000 open steady_receipt_count=1500 steady_receipt_p99=261503
p4-3-r6-java-open-5000 open steady_receipt_count=3000 steady_receipt_p99=317951
p4-3-r6-java-rest rest requests_per_second=1059.790035 p50=5299 count=31799 elapsed_seconds=30.005000

