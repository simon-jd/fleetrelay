# Phase 5: JVM experiments

Phase 5 compares variants of the Java services with each other. It holds no Go number. The [report](report.md) puts the
six experiments side by side. The chosen defaults are in [ADR-022](../../adr/022-java-jvm-defaults.md).

- [report.md](report.md): one section per experiment, the defaults, what was not measured, and the number of attempts.
- [P5-13](P5-13.md): how the report was made, and the notes for phase 6.

## Measurements

| package | experiment | evidence |
|---|---|---|
| [P5-6](P5-6.md) | collector: G1 against generational ZGC, with Serial as context | [`2026-12-08-phase5-gc`](../../evidence/2026-12-08-phase5-gc/README.md) |
| [P5-7](P5-7.md) | threads: virtual threads against platform thread pools | [`2026-12-08-phase5-threads`](../../evidence/2026-12-08-phase5-threads/README.md) |
| [P5-8](P5-8.md) | pinning: the same gateway jar on Java 21 and Java 25 | [`2026-12-11-phase5-pinning`](../../evidence/2026-12-11-phase5-pinning/README.md) |
| [P5-9](P5-9.md) | startup: plain JVM, CDS archive, AOT cache | [`2026-12-11-phase5-startup`](../../evidence/2026-12-11-phase5-startup/README.md) |
| [P5-10](P5-10.md) | JMH benchmarks, with Outbound and GoMuxFilter before and after P5-5 | [`2026-12-08-phase5-jmh`](../../evidence/2026-12-08-phase5-jmh/README.md) |
| [P5-11](P5-11.md) | container memory: heap sizes and memory limits for 1,000 sessions | [`2026-12-11-phase5-memory`](../../evidence/2026-12-11-phase5-memory/README.md) |

## Tools, code and defaults

| package | what | evidence |
|---|---|---|
| [P5-1](P5-1.md) | measurement tools, first part | [`2026-12-07-phase5-instruments`](../../evidence/2026-12-07-phase5-instruments/) |
| [P5-2](P5-2.md) | image variants | [`2026-12-08-phase5-image-variants`](../../evidence/2026-12-08-phase5-image-variants/) |
| [P5-3](P5-3.md) | the switch between virtual and platform threads | - |
| [P5-4](P5-4.md) | the JMH module | [`2026-12-07-phase5-jmh-instrument`](../../evidence/2026-12-07-phase5-jmh-instrument/) |
| [P5-5](P5-5.md) | test instrumentation removed from GoMuxFilter and Outbound | - |
| [P5-12](P5-12.md) | the JVM defaults of the images, and the lab on them | [`2026-12-11-phase5-defaults`](../../evidence/2026-12-11-phase5-defaults/README.md) |
| [P5-14](P5-14.md) | one shared poller for CloseWatch | [`2026-12-07-closewatch-poller`](../../evidence/2026-12-07-closewatch-poller/) |
| [P5-15](P5-15.md) | measurement tools, second part | [`2026-12-07-phase5-instruments-2`](../../evidence/2026-12-07-phase5-instruments-2/) |
