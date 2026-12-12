# Loadgen self-test

plan 0214b9d6da5a537d8145fedc9bb1039479406d94439672e8c2f1e57683cc49b1
jar e6af1308b0973506bd8faf52866e0dec2e894dd4c0e7ca9922d1a998639c3277
fingerprint 17a2e0746fc47ee8f061b2fa25d57d7108e7f812871d37e5cf5bcb4a29686e35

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
| p6-9-st-lg-open-1 | java | go |  | 2026-12-12T07:59:15.141569Z | passed |  | within | none |
| p6-9-st-lg-reads-1 | java | go |  | 2026-12-12T08:02:57.477499Z | passed |  | within | none |
| p6-9-st-lg-ab-on1-1 | java | go |  | 2026-12-12T08:09:11.957951Z | passed |  | within | none |
| p6-9-st-lg-ab-off1-1 | java | go |  | 2026-12-12T08:12:50.660267Z | passed |  | within | control-api: die 5, start 5, restart_count 5 |
| p6-9-st-lg-ab-off2-1 | java | go |  | 2026-12-12T08:17:15.061211Z | passed |  | within | none |
| p6-9-st-lg-ab-on2-1 | java | go |  | 2026-12-12T08:21:27.163583Z | passed |  | within | none |
| p6-9-st-lg-default-1 | java | go |  | 2026-12-12T08:25:45.227786Z | passed |  | within | none |

## Superseded attempts

Attempts made on earlier code. They are published and listed here, and they are not counted.

| label | side | cell | start | result | cause | fingerprint |
| --- | --- | --- | --- | --- | --- | --- |

## Levels

go-open-100: failed: missing
go-open-1000: failed: missing
go-open-5000: failed: missing
go-idle-100: failed: missing
go-idle-1000: failed: missing
go-idle-2500: failed: missing
go-rest: failed: missing
java-open-100: failed: missing
java-open-1000: failed: missing
java-open-5000: failed: missing
java-idle-100: failed: missing
java-idle-1000: failed: missing
java-idle-2500: failed: missing
java-rest: failed: missing

## Figures

p6-9-st-lg-ab-off1-1 open steady_receipt_count=6000 steady_receipt_p99=254847
p6-9-st-lg-ab-off2-1 open steady_receipt_count=6000 steady_receipt_p99=262655
p6-9-st-lg-ab-on1-1 open steady_receipt_count=6000 steady_receipt_p99=18063
p6-9-st-lg-ab-on2-1 open steady_receipt_count=6000 steady_receipt_p99=17215
p6-9-st-lg-default-1 open steady_receipt_count=6000 steady_receipt_p99=18927
p6-9-st-lg-open-1 open steady_receipt_count=6000 steady_receipt_p99=1784831

