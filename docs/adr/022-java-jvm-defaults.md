# ADR-022: JVM defaults of the Java images after the phase-5 experiments

## Status

Accepted (java/ implementation line). Date: 2026-12-11. Scope: the `java/` implementation line on branch `java-track`, as in `docs/adr/020-java-port.md` line 3.

ADR-020 decision 7 set the JVM flags of the images from the first spike. This record says which defaults the phase-5 experiments kept, which they changed, and on which numbers.

## Context

- In the lab every Java service runs with one CPU, 256 MiB of memory and 128 pids (`tests/docker/compose.yml`).
- The defaults before this record: the caps in `JAVA_TOOL_OPTIONS` (`-XX:MaxRAMPercentage=50 -XX:InitialRAMPercentage=25 -Xss512k -XX:MaxDirectMemorySize=32m -XX:ReservedCodeCacheSize=48m -XX:MaxMetaspaceSize=128m`), no collector option, no startup archive (`JVM_CACHE=none`), virtual threads, Java 25.
- Phase 5 compared variants of the Java services with each other: the collector ([P5-6](../java-port/phase5/P5-6.md)), the thread model ([P5-7](../java-port/phase5/P5-7.md)), Java 21 against Java 25 ([P5-8](../java-port/phase5/P5-8.md)), startup archives ([P5-9](../java-port/phase5/P5-9.md)) and container memory ([P5-11](../java-port/phase5/P5-11.md)).
- The rules that turn these results into defaults are in [P5-12](../java-port/phase5/P5-12.md). Where the results do not support a change, the old default stays.

## Decision

1. **Collector: no option in the image.** With one CPU the JVM picks Serial by itself. At 1,000 open-loop sessions neither G1 nor ZGC changed the acknowledgement latency by more than the noise.
2. **Threads: virtual threads stay.** Both modes held a median of 500 sessions. A gateway session costs 43.70<!--f p5-7 results/fit/A/slope/median kib_b--> KiB with virtual threads and 177.88<!--f p5-7 results/fit/B/slope/median kib_b--> KiB with platform threads.
3. **Java 25 stays.** control-api and the dispatcher do not run on Java 21, because the store uses `ScopedValue`. P5-8 describes the gateway only and cannot change this default.
4. **Startup: the image now carries a startup archive.** The default of `JVM_CACHE` is <!--t p5-12 results/jvm_cache/chosen-->cds<!--/t-->. A build with `--build-arg JVM_CACHE=none` gives the image without it.
5. **Heap: <!--t p5-12 results/heap/option-->-Xmx80m<!--/t--> is added to `JAVA_TOOL_OPTIONS`.** With this heap every Java service held 1,000 sessions at 256 MiB. All other caps stay. `-Xmx` wins over `MaxRAMPercentage`, so the heap does not grow when the container gets more memory.

## Numbers

`docs/evidence/2026-12-11-phase5-defaults/check.py` compares every figure below with the results file of the package that measured it.

| package | figure | value | noise | source |
|---|---|---|---|---|
| P5-6 | ack p99, ZGC minus G1 | -3.328<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=ack%20p99,service=-]/B_minus_A raw--> ms | 19.2<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=ack%20p99,service=-]/noise raw--> ms | [results](../evidence/2026-12-08-phase5-gc/results.json) |
| P5-6 | ack p99, G1 minus Serial | -13.57<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=ack%20p99,service=-]/B_minus_A raw--> ms | 19.2<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=ack%20p99,service=-]/noise raw--> ms | same |
| P5-6 | control-api memory, G1 minus Serial | 62.19<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=memory.current%20mean%20MiB,service=control-api]/B_minus_A raw--> MiB | 48.09<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=memory.current%20mean%20MiB,service=control-api]/noise raw--> MiB | same |
| P5-7 | sessions held, platform minus virtual threads | 0<!--f p5-7 results/held/B_minus_A raw--> | 1500<!--f p5-7 results/held/noise raw--> | [results](../evidence/2026-12-08-phase5-threads/results.json) |
| P5-7 | gateway memory per session, platform minus virtual threads | 134.18<!--f p5-7 results/fit/slope/B_minus_A kib_b--> KiB | 5.90<!--f p5-7 results/fit/slope/noise kib_b--> KiB | same |
| P5-8 | pinned events per 1,000 commands at the first load level, Java 21 | 0<!--f p5-8 results/levels/l1/rows[statistic=pinned%20events%20per%201000]/A raw--> | 0<!--f p5-8 results/levels/l1/rows[statistic=pinned%20events%20per%201000]/noise raw--> | [results](../evidence/2026-12-11-phase5-pinning/results.json) |
| P5-8 | the same, Java 25 | 0<!--f p5-8 results/levels/l1/rows[statistic=pinned%20events%20per%201000]/B raw--> | same row | same |
| P5-9 | start to /readyz saved by CDS, three services together | 2433.3<!--f p5-9 results/recommendation/variants/cds/saved_ms raw--> ms | 461.8<!--f p5-9 results/recommendation/noise_sum_ms raw--> ms | [README](../evidence/2026-12-11-phase5-startup/README.md) |
| P5-9 | the same, AOT cache | 2317.9<!--f p5-9 results/recommendation/variants/aot/saved_ms raw--> ms | same | same |
| P5-11 | smallest control-api limit with the old heap setting, 1,000 sessions | <!--t p5-11 results/recommendation/control_api_smallest_limit_mib-->304<!--/t--> MiB | - | [results](../evidence/2026-12-11-phase5-memory/results.json) |
| P5-11 | fixed heap that held with every service at 256 MiB | <!--t p5-12 results/heap/mib-->80<!--/t--> MiB | - | same |

Differences smaller than the noise do not count as a result.

## Proof on the new defaults

The lab's eight scenarios, the four combinations of Go and Java control plane and device simulator, and the four mixed-gateway failovers passed on images built from this tree. The runs are listed in [P5-12](../java-port/phase5/P5-12.md).

## Consequences

- A deployment that sets its own `JAVA_TOOL_OPTIONS` replaces every cap above. Another collector or another heap goes into `JDK_JAVA_OPTIONS`.
- control-api is the service that reaches its memory limit first. In P5-7 control-api with virtual threads was killed at 256 MiB in 11 of 15 sweeps, 6 of them at 500 sessions, and in no platform sweep. That comparison was made after the data was seen, and its cause was not measured.
- The fixed heap is the answer to that: it leaves more of the 256 MiB for memory outside the heap. It is also a lower ceiling. A control-api with more live data than this heap exits with an OutOfMemoryError and has to start again.
- Every image build runs one short training start per service, and the images are larger ([sizes](../java-port/phase5/P5-12.md#image-sizes)).
- An archive fits only the JVM and the classes it was made with. If it does not fit, the JVM starts without it, and only the start is slower.

## Not chosen

- **ZGC:** no latency gain beyond the noise at 1,000 sessions. It was killed at the lab's limits and needed 384 MiB per gateway.
- **G1:** no latency gain beyond the noise, and more memory on control-api.
- **Platform threads:** the same number of sessions held, and about four times the gateway memory per session.
- **Java 21:** two of the services do not run on it.
- **AOT cache:** CDS was chosen by P5-9's rule (<!--t p5-9 results/recommendation/why-->both qualify; the savings differ by no more than the noise, and its images are smaller<!--/t-->).
- **A smaller `MaxRAMPercentage` instead of `-Xmx`:** at 256 MiB it cannot set a heap below 126 MiB. `MinRAMPercentage` at the same value can, but P5-11 ran only `-Xmx` under load.

## Not measured

- Any service with more than one CPU. With two CPUs and enough memory the JVM picks G1 by itself, and phase 5 compared the collectors with one CPU only.
- The other caps (`-Xss`, direct memory, code cache, metaspace) as variants. No experiment changed them, so they stay.
- A startup archive together with a fixed heap under 1,000 sessions. P5-9 and P5-11 each measured one of the two. The proof runs use the final combination at the lab's load.
- The Java device simulator under load with a fixed heap. P5-11 used the Go simulators. The Java simulator runs in the proof only.
- Gateway failover with an archive. P5-9 dropped it, because the failover timer does not restart a gateway.
