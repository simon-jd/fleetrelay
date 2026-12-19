# JDBC connection ownership under concurrent startup

This is a separate Java reliability check. It exercises the original `StoreHalfOpenIT.twoStoresConnectingAtOnceTrackTheirOwnSockets` against real PostgreSQL 17.6. It has no part in the Go journal timings.

## Why revisit pool creation?

The [platform-thread CI failure](https://github.com/simon-jd/fleetrelay/actions/runs/50551653337/job/155981877439) timed out acquiring a connection after 1,500 ms. The affected pool held three connections, all active, with room for a fourth. Repeating the unchanged method body 50 times in each mode on [fresh stores](https://github.com/simon-jd/fleetrelay/actions/runs/50552613561) reproduced the timeout twice in default mode and zero times in platform mode. The failure can affect either mode.

An [instrumented baseline](https://github.com/simon-jd/fleetrelay/actions/runs/50552991115) reproduced it once in 200 default rounds and three times in 200 platform rounds. In every failure, at both 250 ms and 900 ms, the affected pool had one waiter, three active connections, no idle connection, no running creator and no queued creator. Its executor had finished exactly three tasks. The other pool reached four. This identifies an unserved waiter with spare capacity. The samples do not reconstruct thread instruction order.

HikariCP 7.0.2 captures a waiter count in `ConcurrentBag.borrow` before `HikariPool.addBagItem` compares that count to its creator queue. Concurrent notifications can arrive out of order. After each successful checkout, FleetRelay now reads the current waiter count. If there is a waiter and the open pool has spare capacity, it asks the same bounded executor to check demand. Hikari still checks queue depth, idle connections and capacity before creating a connection. This adds a waiter-count read on the uncontended path. It does not retry SQL, alter connection limits or extend deadlines.

The [initial candidate](https://github.com/simon-jd/fleetrelay/actions/runs/50553263071) completed both 200-round checks without a stranded waiter. [Pilot logs](pilot/) include every observation, with each file named after the Actions job. Those runs used separate machines and no JVM warmup. Only the paired experiment below is used for timing comparisons.

## Protocol

- A uses `af0c2bc2a5e62e0ddc203b9f867b6b7f5769346f`. B uses `b3db71445fd9ecb6cc1075699de0ca70808c0ac1`. The [harness](../../../scripts/jdbc-cold/) at `7caa93b88a764500db1ab04a781cba8197eb7cdd` takes each revision from Git, instruments the test in a temporary copy and runs Maven with JDK 25. The production source in each copy is unchanged.
- Every round creates an isolated schema and two new stores. Four platform borrower threads per store start at one latch and hold their connections until all calls end. Each pool has a limit of four, a 1,500 ms borrow timeout and a 3 s call budget. The original checks require eight distinct sockets, correct ownership, a failed query on the deliberately broken first socket and seven successful queries. Default and platform select the store thread model. Neither adds a preliminary checkout.
- Each of six Linux x86-64 runners executes both arms in both modes. Odd runners use A then B for default mode and B then A for platform mode. Even runners reverse both orders. Each arm has 8 JVM warmup rounds, 200 timed rounds and 4 cooldown rounds, all on fresh stores. Failures in every phase are retained. Five pairs come from the [first launch](https://github.com/simon-jd/fleetrelay/actions/runs/50553493553). Pair 3 could not download the Maven wrapper and produced zero rounds, so it [ran again](https://github.com/simon-jd/fleetrelay/actions/runs/50553609424) with the same order and counts.
- Latencies use nearest rank over all timed `getConnection` attempts, including timeouts. Successful borrows per second divide successful acquisitions by the duration from latch release to the final completed acquisition, summed across batches. This excludes schema setup, opening the pools and checking the sockets. This rate describes acquisition bursts. It does not measure transactions per second. CV uses the sample standard deviation across six trials.
- Each file records processor model, available CPUs, kernel, JDK, commit and order. `JDBC_BATCH` is the batch duration in ns. `JDBC_ROUND` holds the failure count followed by the eight borrow times in ns. The optional `JDBC_SAMPLE` lines preceding a round capture delayed pools. A stalled round means a snapshot found a waiter below capacity with no idle connection, running creator or queued creator. `JDBC_STATUS` records the Maven result. The original test fails on a missed deadline. The script preserves nonzero exits while still running the other arms.

## Natural scheduling

Each row covers 9,600 attempts across six machines. Rates are the median of six runs. The pooled latency columns include every attempt. Timing a typical checkout does not expose a failure rarer than the reported percentiles.

| Store mode | Arm | Timeouts | P50 / P95 / P99 / P99.9, ms | Successful borrows/s | CV |
|---|---|---:|---|---:|---:|
| Default | A | 2 | 38.596 / 104.579 / 106.501 / 109.951 | 76.649 | 5.73% |
| Default | B | 0 | 39.584 / 104.447 / 106.422 / 108.489 | 76.603 | 1.37% |
| Platform | A | 3 | 40.316 / 104.192 / 106.236 / 110.143 | 76.519 | 5.69% |
| Platform | B | 0 | 40.974 / 104.630 / 106.652 / 111.898 | 76.272 | 1.34% |

The five baseline misses arose in five batches with a stranded waiter. All ran out the full 1,500 ms budget. No warmup or cooldown failed. Only machines 3 and 6 saw the issue. The two-sided paired sign test over machine-level failure counts gives p = 0.5 after dropping four ties. No natural failure was seen in the candidate's 2,400 timed batches. The small number of independent machines leaves uncertainty about the field failure rate.

Across individual pairs, median changes in successful borrows/s were +0.16% (default) and +0.24% (platform). Median paired P99 moved +0.36% and +0.15%, respectively. These are mixed, small changes. Pooled P50 increased in both modes and platform P99.9 rose 1.6%. The reason to keep the change is to prevent stranded borrowers. These results do not establish a speedup.

## Full store coverage

The [store reactor](https://github.com/simon-jd/fleetrelay/actions/runs/50553493553/job/155987606322) ran `FLEETRELAY_REQUIRE_INTEGRATION=1 java/scripts/mvn -B -pl fleetrelay-store -am verify` with the [regression checks](../../../java/fleetrelay-store/src/test/java/dev/fleetrelay/store/StoreHalfOpenIT.java) at `5319724d4fe73a5e65a359af1bb9db1b129268c7`. All 284 store tests passed with zero skips, including 42 half-open cases in each mode, creator backoff, cancellation, shutdown and deadlines. Each mode now repeats the original cold-start test 24 more times and checks four waiting borrowers reuse a single live socket when the pool limit is one.

## Delayed notification fault injection

The [second experiment](https://github.com/simon-jd/fleetrelay/actions/runs/50554170728) isolates the suspected ordering. In a disposable test process, the [probe](../../../scripts/jdbc-cold/ReorderProbe.java) at `efbb46043f170a6d9960a12d873eab38ea45997e` wraps only the first pool's Hikari listener. The native startup ping leaves one idle connection. For the four original borrowers, the wrapper holds notifications that report a single waiter until two higher counts have been forwarded or 200 ms have elapsed. The same gate runs on both arms. Every callback goes to its original recipient exactly once. The second pool, SQL calls, socket checks, caps and deadlines are unchanged. Reflection is confined to the test harness and depends on HikariCP 7.0.2 internals.

The [raw traces](reorder/) record observed delivery order and cumulative gate delay per round in `JDBC_NOTIFY`. The largest observed delay across all phases was 2.730 ms. The common delivery order of waiter counts 2, 3, 1 stranded a borrower in 163 of 163 baseline rounds and zero of 167 candidate rounds. Other observed orders are included below. The gate makes an uncommon scheduling hazard frequent and cannot estimate its production frequency.

Six new runner pairs used the same counterbalancing, with 2 warmup, 16 timed and 2 cooldown rounds per mode and arm. These fault trials are separate from the 200-round natural trials. Each row covers 96 timed batches and 768 borrow attempts.

| Store mode | Arm | Timeouts | P50 / P95 / P99 / P99.9, ms | Median successful borrows/s | CV |
|---|---|---:|---|---:|---:|
| Default | A | 89 | 37.325 / 1500.342 / 1500.406 / 1501.173 | 4.832 | 16.63% |
| Default | B | 0 | 38.535 / 107.017 / 112.300 / 116.687 | 75.444 | 3.49% |
| Platform | A | 90 | 37.040 / 1500.362 / 1500.455 / 1501.478 | 4.998 | 6.32% |
| Platform | B | 0 | 37.478 / 106.262 / 111.854 / 113.638 | 76.060 | 3.28% |

There were 179 timed baseline misses and 179 stalled rounds. No candidate miss or stalled round occurred. In each mode the baseline also missed 11 warmup and 12 cooldown checkouts. The candidate had zero misses outside timing. Combined across modes, the six machines saw 32, 29, 30, 30, 31 and 27 fewer timed misses, respectively. With independent runners, the two-sided paired sign test gives p = 0.03125. Median paired P99 fell 92.85% and 92.89% under this specific fault. No trial establishes a guarantee against every ordering, an unavailable database or a slow dial.

## Reproduction

Use a full Git clone, Linux, JDK 25, Docker, Git, tar, Python 3.10+ and Bash. Permit Testcontainers to start PostgreSQL 17.6. Run each pair number from 1 through 6 on an independent runner. Use fresh runners for the separate fault study. The checkout supplies the Maven wrapper and pinned revisions. The pair script runs all four arms and exits nonzero when any arm fails, including expected baseline timeouts. Inspect each arm's result. Failed setup or missing rounds require investigation before using a run.

~~~bash
# One natural pair across both modes. Replace 1 with the desired runner number.
scripts/jdbc-cold/pair.sh 1
# The corresponding delayed-callback study on a separate runner.
scripts/jdbc-cold/pair.sh 1 --reorder

# Recompute from all published raw samples.
python3 scripts/jdbc-cold/summarize.py docs/evidence/jdbc-cold/pair-*.txt
python3 scripts/jdbc-cold/summarize.py docs/evidence/jdbc-cold/reorder/pair-*.txt
python3 scripts/jdbc-cold/summarize.py docs/evidence/jdbc-cold/pilot/*.txt
~~~

The initial pre-pair probe was committed in `8309f0dd584ae0d22b928a4eef6261831d0932e3`. The pilot job references are temporary validation revisions. Their checkout differs only by a workflow file from that commit (baseline) and `b3db71445fd9ecb6cc1075699de0ca70808c0ac1` (candidate). The paired logs record the tested public source commits directly. The temporary workflows are absent from the default branch.
