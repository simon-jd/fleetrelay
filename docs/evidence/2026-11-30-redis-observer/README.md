# RedisReconnectIT observer and closed-channel races (P2-15)

Results are described in [P2-15](../../java-port/phase2/P2-15.md).

Source: uncommitted P2-15 change on `ae1e01906ea14fc6ab526b0678de497acd7eacb8`. [`sources.sha256`](sources.sha256) holds the SHA-256 of the two test files that were built and run (`RedisReconnectIT.java` and `RedisObserverClassificationTest.java`); `sha256sum -c docs/evidence/2026-11-30-redis-observer/sources.sha256` from the repository root checks that a tree holds them. Machine: 32-thread x86-64 host, Linux 7.0.0-42-generic, Ubuntu 26.04.1 LTS. OpenJDK 25.0.5.1 (build 25.0.5.1+2-1-26.04.1-Ubuntu). Apache Maven 3.9.16. Python 3.14.4. Docker Engine 29.10.1 (API 1.57). Lettuce 6.8.2.RELEASE, netty 4.2.20.Final, Redis image `redis:8.2-alpine`. Every build ran with `FLEETRELAY_REQUIRE_INTEGRATION=1`, `LC_ALL=en_US.UTF-8`, the default Testcontainers Ryuk and dynamic ports.

## What differs from the raw output

- Test reports keep their `testsuite` and `testcase` elements and the failure details, with every attribute except the `testsuite`'s `xsi:noNamespaceSchemaLocation`. Their `properties`, `system-out` and `system-err` elements are removed, because they hold local paths and account details. The reports are then written out again with Python's ElementTree: re-indented, with the XML declaration `<?xml version='1.0' encoding='utf-8'?>`, CDATA sections written as escaped text, and the `xmlns:xsi` declaration, unused once that attribute is gone, left out. Parsed, they hold the same elements, attributes and text as the raw reports apart from these removals.
- In the Maven logs, three strings are replaced and nothing else changes: the repository root of the build is written as `$TREE`, the home directory as `~`, and the account name as `<user>` (it appears in Spring Boot's `started by` lines). The host name would be written as `<host>`; it does not occur, and `check.py` fails if the marker appears. The logs were read as UTF-8 with invalid bytes replaced; they held none.
- The mutation diffs' `---` and `+++` header lines carry no file times.
- The Maven logs are gzip files whose headers store no file name and no time. The package's text guards for tool names, private paths, home paths, the host name and the account name scan them decompressed, in addition to the other files. The same guards also check the names: every file or directory name here may use only letters, digits, `.`, `_` and `-`, and no path may match the patterns they search for. They require the three source and document files of the package and every file here to be a regular file, not a link, and to be UTF-8 text without NUL bytes: a `*.gz` file after decompression, which needs gzip data whose first header has no optional fields, and every other file as stored. A second compression layer, a zip or other archive, another compression format or UTF-16 text therefore fails them instead of hiding text from the scan. The guards read only the first four bytes of a gzip header, up to its flags: they do not check its time field or the headers of any further gzip member in the file. `check.py` checks both, as listed below: it requires each `*.gz` file to be a single member whose header stores no time.

## What `check.py` checks

[`check.py`](check.py) checks this directory against itself and against the tables of the result document: `python3 -B docs/evidence/2026-11-30-redis-observer/check.py`. It reads no source file.

- Original failure: the stack trace lines; every `offset_ms` recomputed from `ns` and the series' first event; the restart 3 rows are contiguous, end the series, and hold the last reply, the `CLIENT LIST` start, the route close, the stop and the start at the offsets in the result document, with no observer event between that reply and that start or after +16435.2 ms; a row that appears in both excerpts is the same in both; in restarts 1 and 2, every `CLIENT LIST` start between the two replies but the last is answered by one `RedisConnectionException` outage, and the last by the second reply; the excerpt's outage rows match the series' outage count, and the series' `CLIENT LIST` starts equal its replies plus its outages plus the last, failed start.
- Mutations: each report's totals and failed test names against `results.json` and against the expected failures of each copy; the exit codes; the copies ran one after another; each diff is one hunk whose old side is not empty and equals, at the stated lines, the copy of lines 108-137 of `RedisReconnectIT.java` that `check.py` holds (the file is pinned by `sources.sha256`), and applying it makes exactly the change that `check.py` lists for that mutation.
- Runs: each focused report's totals, test names and suite time against `focused.json`; each focused log's dispatcher Failsafe result, its `RedisReconnectIT` line (Maven's rounded time within 0.006 s of the report's) and its line for the 16 classification tests; the recorded log times put the focused logs after the clean verify, in order; the clean verify's per-module results recomputed from its log, their sum against `clean-verify.json`, the Maven status lines, and its classification and `RedisReconnectIT` lines.
- The directory holds only regular files and readable directories, no `__pycache__` and at least one file; every file, raw and, for gzip data, decompressed, holds no absolute home path; no file other than a `*.gz` file starts with gzip data; and every `*.gz` file is a single gzip member whose header has no optional fields (such as a file name) and no time.
- The result document's tables against the files here: the offsets of the Cause table (the ones checked above), the test list, each mutation row's exit code, failure count and, where the row names them in backticks, failed tests, the run tables and the floor, and the whole clean verify command row (command, exit code, time and all four counts); and every Markdown link of the result document and this README that resolves into this directory (inline, with or without angle brackets, a fragment or a title, or a reference definition) names a file that exists here.

It does not recompute: the test floor, which is copied from the acceptance run (the largest test count of a merged phase 2 revision in this revision's history); the start and end times of the mutation copies and the log times, which it only checks for order; the full event series of the failing run, of which only the excerpts are committed; the host and account names, which the package's guards check on the machine that ran them.

## Original failure

The failing run was a strict `clean verify` on 2026-11-30 of a tree based on `ae1e019`, before this change.

| File | Content |
|---|---|
| [`original-failure/failsafe-report.txt`](original-failure/failsafe-report.txt) | Failsafe's text report for `RedisReconnectIT`: the assertion and its cause chain |
| [`original-failure/restart3-events.jsonl`](original-failure/restart3-events.jsonl) | The test's own event rows of the `fixed` series from the `CLIENT LIST` start of the last observer reply before restart 3 to the restart, with `offset_ms` from the series' first event |
| [`original-failure/observer-around-stops.jsonl`](original-failure/observer-around-stops.jsonl) | For each of the three restarts, the observer's events from its last reply before the stop to its first reply after it (restart 3 has none), plus the stop and start events |
| [`original-failure/fixed-series-summary.json`](original-failure/fixed-series-summary.json) | Event counts of the whole series and every `unavailable` text it recorded |

## Mutations

[`mutations/results.json`](mutations/results.json) lists, for the unmutated copy and each of the twenty mutations, the Maven exit code, the start and end time, the totals of the classification test's report and the failed test names. `remove-branch` and `exact-class` undo the fix; `root-cause-only`, `direct-or-root`, `first-two-or-root`, `direct-subclass-only`, `depth-two`, `fixed-four-levels`, `class-keyed-cycle-guard`, `walk-suppressed`, `name-contains-closed`, `reset-tolerant` and `exact-redis-class` are near misses of the cause walk; `accept-any-redis`, `no-redis-guard` and `disconnected-before-guard` check that other failures still stop the observer; `disconnected-first`, `walk-before-disconnected` and `constant-disconnected-text` check that the earlier forms keep their event text; `no-cycle-guard` checks that the cause walk ends. Each `<name>.diff` is the change against this package's `RedisReconnectIT.java` and each `<name>.xml` is the test report. Command, in each copy:

```sh
java/scripts/mvn -B -pl dispatcher -am test -Dtest=RedisObserverClassificationTest -Dsurefire.failIfNoSpecifiedTests=false
```

## Runs

| File | Content |
|---|---|
| [`runs/clean-verify.json`](runs/clean-verify.json) | The strict `java/scripts/mvn -B clean verify`: arguments, exit code, every module's Surefire and Failsafe result parsed from its log, the totals, Maven's final status and time, the totals of all test reports after the acceptance commands, and the test floor (the largest test count of a merged phase 2 revision in this revision's history) |
| `runs/clean-verify.maven.log.gz` | That build's Maven log |
| [`runs/focused.json`](runs/focused.json) | Arguments, exit code, log time, totals, suite time and test case names of the ten consecutive focused runs |
| `runs/focused-01.xml` to `runs/focused-10.xml` | The `RedisReconnectIT` Failsafe report of each focused run |
| `runs/focused-01.maven.log.gz` to `runs/focused-10.maven.log.gz` | The Maven log of each focused run |

Focused run command, after deleting the previous `RedisReconnectIT` report:

```sh
java/scripts/mvn -B -pl dispatcher -am verify -Dtest=RedisObserverClassificationTest -Dsurefire.failIfNoSpecifiedTests=false -Dit.test=RedisReconnectIT -Dfailsafe.failIfNoSpecifiedTests=false
```
