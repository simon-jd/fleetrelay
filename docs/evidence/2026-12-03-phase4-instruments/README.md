# Phase 4 instrument self-test (P4-1)

Checks of the measurement instruments, not FleetRelay results. The package doc
`docs/java-port/phase4/P4-1.md` (section "Self-test") lists the numbers and the instrument limits.

Recompute: `python3 -B check.py` in this directory. It reads only the files here (and, inside the
repository, `java/perf/compose.perf.yml` and the code fingerprint) and exits 1 on any failed check.

## Layout

- `<case>/<label>/`: one published attempt (`run.json`, the self-test's `selftest.json` where the case
  writes one, raw sampler CSVs as gzip, compose and docker logs, host-state). Paths inside are relative to
  the repository root.
- `images/`: `images.json` (tag, image id, source fingerprint and git commit per service and side) and the
  build logs of the round's images.
- `unit-test-negative-controls.json`: each rule removed in a copy of the tree and the unit tests that failed.
- `superseded/<round>/<case>/<label>/`: attempts of earlier rounds, published because every attempt in the
  ledger is published; not results of the current code (reasons below).

## Current round `p4-1-r8-`

| Case | Attempts |
|---|---|
| accuracy-cpu | `p4-1-r8-accuracy-cpu` |
| accuracy-mem | `p4-1-r8-accuracy-mem` |
| cpuset | `p4-1-r8-cpuset`, `p4-1-r8-cpuset-java`, `p4-1-r8-cpuset-refusal` |
| hostyield | `p4-1-r8-hostyield` |
| interrupt | `p4-1-r8-interrupt`, `p4-1-r8-interrupt-child` |
| overrides | `p4-1-r8-overrides`, `p4-1-r8-overrides-cpu`, `p4-1-r8-overrides-jto`, `p4-1-r8-overrides-mem`, `p4-1-r8-overrides-neg-direct`, `p4-1-r8-overrides-neg-hand`, `p4-1-r8-overrides-neg-jto`, `p4-1-r8-overrides-neg-mismatch`, `p4-1-r8-overrides-neg-nocs`, `p4-1-r8-overrides-neg-oom`, `p4-1-r8-overrides-neg-second`, `p4-1-r8-overrides-neg-xmx` |
| quiet | `p4-1-r8-quiet`, `p4-1-r8-quiet-m1`, `p4-1-r8-quiet-m2` |
| samplers | `p4-1-r8-samplers-go`, `p4-1-r8-samplers-java` |
| startup | `p4-1-r8-startup`, `p4-1-r8-startup-control-api`, `p4-1-r8-startup-dispatcher`, `p4-1-r8-startup-first`, `p4-1-r8-startup-gateway-a` |

## Superseded rounds

| Round | Attempts | Why superseded |
|---|---|---|
| r0 | 24 | earlier code: before the startup timer read stderr and timed the start call concurrently, before the acceptance-lock holder rule and the `measure` hook; its quiet case was stopped from outside while waiting for a quiet host (it held the acceptance lock it was waiting on, which the holder rule now fixes), and the java cpuset run did not start |
| r1 | 24 | earlier code: before the JVM cap set included the flags the images set through JAVA_TOOL_OPTIONS (origin `environment`), before the runner pinned itself to CPUs 28-31 and saved host-state before and after every attempt, before images.json became required and pair labels lower case, and while the memory accuracy case wrote exactly 64 MiB |
| r1-quiet-wait | 1 | same code as r1; the quiet case waits for six consecutive samples without a hit before its window and gave up after 180 minutes (2,116 samples from 18:54 to 21:54Z, none without a hit: other builds, tests and Testcontainers of this project ran the whole time). Its selftest.json keeps every waiting sample. It is not a failed instrument check; the quiet case is run again in a window without other work |
| r2 | 3 | the quiet case of the r1 code and images, run on its own in a window without other work; superseded with r1 |
| r3 | 4 | the memory accuracy case wrote exactly 64 MiB and read 67,086,336 bytes, 22,528 bytes under the 64 MiB floor, because the idle baseline moves by some KiB between the two windows; the case was changed to write 65 MiB and the round stopped after four attempts (the java cpuset attempt is recorded as interrupted by SIGTERM) |
| r4 | 29 | earlier code: before the start-to-readyz single-service mode compared image ids with images.json and checked the measured container and its dependencies against the stack file, and while the PrintFlagsFinal comparison ran without the measured service's memory, CPU and cpuset limits (so an appended -XX:-UseContainerSupport was not refused); its quiet case p4-1-r4-quiet is included |
| r5 | 30 | Earlier code used the image paths alone to classify Java pairs, registered parent ledger activity incompletely and lacked project labels on JVM flag helpers. Startup timing summaries in this archive agree with the raw records. |
| r6 | 30 | Earlier code could remove pre-existing resources, accept schedule drift, reject a valid gateway memory variant, and omit the preregistration digest on setup failures. |
| r7 | 30 | Same instrument code as r8. Integration with java-track 27318ba changed the code fingerprint (Java service code merged in), so these attempts and their images no longer match the current tree; its quiet case p4-1-r7-quiet2 is included. |
| r7-quiet-stopped | 2 | Same code and images as r7. The quiet case p4-1-r7-quiet was stopped by an external SIGTERM at 2026-12-05 01:23:09Z after its quiet wait and the first window child; it is recorded as interrupted and was run again as p4-1-r7-quiet2. |
| s1 | 25 | earlier code: before the startup timer read stderr and timed the start call concurrently, before the acceptance-lock holder rule and the `measure` hook; its quiet case recorded hits from other work of this project that ran during the window |
