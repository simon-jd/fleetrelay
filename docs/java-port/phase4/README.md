# Phase 4: Go against Java on one host

Phase 4 compares the Go reference and the Java port on the same host under the same limits: a closed-loop latency
test, an open-loop test with resources, memory per session and start to /readyz, and, apart, Java-only experiments.
It ends with the comparison report.

- **[Comparison report](report.md)**: the figures of the measuring packages side by side, the method, and what the lab
  cannot show. Every number in it is checked against the raw files by
  [`docs/evidence/2026-12-07-phase4-report/check.py`](../../evidence/2026-12-07-phase4-report/check.py).

## Package documents

Instruments (not exclusive; they build and self-test the tools the measuring packages run frozen):

- [P4-1](P4-1.md): measurement stack, pinned Go and Java lab stacks, samplers, start to /readyz and the AB/BA driver.
  Evidence: [`2026-12-03-phase4-instruments/`](../../evidence/2026-12-03-phase4-instruments/).
- [P4-2](P4-2.md): closed-loop instrument, submission-to-acknowledgement timing on whole Go and Java stacks.
  Evidence: [`2026-12-05-phase4-closed-loop-instrument/`](../../evidence/2026-12-05-phase4-closed-loop-instrument/).
- [P4-3](P4-3.md): open-loop load generator, many device sessions at a fixed arrival rate, coordinated-omission
  corrected histograms. Evidence: [`2026-12-05-phase4-open-loop-instrument/`](../../evidence/2026-12-05-phase4-open-loop-instrument/).
- [P4-15](P4-15.md): closed-loop runner options for P4-4 (labels, the preregistration digest on every run, a Java A/A
  image set). Evidence: in P4-2's directory.
- [P4-16](P4-16.md): open-loop and startup instrument fixes for P4-5. Evidence:
  [`2026-12-05-phase4-instrument-fixes/`](../../evidence/2026-12-05-phase4-instrument-fixes/).
- [P4-17](P4-17.md): throughput instruments for P4-7. Evidence:
  [`2026-12-06-phase4-throughput-instrument/`](../../evidence/2026-12-06-phase4-throughput-instrument/).

Measuring packages (exclusive windows, frozen instruments):

- [P4-4](P4-4.md): closed-loop latency, Go against Java. Evidence:
  [`2026-12-05-phase4-closed-loop/`](../../evidence/2026-12-05-phase4-closed-loop/).
- [P4-5](P4-5.md): open-loop latency, resources, memory per session, the idle send-loop cost, the CloseWatch cost,
  start to /readyz and warm-up, Go against Java. Evidence:
  [`2026-12-06-phase4-open-loop/`](../../evidence/2026-12-06-phase4-open-loop/).
- [P4-7](P4-7.md): control-api request throughput with and without StoreBound, Java only. Evidence:
  [`2026-12-06-phase4-storebound/`](../../evidence/2026-12-06-phase4-storebound/).

Code packages (changes the measurements found or needed):

- [P4-6](P4-6.md): control-api's StoreBound removed where the store's own bounds cover it.
- [P4-9](P4-9.md): two timing-sensitive cancellation tests stabilised. Evidence:
  [`2026-12-03-cancel-it-timing/`](../../evidence/2026-12-03-cancel-it-timing/).
- [P4-10](P4-10.md): CloseWatch scans the kernel TCP table in linear time. Evidence:
  [`2026-12-04-closewatch-scan/`](../../evidence/2026-12-04-closewatch-scan/).
- [P4-11](P4-11.md): a test waits for its connect executor to drain.
- [P4-12](P4-12.md): the verify-full host-name match uses subject alternative names only.
- [P4-13](P4-13.md): the JDK negative name cache turned off in the dispatcher, stream-gateway and device simulator.
- [P4-14](P4-14.md): the lab compose health check waits for PostgreSQL's TCP listener. Evidence:
  [`2026-12-05-lab-postgres-health/`](../../evidence/2026-12-05-lab-postgres-health/).

Report:

- [P4-8](P4-8.md): how the report was written and checked, and the carry-over notes for phase 5.
