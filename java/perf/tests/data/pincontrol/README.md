# Recordings of java/perf/pincontrol

Each stem is one pincontrol attempt on this host, copied without changes except that `<stem>.json` keeps only the
fields of run.json's `pincontrol` object that the tests read back (image and image id, java version, settings path
and SHA-256, threshold, fixture digests, recording digests, per-case results).

| stem | runtime image | settings | threshold |
|---|---|---|---|
| java21-1ms | eclipse-temurin:21-jre | java/perf/jvmrec-default.jfc | 1ms |
| java25-1ms | the phase-5 Java 25 stream-gateway runtime image | java/perf/jvmrec-default.jfc | 1ms |
| java21-off | eclipse-temurin:21-jre | java/perf/pincontrol-off.jfc | 20ms |

Files per stem: `<stem>.fixture.log` (the fixture's output), `<stem>.print.json.gz` (the JSON of the host JDK 25's
`jfr print --json --events jdk.VirtualThreadPinned`), `<stem>.jfr.gz` (the recording; only for the stems with the
pinned event enabled), and the same three files of the attempt's second fixture run (parallelism 2) as
`<stem>.p2.fixture.log`, `<stem>.p2.print.json.gz` and `<stem>.p2.jfr.gz`. The tests parse each print again and
compare the per-case counts and expectations (both monitor-entry settings included) with `<stem>.json`, and check
that no file holds the host name, the account name or the home directory.
