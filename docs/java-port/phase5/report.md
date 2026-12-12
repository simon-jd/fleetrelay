# Phase 5: JVM experiments

Phase 5 ran six experiments on the Java port. They compare variants of the Java services with each other: the garbage
collector, the thread model, virtual-thread pinning, container memory, startup archives, and small code paths in JMH.
No table here holds a Go number. Phase 4 compares Go with Java, see the [last section](#context-phase-4).

Numbers with a decimal point, and the whole numbers in the tables, carry an HTML comment that names the package and the
key they come from. `docs/evidence/2026-12-12-phase5-report/check.py` reads the key again and compares.

## In short
<!-- class: JO -->

| experiment | question | result |
|---|---|---|
| [collector](#garbage-collector-p5-6) | Does G1 or ZGC lower the latency? | No difference beyond the noise at 1,000 sessions. ZGC and G1 need more memory. Serial stays. |
| [threads](#thread-model-p5-7) | Do platform threads hold more sessions? | No difference beyond the noise. They cost about four times the gateway memory per session. Virtual threads stay. |
| [pinning](#virtual-thread-pinning-p5-8) | Does Java 21 pin virtual threads here, and does Java 25 not? | Pinned events per 1,000 commands: 0<!--f p5-8 results/levels/l1/rows[statistic=pinned%20events%20per%201000]/A raw--> on Java 21, 0<!--f p5-8 results/levels/l1/rows[statistic=pinned%20events%20per%201000]/B raw--> on Java 25 (<!--t p5-8 results/levels/l1/rows[statistic=pinned%20events%20per%201000]/verdict-->within noise<!--/t-->). Java 25 stays. |
| [memory](#container-memory-p5-11) | Which heap lets every Java service run in 256 MiB? | <!--t p5-11 results/recommendation/option-->-Xmx80m<!--/t--> held every attempt. |
| [startup](#startup-p5-9) | Do a CDS archive or an AOT cache shorten the start? | Recommended image: <!--t p5-9 results/recommendation/recommended-->cds<!--/t--> (<!--t p5-9 results/recommendation/why-->both qualify; the savings differ by no more than the noise, and its images are smaller<!--/t-->). |
| [JMH](#jmh-micro-benchmarks-p5-10) | What did removing test instrumentation save? | Less than a microsecond per operation, mostly where threads contend. |

## The tree measured
<!-- class: N -->

All experiments ran on the tree with phase 4 and these phase-5 packages merged: [P5-1](P5-1.md) and [P5-15](P5-15.md)
(measurement tools), [P5-2](P5-2.md) (image variants), [P5-3](P5-3.md) (thread switch), [P5-4](P5-4.md) (JMH module),
[P5-5](P5-5.md) (test instrumentation removed) and [P5-14](P5-14.md) (one shared poller for CloseWatch). P5-14's own
timings describe that fix. They are not phase-5 results.

Each package recorded the code fingerprint before its first counted run. It is the SHA-256 over the sorted paths and
SHA-256 values of all files, without `docs/` and `README.md`. Commits that change only documents keep the fingerprint.

| package | evidence | code fingerprint | commit |
|---|---|---|---|
| P5-6 | [`2026-12-08-phase5-gc`](../../evidence/2026-12-08-phase5-gc/README.md) | <!--t p5-6 prereg/fingerprint-->b94b9e70d37f3a40f515093a7e4895948a48522c6ee6ee384296af2b9b54e6eb<!--/t--> | <!--t p5-6 prereg/git_sha short-->b543959a6337<!--/t--> |
| P5-7 | [`2026-12-08-phase5-threads`](../../evidence/2026-12-08-phase5-threads/README.md) | <!--t p5-7 prereg/fingerprint-->b94b9e70d37f3a40f515093a7e4895948a48522c6ee6ee384296af2b9b54e6eb<!--/t--> | <!--t p5-7 prereg/git_sha short-->d4f883886467<!--/t--> |
| P5-8 | [`2026-12-11-phase5-pinning`](../../evidence/2026-12-11-phase5-pinning/README.md) | <!--t p5-8 prereg/fingerprint-->b94b9e70d37f3a40f515093a7e4895948a48522c6ee6ee384296af2b9b54e6eb<!--/t--> | <!--t p5-8 prereg/git_sha short-->51a4b701c493<!--/t--> |
| P5-9 | [`2026-12-11-phase5-startup`](../../evidence/2026-12-11-phase5-startup/README.md) | <!--t p5-9 prereg/fingerprint-->b94b9e70d37f3a40f515093a7e4895948a48522c6ee6ee384296af2b9b54e6eb<!--/t--> | <!--t p5-9 prereg/git_sha short-->51a4b701c493<!--/t--> |
| P5-10 | [`2026-12-08-phase5-jmh`](../../evidence/2026-12-08-phase5-jmh/README.md) | <!--t p5-10 prereg/fingerprint-->b94b9e70d37f3a40f515093a7e4895948a48522c6ee6ee384296af2b9b54e6eb<!--/t--> | <!--t p5-10 prereg/git_sha short-->d4f883886467<!--/t--> |
| P5-11 | [`2026-12-11-phase5-memory`](../../evidence/2026-12-11-phase5-memory/README.md) | <!--t p5-11 prereg/fingerprint-->b94b9e70d37f3a40f515093a7e4895948a48522c6ee6ee384296af2b9b54e6eb<!--/t--> | <!--t p5-11 prereg/git_sha short-->51a4b701c493<!--/t--> |

## Garbage collector (P5-6)
<!-- class: JO -->

Source: [P5-6](P5-6.md), evidence [`2026-12-08-phase5-gc`](../../evidence/2026-12-08-phase5-gc/README.md).

G1 against generational ZGC on control-api and both gateways, with Serial against G1 as context. Serial is what the
JVM picks at the lab's one CPU. Load: 1,000 open-loop sessions and 50 commands per second, 200 s of steady load after
60 s of warm-up, five AB/BA pairs per cell and an A/A cell of G1. The variants differ only in the collector option.

Memory limits: ZGC was killed with gateways at 256 MiB, and again with every service at 320 MiB. All three collectors
held with gateways and control-api at 384 MiB, so every counted run used that limit. Serial and G1 also held at
phase 4's limits (256 MiB per gateway, 320 MiB for control-api).

Medians over the five pairs. The noise is the largest difference inside an A/A pair. A difference counts only when it
is larger than the noise. Latency is measured from the intended send time to the acknowledgement.

| statistic | service | G1 | ZGC | ZGC − G1 | noise | verdict |
|---|---|---|---|---|---|---|
| ack p99 ms | - | 298.8<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=ack%20p99,service=-]/A raw--> | 295.4<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=ack%20p99,service=-]/B raw--> | -3.328<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=ack%20p99,service=-]/B_minus_A raw--> | 19.2<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=ack%20p99,service=-]/noise raw--> | <!--t p5-6 results/tables/g1-vs-zgc/rows[statistic=ack%20p99,service=-]/verdict-->within noise<!--/t--> |
| ack p99.9 ms | - | 314.4<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=ack%20p99.9,service=-]/A raw--> | 311.8<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=ack%20p99.9,service=-]/B raw--> | -2.56<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=ack%20p99.9,service=-]/B_minus_A raw--> | 26.11<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=ack%20p99.9,service=-]/noise raw--> | <!--t p5-6 results/tables/g1-vs-zgc/rows[statistic=ack%20p99.9,service=-]/verdict-->within noise<!--/t--> |
| pause total ms | gateway-a | 1077.0<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20total%20ms,service=gateway-a]/A raw--> | 2.386<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20total%20ms,service=gateway-a]/B raw--> | -1074.0<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20total%20ms,service=gateway-a]/B_minus_A raw--> | 521.3<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20total%20ms,service=gateway-a]/noise raw--> | <!--t p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20total%20ms,service=gateway-a]/verdict-->difference<!--/t--> |
| pause total ms | gateway-b | 1034.0<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20total%20ms,service=gateway-b]/A raw--> | 2.394<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20total%20ms,service=gateway-b]/B raw--> | -1032.0<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20total%20ms,service=gateway-b]/B_minus_A raw--> | 477.3<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20total%20ms,service=gateway-b]/noise raw--> | <!--t p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20total%20ms,service=gateway-b]/verdict-->difference<!--/t--> |
| pause total ms | control-api | 117.0<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20total%20ms,service=control-api]/A raw--> | 3.238<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20total%20ms,service=control-api]/B raw--> | -113.7<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20total%20ms,service=control-api]/B_minus_A raw--> | 43.97<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20total%20ms,service=control-api]/noise raw--> | <!--t p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20total%20ms,service=control-api]/verdict-->difference<!--/t--> |
| pause p99 ms | gateway-a | 10.99<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20p99%20ms,service=gateway-a]/A raw--> | 0.025<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20p99%20ms,service=gateway-a]/B raw--> | -10.97<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20p99%20ms,service=gateway-a]/B_minus_A raw--> | 3.881<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20p99%20ms,service=gateway-a]/noise raw--> | <!--t p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20p99%20ms,service=gateway-a]/verdict-->difference<!--/t--> |
| pause p99 ms | gateway-b | 10.54<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20p99%20ms,service=gateway-b]/A raw--> | 0.023<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20p99%20ms,service=gateway-b]/B raw--> | -10.51<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20p99%20ms,service=gateway-b]/B_minus_A raw--> | 3.97<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20p99%20ms,service=gateway-b]/noise raw--> | <!--t p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20p99%20ms,service=gateway-b]/verdict-->difference<!--/t--> |
| pause p99 ms | control-api | 10.85<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20p99%20ms,service=control-api]/A raw--> | 0.025<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20p99%20ms,service=control-api]/B raw--> | -10.83<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20p99%20ms,service=control-api]/B_minus_A raw--> | 1.76<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20p99%20ms,service=control-api]/noise raw--> | <!--t p5-6 results/tables/g1-vs-zgc/rows[statistic=pause%20p99%20ms,service=control-api]/verdict-->difference<!--/t--> |
| memory.current mean MiB | gateway-a | 230.6<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=memory.current%20mean%20MiB,service=gateway-a]/A raw--> | 353.9<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=memory.current%20mean%20MiB,service=gateway-a]/B raw--> | 123.2<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=memory.current%20mean%20MiB,service=gateway-a]/B_minus_A raw--> | 7.776<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=memory.current%20mean%20MiB,service=gateway-a]/noise raw--> | <!--t p5-6 results/tables/g1-vs-zgc/rows[statistic=memory.current%20mean%20MiB,service=gateway-a]/verdict-->difference<!--/t--> |
| memory.current mean MiB | gateway-b | 231.1<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=memory.current%20mean%20MiB,service=gateway-b]/A raw--> | 359.8<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=memory.current%20mean%20MiB,service=gateway-b]/B raw--> | 128.7<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=memory.current%20mean%20MiB,service=gateway-b]/B_minus_A raw--> | 8.789<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=memory.current%20mean%20MiB,service=gateway-b]/noise raw--> | <!--t p5-6 results/tables/g1-vs-zgc/rows[statistic=memory.current%20mean%20MiB,service=gateway-b]/verdict-->difference<!--/t--> |
| memory.current mean MiB | control-api | 301.5<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=memory.current%20mean%20MiB,service=control-api]/A raw--> | 352.4<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=memory.current%20mean%20MiB,service=control-api]/B raw--> | 50.92<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=memory.current%20mean%20MiB,service=control-api]/B_minus_A raw--> | 48.09<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=memory.current%20mean%20MiB,service=control-api]/noise raw--> | <!--t p5-6 results/tables/g1-vs-zgc/rows[statistic=memory.current%20mean%20MiB,service=control-api]/verdict-->difference<!--/t--> |
| CPU s per 1000 | gateway-a | 10.84<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=CPU%20s%20per%201000,service=gateway-a]/A raw--> | 11.0<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=CPU%20s%20per%201000,service=gateway-a]/B raw--> | 0.1604<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=CPU%20s%20per%201000,service=gateway-a]/B_minus_A raw--> | 5.997<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=CPU%20s%20per%201000,service=gateway-a]/noise raw--> | <!--t p5-6 results/tables/g1-vs-zgc/rows[statistic=CPU%20s%20per%201000,service=gateway-a]/verdict-->within noise<!--/t--> |
| CPU s per 1000 | gateway-b | 10.74<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=CPU%20s%20per%201000,service=gateway-b]/A raw--> | 10.97<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=CPU%20s%20per%201000,service=gateway-b]/B raw--> | 0.228<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=CPU%20s%20per%201000,service=gateway-b]/B_minus_A raw--> | 5.878<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=CPU%20s%20per%201000,service=gateway-b]/noise raw--> | <!--t p5-6 results/tables/g1-vs-zgc/rows[statistic=CPU%20s%20per%201000,service=gateway-b]/verdict-->within noise<!--/t--> |
| CPU s per 1000 | control-api | 2.742<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=CPU%20s%20per%201000,service=control-api]/A raw--> | 2.867<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=CPU%20s%20per%201000,service=control-api]/B raw--> | 0.1245<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=CPU%20s%20per%201000,service=control-api]/B_minus_A raw--> | 1.355<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=CPU%20s%20per%201000,service=control-api]/noise raw--> | <!--t p5-6 results/tables/g1-vs-zgc/rows[statistic=CPU%20s%20per%201000,service=control-api]/verdict-->within noise<!--/t--> |
| throttled ms | gateway-a | 409.1<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=throttled%20ms,service=gateway-a]/A raw--> | 468.8<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=throttled%20ms,service=gateway-a]/B raw--> | 59.66<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=throttled%20ms,service=gateway-a]/B_minus_A raw--> | 243.4<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=throttled%20ms,service=gateway-a]/noise raw--> | <!--t p5-6 results/tables/g1-vs-zgc/rows[statistic=throttled%20ms,service=gateway-a]/verdict-->within noise<!--/t--> |
| throttled ms | gateway-b | 236.2<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=throttled%20ms,service=gateway-b]/A raw--> | 578.3<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=throttled%20ms,service=gateway-b]/B raw--> | 342.1<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=throttled%20ms,service=gateway-b]/B_minus_A raw--> | 300.5<!--f p5-6 results/tables/g1-vs-zgc/rows[statistic=throttled%20ms,service=gateway-b]/noise raw--> | <!--t p5-6 results/tables/g1-vs-zgc/rows[statistic=throttled%20ms,service=gateway-b]/verdict-->difference<!--/t--> |

| statistic | service | Serial | G1 | G1 − Serial | noise | verdict |
|---|---|---|---|---|---|---|
| ack p99 ms | - | 296.7<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=ack%20p99,service=-]/A raw--> | 283.1<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=ack%20p99,service=-]/B raw--> | -13.57<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=ack%20p99,service=-]/B_minus_A raw--> | 19.2<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=ack%20p99,service=-]/noise raw--> | <!--t p5-6 results/tables/serial-vs-g1/rows[statistic=ack%20p99,service=-]/verdict-->within noise<!--/t--> |
| ack p99.9 ms | - | 315.1<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=ack%20p99.9,service=-]/A raw--> | 293.4<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=ack%20p99.9,service=-]/B raw--> | -21.76<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=ack%20p99.9,service=-]/B_minus_A raw--> | 26.11<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=ack%20p99.9,service=-]/noise raw--> | <!--t p5-6 results/tables/serial-vs-g1/rows[statistic=ack%20p99.9,service=-]/verdict-->within noise<!--/t--> |
| pause max ms | gateway-a | 37.2<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=pause%20max%20ms,service=gateway-a]/A raw--> | 8.447<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=pause%20max%20ms,service=gateway-a]/B raw--> | -28.75<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=pause%20max%20ms,service=gateway-a]/B_minus_A raw--> | 19.1<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=pause%20max%20ms,service=gateway-a]/noise raw--> | <!--t p5-6 results/tables/serial-vs-g1/rows[statistic=pause%20max%20ms,service=gateway-a]/verdict-->difference<!--/t--> |
| pause max ms | gateway-b | 36.53<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=pause%20max%20ms,service=gateway-b]/A raw--> | 10.27<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=pause%20max%20ms,service=gateway-b]/B raw--> | -26.26<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=pause%20max%20ms,service=gateway-b]/B_minus_A raw--> | 5.396<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=pause%20max%20ms,service=gateway-b]/noise raw--> | <!--t p5-6 results/tables/serial-vs-g1/rows[statistic=pause%20max%20ms,service=gateway-b]/verdict-->difference<!--/t--> |
| pause max ms | control-api | 2.206<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=pause%20max%20ms,service=control-api]/A raw--> | 9.362<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=pause%20max%20ms,service=control-api]/B raw--> | 7.156<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=pause%20max%20ms,service=control-api]/B_minus_A raw--> | 1.76<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=pause%20max%20ms,service=control-api]/noise raw--> | <!--t p5-6 results/tables/serial-vs-g1/rows[statistic=pause%20max%20ms,service=control-api]/verdict-->difference<!--/t--> |
| memory.current mean MiB | control-api | 264.4<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=memory.current%20mean%20MiB,service=control-api]/A raw--> | 326.6<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=memory.current%20mean%20MiB,service=control-api]/B raw--> | 62.19<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=memory.current%20mean%20MiB,service=control-api]/B_minus_A raw--> | 48.09<!--f p5-6 results/tables/serial-vs-g1/rows[statistic=memory.current%20mean%20MiB,service=control-api]/noise raw--> | <!--t p5-6 results/tables/serial-vs-g1/rows[statistic=memory.current%20mean%20MiB,service=control-api]/verdict-->difference<!--/t--> |

**Conclusion.** The collector makes no difference to client latency that this test can see. ZGC removes the pauses and
pays with memory. G1 shortens the gateways' longest pauses, but it pauses more often and holds more memory on
control-api. Serial stays the default.

**Limits.** In the Serial cell the two sides ran in different states of the host, so "within noise" for the pause totals
does not prove that there is no difference. The GC log and the flight recording were on in every run.

**Window.** <!--t p5-6 window/segment_count-->1<!--/t--> segment(s) between <!--t p5-6 window/first_start min-->2026-12-08T09:03Z<!--/t--> and <!--t p5-6 window/last_end min-->2026-12-08T12:58Z<!--/t-->. The quiet-window monitor took <!--t p5-6 window/quiet_samples-->2745<!--/t--> samples with <!--t p5-6 window/quiet_hits-->0<!--/t--> hits.

## Thread model (P5-7)
<!-- class: JO -->

Source: [P5-7](P5-7.md), evidence [`2026-12-08-phase5-threads`](../../evidence/2026-12-08-phase5-threads/README.md).

Virtual threads against platform thread pools for gRPC handling, JDBC and HTTP callbacks, on all four Java services.
Two measurements: sessions held in an open loop before the acknowledgement p99 passes 3 s, and gateway memory against
the number of idle sessions (0, 100, 1,000 and 2,500). Five AB/BA pairs each, and an A/A cell of virtual threads for the
sessions. The gateways had a limit of 320 MiB in the first measurement and 512 MiB in the second.

| statistic | virtual | platform | platform − virtual | noise | verdict |
|---|---|---|---|---|---|
| sessions held (median) | 500<!--f p5-7 results/held/A/median raw--> | 500<!--f p5-7 results/held/B/median raw--> | 0<!--f p5-7 results/held/B_minus_A raw--> | 1500<!--f p5-7 results/held/noise raw--> | <!--t p5-7 results/held/verdict-->within noise<!--/t--> |
| gateway memory per session (KiB) | 43.70<!--f p5-7 results/fit/A/slope/median kib_b--> | 177.88<!--f p5-7 results/fit/B/slope/median kib_b--> | 134.18<!--f p5-7 results/fit/slope/B_minus_A kib_b--> | 5.90<!--f p5-7 results/fit/slope/noise kib_b--> | <!--t p5-7 results/fit/slope/verdict-->difference<!--/t--> |
| memory of both gateways without sessions (MiB) | 399.18<!--f p5-7 results/fit/A/intercept/median mib_b--> | 488.40<!--f p5-7 results/fit/B/intercept/median mib_b--> | 89.22<!--f p5-7 results/fit/intercept/B_minus_A mib_b--> | 10.46<!--f p5-7 results/fit/intercept/noise mib_b--> | <!--t p5-7 results/fit/intercept/verdict-->difference<!--/t--> |
| control-api memory per session (KiB) | 16.63<!--f p5-7 results/fit_control_api/A/slope/median kib_b--> | 9.01<!--f p5-7 results/fit_control_api/B/slope/median kib_b--> | -7.63<!--f p5-7 results/fit_control_api/slope/B_minus_A kib_b--> | 7.93<!--f p5-7 results/fit_control_api/slope/noise kib_b--> | <!--t p5-7 results/fit_control_api/slope/verdict-->within noise<!--/t--> |

Threads per service at 250 sessions, the largest level that every sweep held:

| service | virtual | platform |
|---|---|---|
| control-api | 23<!--f p5-7 results/threads/comparison/services/control-api/A raw--> | 55<!--f p5-7 results/threads/comparison/services/control-api/B raw--> |
| dispatcher | 24<!--f p5-7 results/threads/comparison/services/dispatcher/A raw--> | 40<!--f p5-7 results/threads/comparison/services/dispatcher/B raw--> |
| gateway-a | 27<!--f p5-7 results/threads/comparison/services/gateway-a/A raw--> | 506<!--f p5-7 results/threads/comparison/services/gateway-a/B raw--> |
| gateway-b | 27<!--f p5-7 results/threads/comparison/services/gateway-b/A raw--> | 502<!--f p5-7 results/threads/comparison/services/gateway-b/B raw--> |

**Conclusion.** Virtual threads stay the default. The platform mode did not hold more sessions, and it needs more memory
and more threads. At the lab's limit of 128 pids it does not hold 100 sessions.

The two modes stopped for different reasons. In all 5 platform sweeps both gateways were killed at their memory limit at
1,000 sessions. In 11 of the 15 virtual sweeps control-api was killed at its 256 MiB limit, in 6 of them at 500
sessions. No platform sweep had control-api killed. This was seen in the data afterwards and was not a planned
comparison. Its cause was not measured.

**What the platform variant leaves virtual.** `Ctx.call`'s I/O workers, the PostgreSQL driver's connect executor and the
connection pool's maintenance threads stay virtual in both modes. "Platform" means that the threads that make the calls
(gRPC callbacks, session threads, Tomcat request threads, console watcher requests) are platform threads. Only the
platform variant carries the store deadline's interrupt bridge. It ends a platform caller's statement within 10 ms of an
interrupt. A virtual caller's interrupt ends it at once.

**Limits.** The test for held sessions is weak: only a difference above 1,500 sessions would have counted. The virtual
mode's value is mostly control-api's memory limit and not what a gateway can hold. CPU per command is in P5-7.md without
a conclusion, because the values fall into two groups with an unknown cause.

**Window.** <!--t p5-7 window/segment_count-->6<!--/t--> segment(s) between <!--t p5-7 window/first_start min-->2026-12-08T20:45Z<!--/t--> and <!--t p5-7 window/last_end min-->2026-12-10T23:15Z<!--/t-->. The quiet-window monitor took <!--t p5-7 window/quiet_samples-->7837<!--/t--> samples with <!--t p5-7 window/quiet_hits-->0<!--/t--> hits.

## Virtual-thread pinning (P5-8)
<!-- class: JO -->

Source: [P5-8](P5-8.md), evidence [`2026-12-11-phase5-pinning`](../../evidence/2026-12-11-phase5-pinning/README.md).

The same gateway jar on Java 21 and on Java 25. control-api and the dispatcher run on Java 25 in both variants, because
they need `ScopedValue`. JFR records every pinned event of both gateways (threshold 0 ms). Up to four AB/BA pairs per
level and an A/A cell of Java 21. Pinned events are counted per 1,000 acknowledged commands in the steady window.

First level, 1,000 sessions and <!--t p5-8 results/parameters/loads/l1/rate-->50<!--/t--> commands per second:

| statistic | Java 21 | Java 25 | Java 25 − Java 21 | noise | verdict |
|---|---|---|---|---|---|
| pinned events per 1000 | 0<!--f p5-8 results/levels/l1/rows[statistic=pinned%20events%20per%201000]/A raw--> | 0<!--f p5-8 results/levels/l1/rows[statistic=pinned%20events%20per%201000]/B raw--> | 0<!--f p5-8 results/levels/l1/rows[statistic=pinned%20events%20per%201000]/B_minus_A raw--> | 0<!--f p5-8 results/levels/l1/rows[statistic=pinned%20events%20per%201000]/noise raw--> | <!--t p5-8 results/levels/l1/rows[statistic=pinned%20events%20per%201000]/verdict-->within noise<!--/t--> |
| pinned total ms | 0<!--f p5-8 results/levels/l1/rows[statistic=pinned%20total%20ms]/A raw--> | 0<!--f p5-8 results/levels/l1/rows[statistic=pinned%20total%20ms]/B raw--> | 0<!--f p5-8 results/levels/l1/rows[statistic=pinned%20total%20ms]/B_minus_A raw--> | 0<!--f p5-8 results/levels/l1/rows[statistic=pinned%20total%20ms]/noise raw--> | <!--t p5-8 results/levels/l1/rows[statistic=pinned%20total%20ms]/verdict-->within noise<!--/t--> |
| pinned p99 ms | - | - | - | - | no pinned event, so no duration percentile |
| ack p99 ms | 292.6<!--f p5-8 results/levels/l1/rows[statistic=ack%20p99%20ms]/A raw--> | 298.4<!--f p5-8 results/levels/l1/rows[statistic=ack%20p99%20ms]/B raw--> | 5.76<!--f p5-8 results/levels/l1/rows[statistic=ack%20p99%20ms]/B_minus_A raw--> | 3.328<!--f p5-8 results/levels/l1/rows[statistic=ack%20p99%20ms]/noise raw--> | <!--t p5-8 results/levels/l1/rows[statistic=ack%20p99%20ms]/verdict-->difference<!--/t--> |
| ack p99.9 ms | 306.3<!--f p5-8 results/levels/l1/rows[statistic=ack%20p99.9%20ms]/A raw--> | 314.2<!--f p5-8 results/levels/l1/rows[statistic=ack%20p99.9%20ms]/B raw--> | 7.936<!--f p5-8 results/levels/l1/rows[statistic=ack%20p99.9%20ms]/B_minus_A raw--> | 20.99<!--f p5-8 results/levels/l1/rows[statistic=ack%20p99.9%20ms]/noise raw--> | <!--t p5-8 results/levels/l1/rows[statistic=ack%20p99.9%20ms]/verdict-->within noise<!--/t--> |

Contention level, 1,000 sessions and <!--t p5-8 results/parameters/loads/l3/rate-->100<!--/t--> commands per second, the highest rate that both versions held:

| statistic | Java 21 | Java 25 | Java 25 − Java 21 | noise | verdict |
|---|---|---|---|---|---|
| pinned events per 1000 | 0<!--f p5-8 results/levels/l3/rows[statistic=pinned%20events%20per%201000]/A raw--> | 0<!--f p5-8 results/levels/l3/rows[statistic=pinned%20events%20per%201000]/B raw--> | 0<!--f p5-8 results/levels/l3/rows[statistic=pinned%20events%20per%201000]/B_minus_A raw--> | 0<!--f p5-8 results/levels/l3/rows[statistic=pinned%20events%20per%201000]/noise raw--> | <!--t p5-8 results/levels/l3/rows[statistic=pinned%20events%20per%201000]/verdict-->within noise<!--/t--> |
| pinned total ms | 0<!--f p5-8 results/levels/l3/rows[statistic=pinned%20total%20ms]/A raw--> | 0<!--f p5-8 results/levels/l3/rows[statistic=pinned%20total%20ms]/B raw--> | 0<!--f p5-8 results/levels/l3/rows[statistic=pinned%20total%20ms]/B_minus_A raw--> | 0<!--f p5-8 results/levels/l3/rows[statistic=pinned%20total%20ms]/noise raw--> | <!--t p5-8 results/levels/l3/rows[statistic=pinned%20total%20ms]/verdict-->within noise<!--/t--> |
| pinned p99 ms | - | - | - | - | no pinned event, so no duration percentile |
| ack p99 ms | 320.5<!--f p5-8 results/levels/l3/rows[statistic=ack%20p99%20ms]/A raw--> | 316.7<!--f p5-8 results/levels/l3/rows[statistic=ack%20p99%20ms]/B raw--> | -3.84<!--f p5-8 results/levels/l3/rows[statistic=ack%20p99%20ms]/B_minus_A raw--> | 41.22<!--f p5-8 results/levels/l3/rows[statistic=ack%20p99%20ms]/noise raw--> | <!--t p5-8 results/levels/l3/rows[statistic=ack%20p99%20ms]/verdict-->within noise<!--/t--> |
| ack p99.9 ms | 343.6<!--f p5-8 results/levels/l3/rows[statistic=ack%20p99.9%20ms]/A raw--> | 338.4<!--f p5-8 results/levels/l3/rows[statistic=ack%20p99.9%20ms]/B raw--> | -5.12<!--f p5-8 results/levels/l3/rows[statistic=ack%20p99.9%20ms]/B_minus_A raw--> | 52.74<!--f p5-8 results/levels/l3/rows[statistic=ack%20p99.9%20ms]/noise raw--> | <!--t p5-8 results/levels/l3/rows[statistic=ack%20p99.9%20ms]/verdict-->within noise<!--/t--> |

**Conclusion.** Java 25 stays. Two services need it, so no result here could change that.
At the first level the Java version changed the acknowledgement p99 by more than the noise (table).
On Java 25: no pinned event observed at this load and threshold.
The positive control on the same images recorded pinned events with the same settings, so the recorder worked.

**Limits.** Java 21 does not report contention at the entry of a `synchronized` block as a pinned event, so the counts do
not show it. A count of zero holds for this load and this threshold only.

**Window.** <!--t p5-8 window/segment_count-->1<!--/t--> segment(s) between <!--t p5-8 window/first_start min-->2026-12-11T08:42Z<!--/t--> and <!--t p5-8 window/last_end min-->2026-12-11T12:18Z<!--/t-->. The quiet-window monitor took <!--t p5-8 window/quiet_samples-->2525<!--/t--> samples with <!--t p5-8 window/quiet_hits-->10<!--/t--> hits.

## Container memory (P5-11)
<!-- class: JO -->

Source: [P5-11](P5-11.md), evidence [`2026-12-11-phase5-memory`](../../evidence/2026-12-11-phase5-memory/README.md).

Which heap and which limits let the Java services hold 1,000 open-loop sessions? A step of a ladder is accepted only when
every attempt holds: eight attempts for control-api's limit, three for a heap size and for a gateway limit, and seven
longer ones for the chosen heap. One killed attempt rejects the step.

| ladder | accepted |
|---|---|
| smallest control-api limit with today's heap setting (MiB) | <!--t p5-11 results/recommendation/control_api_smallest_limit_mib-->304<!--/t--> |
| smallest gateway limit with today's heap setting (MiB) | <!--t p5-11 results/recommendation/gateway_smallest_limit_mib-->-<!--/t--> |
| fixed heaps with every service at 256 MiB (x80 means `-Xmx80m`) | <!--t p5-11 results/ladders/heap/result-->x96, x80, x64<!--/t--> |
| the chosen heap, longer attempts | <!--t p5-11 results/ladders/confirm/result-->x80<!--/t--> |

Memory under load at 1,000 sessions with today's heap setting, in MiB. The limits in these runs were <!--t p5-11 results/budget/open-1000/limits_mib/control-api-->320<!--/t--> MiB for control-api and
<!--t p5-11 results/budget/open-1000/limits_mib/gateway-a-->256<!--/t--> MiB per gateway. Native memory tracking and a flight recording were on and use some memory themselves.

| part | control-api | gateway-a | dispatcher |
|---|---|---|---|
| <!--t p5-11 results/budget/open-1000/services/control-api[0]/[0]-->heap<!--/t--> | <!--t p5-11 results/budget/open-1000/services/control-api[0]/[1]-->126.4<!--/t--> | <!--t p5-11 results/budget/open-1000/services/gateway-a[0]/[1]-->79.4<!--/t--> | <!--t p5-11 results/budget/open-1000/services/dispatcher[0]/[1]-->64.1<!--/t--> |
| <!--t p5-11 results/budget/open-1000/services/control-api[1]/[0]-->class/metaspace<!--/t--> | <!--t p5-11 results/budget/open-1000/services/control-api[1]/[1]-->54.7<!--/t--> | <!--t p5-11 results/budget/open-1000/services/gateway-a[1]/[1]-->59.0<!--/t--> | <!--t p5-11 results/budget/open-1000/services/dispatcher[1]/[1]-->40.6<!--/t--> |
| <!--t p5-11 results/budget/open-1000/services/control-api[2]/[0]-->thread stacks<!--/t--> | <!--t p5-11 results/budget/open-1000/services/control-api[2]/[1]-->0.5<!--/t--> | <!--t p5-11 results/budget/open-1000/services/gateway-a[2]/[1]-->0.6<!--/t--> | <!--t p5-11 results/budget/open-1000/services/dispatcher[2]/[1]-->0.5<!--/t--> |
| <!--t p5-11 results/budget/open-1000/services/control-api[3]/[0]-->code cache<!--/t--> | <!--t p5-11 results/budget/open-1000/services/control-api[3]/[1]-->29.3<!--/t--> | <!--t p5-11 results/budget/open-1000/services/gateway-a[3]/[1]-->30.1<!--/t--> | <!--t p5-11 results/budget/open-1000/services/dispatcher[3]/[1]-->22.0<!--/t--> |
| <!--t p5-11 results/budget/open-1000/services/control-api[4]/[0]-->GC structures<!--/t--> | <!--t p5-11 results/budget/open-1000/services/control-api[4]/[1]-->0.4<!--/t--> | <!--t p5-11 results/budget/open-1000/services/gateway-a[4]/[1]-->0.3<!--/t--> | <!--t p5-11 results/budget/open-1000/services/dispatcher[4]/[1]-->0.2<!--/t--> |
| <!--t p5-11 results/budget/open-1000/services/control-api[7]/[0]-->other NMT categories<!--/t--> | <!--t p5-11 results/budget/open-1000/services/control-api[7]/[1]-->46.0<!--/t--> | <!--t p5-11 results/budget/open-1000/services/gateway-a[7]/[1]-->48.3<!--/t--> | <!--t p5-11 results/budget/open-1000/services/dispatcher[7]/[1]-->42.5<!--/t--> |
| <!--t p5-11 results/budget/open-1000/services/control-api[8]/[0]-->NMT committed total<!--/t--> | <!--t p5-11 results/budget/open-1000/services/control-api[8]/[1]-->257.3<!--/t--> | <!--t p5-11 results/budget/open-1000/services/gateway-a[8]/[1]-->218.1<!--/t--> | <!--t p5-11 results/budget/open-1000/services/dispatcher[8]/[1]-->170.3<!--/t--> |
| <!--t p5-11 results/budget/open-1000/services/control-api[10]/[0]-->memory_current (sampled)<!--/t--> | <!--t p5-11 results/budget/open-1000/services/control-api[10]/[1]-->251.8<!--/t--> | <!--t p5-11 results/budget/open-1000/services/gateway-a[10]/[1]-->236.6<!--/t--> | <!--t p5-11 results/budget/open-1000/services/dispatcher[10]/[1]-->172.3<!--/t--> |

**Conclusion.**
<!--t p5-11 results/recommendation/option-->-Xmx80m<!--/t--> on every Java service held <!--t p5-11 results/recommendation/held_attempts-->10<!--/t--> of <!--t p5-11 results/recommendation/held_attempts-->10<!--/t--> attempts with every Java service at 256 MiB. It becomes the default.

**Limits.** The attempts cannot rule out a rare kill. One heap size covers all services, because they share one
Dockerfile. Kernel memory is not measured on its own. Other session counts need their own check.

**Window.** <!--t p5-11 window/segment_count-->1<!--/t--> segment(s) between <!--t p5-11 window/first_start min-->2026-12-11T14:23Z<!--/t--> and <!--t p5-11 window/last_end min-->2026-12-11T16:47Z<!--/t-->. The quiet-window monitor took <!--t p5-11 window/quiet_samples-->1688<!--/t--> samples with <!--t p5-11 window/quiet_hits-->0<!--/t--> hits.

## Startup (P5-9)
<!-- class: JO -->

Source: [P5-9](P5-9.md), evidence [`2026-12-11-phase5-startup`](../../evidence/2026-12-11-phase5-startup/README.md).

A plain JVM against a CDS archive and against an AOT cache. Each archive comes from a training start during the image
build. Five attempts per cell with four fresh starts per side, and an A/A cell of the plain image. Times in ms.

| measurement | archive | plain | with archive | difference | noise | verdict |
|---|---|---|---|---|---|---|
| control-api: start to /readyz | cds | 4056.2<!--f p5-9 results/compared[measurement=readyz,service=control-api,statistic=started_at_to_ready_ms,comparison=plain-vs-cds]/plain raw--> | 2959.3<!--f p5-9 results/compared[measurement=readyz,service=control-api,statistic=started_at_to_ready_ms,comparison=plain-vs-cds]/variant raw--> | -1097<!--f p5-9 results/compared[measurement=readyz,service=control-api,statistic=started_at_to_ready_ms,comparison=plain-vs-cds]/diff raw--> | 188.8<!--f p5-9 results/compared[measurement=readyz,service=control-api,statistic=started_at_to_ready_ms,comparison=plain-vs-cds]/noise raw--> | <!--t p5-9 results/compared[measurement=readyz,service=control-api,statistic=started_at_to_ready_ms,comparison=plain-vs-cds]/verdict-->beyond<!--/t--> |
| control-api: start to /readyz | aot | 3971.6<!--f p5-9 results/compared[measurement=readyz,service=control-api,statistic=started_at_to_ready_ms,comparison=plain-vs-aot]/plain raw--> | 2875.5<!--f p5-9 results/compared[measurement=readyz,service=control-api,statistic=started_at_to_ready_ms,comparison=plain-vs-aot]/variant raw--> | -1096.2<!--f p5-9 results/compared[measurement=readyz,service=control-api,statistic=started_at_to_ready_ms,comparison=plain-vs-aot]/diff raw--> | 188.8<!--f p5-9 results/compared[measurement=readyz,service=control-api,statistic=started_at_to_ready_ms,comparison=plain-vs-aot]/noise raw--> | <!--t p5-9 results/compared[measurement=readyz,service=control-api,statistic=started_at_to_ready_ms,comparison=plain-vs-aot]/verdict-->beyond<!--/t--> |
| dispatcher: start to /readyz | cds | 3036.4<!--f p5-9 results/compared[measurement=readyz,service=dispatcher,statistic=started_at_to_ready_ms,comparison=plain-vs-cds]/plain raw--> | 2840.1<!--f p5-9 results/compared[measurement=readyz,service=dispatcher,statistic=started_at_to_ready_ms,comparison=plain-vs-cds]/variant raw--> | -196.3<!--f p5-9 results/compared[measurement=readyz,service=dispatcher,statistic=started_at_to_ready_ms,comparison=plain-vs-cds]/diff raw--> | 184.3<!--f p5-9 results/compared[measurement=readyz,service=dispatcher,statistic=started_at_to_ready_ms,comparison=plain-vs-cds]/noise raw--> | <!--t p5-9 results/compared[measurement=readyz,service=dispatcher,statistic=started_at_to_ready_ms,comparison=plain-vs-cds]/verdict-->beyond<!--/t--> |
| dispatcher: start to /readyz | aot | 3043<!--f p5-9 results/compared[measurement=readyz,service=dispatcher,statistic=started_at_to_ready_ms,comparison=plain-vs-aot]/plain raw--> | 2892.2<!--f p5-9 results/compared[measurement=readyz,service=dispatcher,statistic=started_at_to_ready_ms,comparison=plain-vs-aot]/variant raw--> | -150.9<!--f p5-9 results/compared[measurement=readyz,service=dispatcher,statistic=started_at_to_ready_ms,comparison=plain-vs-aot]/diff raw--> | 184.3<!--f p5-9 results/compared[measurement=readyz,service=dispatcher,statistic=started_at_to_ready_ms,comparison=plain-vs-aot]/noise raw--> | <!--t p5-9 results/compared[measurement=readyz,service=dispatcher,statistic=started_at_to_ready_ms,comparison=plain-vs-aot]/verdict-->within<!--/t--> |
| gateway-a: start to /readyz | cds | 4103.9<!--f p5-9 results/compared[measurement=readyz,service=gateway-a,statistic=started_at_to_ready_ms,comparison=plain-vs-cds]/plain raw--> | 2963.9<!--f p5-9 results/compared[measurement=readyz,service=gateway-a,statistic=started_at_to_ready_ms,comparison=plain-vs-cds]/variant raw--> | -1140<!--f p5-9 results/compared[measurement=readyz,service=gateway-a,statistic=started_at_to_ready_ms,comparison=plain-vs-cds]/diff raw--> | 88.7<!--f p5-9 results/compared[measurement=readyz,service=gateway-a,statistic=started_at_to_ready_ms,comparison=plain-vs-cds]/noise raw--> | <!--t p5-9 results/compared[measurement=readyz,service=gateway-a,statistic=started_at_to_ready_ms,comparison=plain-vs-cds]/verdict-->beyond<!--/t--> |
| gateway-a: start to /readyz | aot | 3996.4<!--f p5-9 results/compared[measurement=readyz,service=gateway-a,statistic=started_at_to_ready_ms,comparison=plain-vs-aot]/plain raw--> | 2925.6<!--f p5-9 results/compared[measurement=readyz,service=gateway-a,statistic=started_at_to_ready_ms,comparison=plain-vs-aot]/variant raw--> | -1070.8<!--f p5-9 results/compared[measurement=readyz,service=gateway-a,statistic=started_at_to_ready_ms,comparison=plain-vs-aot]/diff raw--> | 88.7<!--f p5-9 results/compared[measurement=readyz,service=gateway-a,statistic=started_at_to_ready_ms,comparison=plain-vs-aot]/noise raw--> | <!--t p5-9 results/compared[measurement=readyz,service=gateway-a,statistic=started_at_to_ready_ms,comparison=plain-vs-aot]/verdict-->beyond<!--/t--> |
| whole stack: first command | cds | 639.9<!--f p5-9 results/compared[measurement=first-command,service=stack,statistic=submit_to_succeeded_ms,comparison=plain-vs-cds]/plain raw--> | 585.6<!--f p5-9 results/compared[measurement=first-command,service=stack,statistic=submit_to_succeeded_ms,comparison=plain-vs-cds]/variant raw--> | -54.2<!--f p5-9 results/compared[measurement=first-command,service=stack,statistic=submit_to_succeeded_ms,comparison=plain-vs-cds]/diff raw--> | 53.5<!--f p5-9 results/compared[measurement=first-command,service=stack,statistic=submit_to_succeeded_ms,comparison=plain-vs-cds]/noise raw--> | <!--t p5-9 results/compared[measurement=first-command,service=stack,statistic=submit_to_succeeded_ms,comparison=plain-vs-cds]/verdict-->beyond<!--/t--> |
| whole stack: first command | aot | 632.8<!--f p5-9 results/compared[measurement=first-command,service=stack,statistic=submit_to_succeeded_ms,comparison=plain-vs-aot]/plain raw--> | 551.2<!--f p5-9 results/compared[measurement=first-command,service=stack,statistic=submit_to_succeeded_ms,comparison=plain-vs-aot]/variant raw--> | -81.6<!--f p5-9 results/compared[measurement=first-command,service=stack,statistic=submit_to_succeeded_ms,comparison=plain-vs-aot]/diff raw--> | 53.5<!--f p5-9 results/compared[measurement=first-command,service=stack,statistic=submit_to_succeeded_ms,comparison=plain-vs-aot]/noise raw--> | <!--t p5-9 results/compared[measurement=first-command,service=stack,statistic=submit_to_succeeded_ms,comparison=plain-vs-aot]/verdict-->beyond<!--/t--> |

| image size (MiB) | plain | cds | aot |
|---|---|---|---|
| control-api | 554.5<!--f p5-9 results/sizes[service=control-api,variant=plain]/image_bytes mib_b--> | 609.1<!--f p5-9 results/sizes[service=control-api,variant=cds]/image_bytes mib_b--> | 632.1<!--f p5-9 results/sizes[service=control-api,variant=aot]/image_bytes mib_b--> |
| dispatcher | 554.7<!--f p5-9 results/sizes[service=dispatcher,variant=plain]/image_bytes mib_b--> | 567.8<!--f p5-9 results/sizes[service=dispatcher,variant=cds]/image_bytes mib_b--> | 585.6<!--f p5-9 results/sizes[service=dispatcher,variant=aot]/image_bytes mib_b--> |
| gateway-a | 560.1<!--f p5-9 results/sizes[service=gateway-a,variant=plain]/image_bytes mib_b--> | 611.2<!--f p5-9 results/sizes[service=gateway-a,variant=cds]/image_bytes mib_b--> | 634.2<!--f p5-9 results/sizes[service=gateway-a,variant=aot]/image_bytes mib_b--> |

| memory without load (MiB) | archive | plain | with archive | noise | verdict |
|---|---|---|---|---|---|
| control-api | cds | 171.1<!--f p5-9 results/memory[comparison=plain-vs-cds,service=control-api,side=A]/median raw--> | 167.6<!--f p5-9 results/memory[comparison=plain-vs-cds,service=control-api,side=B]/median raw--> | 11.5<!--f p5-9 results/memory[comparison=plain-vs-cds,service=control-api,side=B]/noise raw--> | <!--t p5-9 results/memory[comparison=plain-vs-cds,service=control-api,side=B]/verdict-->within<!--/t--> |
| control-api | aot | 170.8<!--f p5-9 results/memory[comparison=plain-vs-aot,service=control-api,side=A]/median raw--> | 172.5<!--f p5-9 results/memory[comparison=plain-vs-aot,service=control-api,side=B]/median raw--> | 11.5<!--f p5-9 results/memory[comparison=plain-vs-aot,service=control-api,side=B]/noise raw--> | <!--t p5-9 results/memory[comparison=plain-vs-aot,service=control-api,side=B]/verdict-->within<!--/t--> |
| gateway-a | cds | 173<!--f p5-9 results/memory[comparison=plain-vs-cds,service=gateway-a,side=A]/median raw--> | 157.4<!--f p5-9 results/memory[comparison=plain-vs-cds,service=gateway-a,side=B]/median raw--> | 11.3<!--f p5-9 results/memory[comparison=plain-vs-cds,service=gateway-a,side=B]/noise raw--> | <!--t p5-9 results/memory[comparison=plain-vs-cds,service=gateway-a,side=B]/verdict-->beyond<!--/t--> |
| gateway-a | aot | 176.2<!--f p5-9 results/memory[comparison=plain-vs-aot,service=gateway-a,side=A]/median raw--> | 175.5<!--f p5-9 results/memory[comparison=plain-vs-aot,service=gateway-a,side=B]/median raw--> | 11.3<!--f p5-9 results/memory[comparison=plain-vs-aot,service=gateway-a,side=B]/noise raw--> | <!--t p5-9 results/memory[comparison=plain-vs-aot,service=gateway-a,side=B]/verdict-->within<!--/t--> |

**Conclusion.** P5-9's rule recommends <!--t p5-9 results/recommendation/recommended-->cds<!--/t-->: <!--t p5-9 results/recommendation/why-->both qualify; the savings differ by no more than the noise, and its images are smaller<!--/t-->. The rule asks for a shorter start to /readyz on at least
two of the three services and for no slower row.

**Limits.** The two archives are each compared with plain, not with each other. Four starts per side make the noise wider
than ten would, so a small gain can hide in it. An archive holds only the classes that the training start loaded.

**Window.** <!--t p5-9 window/segment_count-->1<!--/t--> segment(s) between <!--t p5-9 window/first_start min-->2026-12-11T18:04Z<!--/t--> and <!--t p5-9 window/last_end min-->2026-12-11T21:19Z<!--/t-->. The quiet-window monitor took <!--t p5-9 window/quiet_samples-->2288<!--/t--> samples with <!--t p5-9 window/quiet_hits-->0<!--/t--> hits.

## JMH micro-benchmarks (P5-10)
<!-- class: JO -->

Source: [P5-10](P5-10.md), evidence [`2026-12-08-phase5-jmh`](../../evidence/2026-12-08-phase5-jmh/README.md).

JMH runs of the gateway's Struct conversions, the command fingerprint, the Outbound queue under contention and
GoMuxFilter. The table compares the code before P5-5 (A) and after it (B). P5-5 removed test instrumentation from
Outbound and GoMuxFilter. A difference counts only when it is larger than JMH's error and larger than the A/A range of
the same row. Both sets of benchmarks were still unstable at the last calibration step. The last column marks the rows
whose spread was too wide there.

The 9<!--f p5-10 results/before_after{verdict=beyond}#len raw--> rows that count, of 22<!--f p5-10 results/before_after#len raw-->. Times in ns per operation:

| benchmark | params | A (before) | B (after) | B − A % | A/A range | verdict | unstable |
|---|---|---|---|---|---|---|---|
| OutboundBench.reliable_p1 | `regime=full,work=2000` | 1484.0<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p1,params=regime%3Dfull%2Cwork%3D2000]/A raw--> | 1402.0<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p1,params=regime%3Dfull%2Cwork%3D2000]/B raw--> | -5.49<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p1,params=regime%3Dfull%2Cwork%3D2000]/diff_pct raw--> | 40.85<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p1,params=regime%3Dfull%2Cwork%3D2000]/aa_range raw--> | <!--t p5-10 results/before_after[benchmark=OutboundBench.reliable_p1,params=regime%3Dfull%2Cwork%3D2000]/verdict-->beyond<!--/t--> | <!--t p5-10 results/before_after[benchmark=OutboundBench.reliable_p1,params=regime%3Dfull%2Cwork%3D2000]/calibration_unstable-->no<!--/t--> |
| OutboundBench.reliable_p2 | `regime=full,work=2000` | 1357.0<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p2,params=regime%3Dfull%2Cwork%3D2000]/A raw--> | 1160.0<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p2,params=regime%3Dfull%2Cwork%3D2000]/B raw--> | -14.5<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p2,params=regime%3Dfull%2Cwork%3D2000]/diff_pct raw--> | 56.79<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p2,params=regime%3Dfull%2Cwork%3D2000]/aa_range raw--> | <!--t p5-10 results/before_after[benchmark=OutboundBench.reliable_p2,params=regime%3Dfull%2Cwork%3D2000]/verdict-->beyond<!--/t--> | <!--t p5-10 results/before_after[benchmark=OutboundBench.reliable_p2,params=regime%3Dfull%2Cwork%3D2000]/calibration_unstable-->yes<!--/t--> |
| OutboundBench.reliable_p4 | `regime=full,work=2000` | 1346.0<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p4,params=regime%3Dfull%2Cwork%3D2000]/A raw--> | 904.6<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p4,params=regime%3Dfull%2Cwork%3D2000]/B raw--> | -32.8<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p4,params=regime%3Dfull%2Cwork%3D2000]/diff_pct raw--> | 131.2<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p4,params=regime%3Dfull%2Cwork%3D2000]/aa_range raw--> | <!--t p5-10 results/before_after[benchmark=OutboundBench.reliable_p4,params=regime%3Dfull%2Cwork%3D2000]/verdict-->beyond<!--/t--> | <!--t p5-10 results/before_after[benchmark=OutboundBench.reliable_p4,params=regime%3Dfull%2Cwork%3D2000]/calibration_unstable-->yes<!--/t--> |
| OutboundBench.reliable_p8 | `regime=full,work=2000` | 1724.0<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p8,params=regime%3Dfull%2Cwork%3D2000]/A raw--> | 915.1<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p8,params=regime%3Dfull%2Cwork%3D2000]/B raw--> | -46.9<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p8,params=regime%3Dfull%2Cwork%3D2000]/diff_pct raw--> | 297.5<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p8,params=regime%3Dfull%2Cwork%3D2000]/aa_range raw--> | <!--t p5-10 results/before_after[benchmark=OutboundBench.reliable_p8,params=regime%3Dfull%2Cwork%3D2000]/verdict-->beyond<!--/t--> | <!--t p5-10 results/before_after[benchmark=OutboundBench.reliable_p8,params=regime%3Dfull%2Cwork%3D2000]/calibration_unstable-->yes<!--/t--> |
| OutboundBench.reliable_p4 | `regime=empty,work=2000` | 8175.0<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p4,params=regime%3Dempty%2Cwork%3D2000]/A raw--> | 7903.0<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p4,params=regime%3Dempty%2Cwork%3D2000]/B raw--> | -3.34<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p4,params=regime%3Dempty%2Cwork%3D2000]/diff_pct raw--> | 242.3<!--f p5-10 results/before_after[benchmark=OutboundBench.reliable_p4,params=regime%3Dempty%2Cwork%3D2000]/aa_range raw--> | <!--t p5-10 results/before_after[benchmark=OutboundBench.reliable_p4,params=regime%3Dempty%2Cwork%3D2000]/verdict-->beyond<!--/t--> | <!--t p5-10 results/before_after[benchmark=OutboundBench.reliable_p4,params=regime%3Dempty%2Cwork%3D2000]/calibration_unstable-->no<!--/t--> |
| GoMuxFilterBench.filterShared4 | `request=match` | 475.6<!--f p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dmatch]/A raw--> | 354.2<!--f p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dmatch]/B raw--> | -25.5<!--f p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dmatch]/diff_pct raw--> | 78.4<!--f p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dmatch]/aa_range raw--> | <!--t p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dmatch]/verdict-->beyond<!--/t--> | <!--t p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dmatch]/calibration_unstable-->yes<!--/t--> |
| GoMuxFilterBench.filterShared4 | `request=miss` | 495.7<!--f p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dmiss]/A raw--> | 386.2<!--f p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dmiss]/B raw--> | -22.1<!--f p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dmiss]/diff_pct raw--> | 85.04<!--f p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dmiss]/aa_range raw--> | <!--t p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dmiss]/verdict-->beyond<!--/t--> | <!--t p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dmiss]/calibration_unstable-->yes<!--/t--> |
| GoMuxFilterBench.filterShared4 | `request=query` | 487.8<!--f p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dquery]/A raw--> | 357.8<!--f p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dquery]/B raw--> | -26.6<!--f p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dquery]/diff_pct raw--> | 47.05<!--f p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dquery]/aa_range raw--> | <!--t p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dquery]/verdict-->beyond<!--/t--> | <!--t p5-10 results/before_after[benchmark=GoMuxFilterBench.filterShared4,params=request%3Dquery]/calibration_unstable-->yes<!--/t--> |
| GoMuxFilterBench.filter | `request=query` | 206.1<!--f p5-10 results/before_after[benchmark=GoMuxFilterBench.filter,params=request%3Dquery]/A raw--> | 190.5<!--f p5-10 results/before_after[benchmark=GoMuxFilterBench.filter,params=request%3Dquery]/B raw--> | -7.56<!--f p5-10 results/before_after[benchmark=GoMuxFilterBench.filter,params=request%3Dquery]/diff_pct raw--> | 5.497<!--f p5-10 results/before_after[benchmark=GoMuxFilterBench.filter,params=request%3Dquery]/aa_range raw--> | <!--t p5-10 results/before_after[benchmark=GoMuxFilterBench.filter,params=request%3Dquery]/verdict-->beyond<!--/t--> | <!--t p5-10 results/before_after[benchmark=GoMuxFilterBench.filter,params=request%3Dquery]/calibration_unstable-->yes<!--/t--> |

Other rows, median of one jar: JSON to Struct for the typical payload 1.285<!--f p5-10 results/single[benchmark=StructBench.jsonToStruct,mode=avgt,params=shape%3Dtypical]/median raw--> µs and for a 64 KiB payload 283.2<!--f p5-10 results/single[benchmark=StructBench.jsonToStruct,mode=avgt,params=shape%3D64k]/median raw--> µs. Struct to text for the typical payload 2.693<!--f p5-10 results/single[benchmark=StructBench.structToText,mode=avgt,params=shape%3Dtypical]/median raw--> µs. The command fingerprint 5359<!--f p5-10 results/single[benchmark=DigestBench.fingerprint,mode=avgt,params=shape%3Dtypical]/median raw--> ns (unstable, so an order of magnitude only).

**Conclusion.** Without the instrumentation the Outbound queue and GoMuxFilter are faster where threads contend, by less
than a microsecond per operation. Without contention the cost does not show, apart from two rows: the near-empty queue
with four producers, and GoMuxFilter on one thread for a request with a query. At the level of a service this changes no
figure.

**Limits.** The benchmarks run on several performance cores without a container limit. A service with one CPU does not see
this contention in the same form. No correction for the number of rows was made.

**Window.** <!--t p5-10 window/segment_count-->5<!--/t--> segment(s) between <!--t p5-10 window/first_start min-->2026-12-08T13:14Z<!--/t--> and <!--t p5-10 window/last_end min-->2026-12-10T13:24Z<!--/t-->. The quiet-window monitor took <!--t p5-10 window/quiet_samples-->21400<!--/t--> samples with <!--t p5-10 window/quiet_hits-->0<!--/t--> hits.

## Defaults chosen
<!-- class: N -->

[P5-12](P5-12.md) turns these results into the defaults of the Java images, and
[ADR-022](../../adr/022-java-jvm-defaults.md) records them. Evidence: [`2026-12-11-phase5-defaults`](../../evidence/2026-12-11-phase5-defaults/README.md).

| default | value | rests on |
|---|---|---|
| collector | no option, the JVM picks Serial at one CPU | [P5-6](#garbage-collector-p5-6) |
| threads | virtual | [P5-7](#thread-model-p5-7) |
| Java | 25 | [P5-8](#virtual-thread-pinning-p5-8) |
| `JVM_CACHE` | <!--t p5-12 results/jvm_cache/chosen-->cds<!--/t--> | [P5-9](#startup-p5-9) |
| heap | <!--t p5-12 results/heap/option-->-Xmx80m<!--/t--> | [P5-11](#container-memory-p5-11) |

The lab's eight scenarios, the Go and Java cross matrix and the four mixed-gateway failovers passed with these defaults.

## Limits
<!-- class: N -->

All experiments ran on one host that is shared with another project. A monitor watched every window for load from outside. Every service had one CPU.

### What was not measured, and why

| package | not measured | why |
|---|---|---|
| P5-6 | collectors with more than one CPU per service | ZGC's gateways were hardly throttled at one CPU, so the calibration asked for no run with two |
| P5-7 | control-api under load above 256 MiB; control-api with platform threads and gateways with virtual threads | not part of the plan, seen only in the results |
| P5-7 | thread counts of levels without a complete recording | a killed service leaves no complete recording; the runs were not repeated |
| P5-8 | 5,000 sessions | same total rate as the first level, so less contention per session |
| P5-8 | the cost of the recording with a verdict | one pair per side only, figures without a verdict |
| P5-8 | control-api and the dispatcher on Java 21 | they do not run on it |
| P5-9 | gateway failover with an archive | the failover timer does not restart the killed gateway, so an archive cannot act |
| P5-9 | SIGTERM to exit, start against a paused PostgreSQL | an archive acts at start only; the second part had no decision rule |
| P5-10 | the closed loop and whole services | JMH measures single operations |
| P5-11 | a lab run per configuration | P5-12 runs the lab on the chosen defaults |
| P5-11 | 100 and 5,000 sessions, cost of large request headers, cost of the recording, limit of the dispatcher | the choice of heap and limit does not need them; no published run killed the dispatcher at 256 MiB |

### Attempts

Every attempt of the six packages, by kind and status as the package names it. `attempts.csv` in
[`2026-12-12-phase5-report`](../../evidence/2026-12-12-phase5-report/attempts.csv) lists each label with its status and cause. Void attempts were repeated
or had no result to lose; P5-7's 80 void attempts were refused at setup before any service started.

<!-- attempts:begin -->
| package | kind | status | attempts |
|---|---|---|---|
| P5-6 | calibration | held | 10 |
| P5-6 | calibration | memory | 2 |
| P5-6 | counted | valid | 30 |
| P5-6 | all | | 42 |
| P5-7 | calibration-c100 | held | 7 |
| P5-7 | calibration-c100 | memory | 1 |
| P5-7 | calibration-csw | after-break | 1 |
| P5-7 | calibration-csw | held | 23 |
| P5-7 | calibration-csw | jvm-records | 1 |
| P5-7 | calibration-csw | thread-model | 9 |
| P5-7 | calibration-fit | held | 7 |
| P5-7 | calibration-fit | memory | 4 |
| P5-7 | calibration-p128 | held | 1 |
| P5-7 | calibration-p128 | pids | 1 |
| P5-7 | counted | after-break | 7 |
| P5-7 | counted | failed | 20 |
| P5-7 | counted | valid | 106 |
| P5-7 | void-am5 | void | 80 |
| P5-7 | all | | 268 |
| P5-8 | calibration | failed | 2 |
| P5-8 | calibration | valid | 8 |
| P5-8 | counted | valid | 36 |
| P5-8 | positive-control | valid | 4 |
| P5-8 | all | | 50 |
| P5-9 | cal-r17 | valid | 4 |
| P5-9 | classload | valid | 3 |
| P5-9 | counted | valid | 75 |
| P5-9 | superseded | superseded | 16 |
| P5-9 | all | | 98 |
| P5-10 | calibration | unstable | 8 |
| P5-10 | counted | valid | 13 |
| P5-10 | all | | 21 |
| P5-11 | budget-idle | held | 3 |
| P5-11 | budget-open | held | 3 |
| P5-11 | ca-limit | held | 16 |
| P5-11 | ca-limit | killed | 3 |
| P5-11 | confirm | held | 7 |
| P5-11 | gw-limit | held | 1 |
| P5-11 | gw-limit | killed | 1 |
| P5-11 | heap | held | 10 |
| P5-11 | heap | killed | 2 |
| P5-11 | all | | 46 |
<!-- attempts:end -->

## Context: phase 4
<!-- class: CTX -->

The [phase-4 report](../phase4/report.md) compares the Go services with the Java port. Phase 5 does not repeat that
comparison. Related parts of phase 4:

- The closed-loop results, as a scale for the savings per operation that P5-10 found: the
  [phase-4 report](../phase4/report.md#closed-loop-go-against-java).
- The memory limits of the open-loop runs, where the calibrations of P5-6 and P5-11 start: the
  [phase-4 open-loop evidence](../../evidence/2026-12-06-phase4-open-loop/).
- The cost of CloseWatch, measured before the shared poller of P5-14: the [phase-4 report](../phase4/report.md).
