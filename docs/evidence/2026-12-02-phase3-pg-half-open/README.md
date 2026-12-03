# P3-3 evidence: PostgreSQL half-open and login bounds in the store

Package doc: [`docs/java-port/phase3/P3-3.md`](../../java-port/phase3/P3-3.md). `python3 -B check.py` recomputes and
checks everything below (its docstring lists the checks). Paths are repository-relative; the repository root is
written `$TREE` and the home directory `~` in copied text. Machine label and load: `java/scripts/host-state`
snapshots in `detection-times/` (32 cores, i9-13900K, shared host). Tools: JDK 25.0.5.1, Maven 3.9.16, Go 1.26.8,
Docker 29.10.1, pgjdbc 42.7.14, HikariCP 7.0.2. Detection uses `postgres:17.6-alpine` and `redis:8.2-alpine`. This
package makes no throughput measurement: control-api keeps its per-request `StoreBound` (D-30), so the contract's
before/after throughput comparison does not apply (package doc, "control-api").

## detection-times/

One evidence run on the final code, before the counted acceptance: a targeted
`java/scripts/mvn -B -pl fleetrelay-store,dispatcher,control-api -am verify` of the classes that write timings
(`StoreHalfOpenIT`, `HungStoreReplyIT`, `LeadershipHalfOpenIT`, `DispatcherPostgresHalfOpenIT`,
`DispatcherLoginTimeoutIT`) plus the classes whose reports hold the in-build controls (`StoreLoginBoundTest`,
`StoreLoginOptionsTest`, `StoreShutdownTest`, `OpenCancelIT`, `DispatcherStartupSignalIT`), with
`FLEETRELAY_REQUIRE_INTEGRATION=1`.

- `run.txt`: the exact command, UTC start and end, HEAD, the number of `git status --porcelain` lines (the package's
  changes were uncommitted), each copied file's modification time (UTC) and the SHA-256 of `sources.sha256`. Image
  rows (`image`, UTC, module, class, container id, tag, image id) come from `ContainerImageLog`, which appends
  `java/<module>/target/it-evidence/container-images.tsv` while `FLEETRELAY_P3_3_IMAGE_LOG=1`. The collector keeps
  the rows whose time falls inside the run. The listener is inert unless that variable is set. A row means the
  container existed in this JVM's Testcontainers session while that class ran: a shared fixture started by an earlier
  class is recorded again under later classes. These modules do not run test classes in parallel. `check.py` checks
  rows per tag, so it does not notice a missing second container of the same tag (such as `TlsPostgres` next to the
  shared PostgreSQL fixture in `StoreHalfOpenIT`).
- `sources.sha256`: SHA-256 of every file under `java/fleetrelay-store/src`, `java/dispatcher/src` and
  `java/control-api/src` at collection time.
- `<module>.P3-3-<class>.tsv`: one row per measurement, with the UTC time it was taken, the test, the binary (go or
  java), the quantity, the value in milliseconds (or a count) and the bound the test asserts (`-` when only recorded).
  Rows measured outside the run window are not copied: the store writers append to a file that already exists.
- `<module>.<class>.xml`: the JUnit reports of those classes, rewritten without `properties`, `system-out` and
  `system-err` (they hold local paths and account details).
- `host-state-before.txt`, `host-state-after.txt`.

## negative-controls/

Saved runs of the process-level negative controls, on the detection run's sources or, for the four with a
`mutation.patch`, on those sources plus that patch applied to a scratch copy (`run.txt` records the command, window,
exit status and source digest; the reports are cleaned as above):

| directory | change | expected |
|---|---|---|
| `control-api-bounds-off` | `FLEETRELAY_P2_3_STORE_BOUND_MS=0` turns off the kept `StoreBound`, and `mutation.patch`, applied to a scratch copy, makes `ControlApiMain.storeBounds()` return call and read off (login bound left on), so neither layer is left | `halfOpenPostgresRecovers` and `halfOpenHoleLongerThanTheBound` fail (Java never recovers); `halfOpenReadyzDuringTheHole` passes (it targets the login path) |
| `dispatcher-leader-read-off` | `-Dfleetrelay.store.leader-read-bound-ms=0` on the Java dispatcher | the frozen-path case passes (Go's 2 s check context bounds it); the TRY_LOCK case fails (no exit in time) |
| `dispatcher-bounds-off` | login, call and read bounds off | both `DispatcherLoginTimeoutIT` cases and `holeThenHealOldStayDead` fail |
| `dispatcher-driver-executor` | `-Dfleetrelay.store.connect-executor=driver` (login bound on) | `silentLoginsEndAtTheBoundAndLeakNothing` fails (platform connect threads and sockets accumulate) |
| `dispatcher-check-context-removed` | `mutation.patch` (the 2 s check context in `DispatcherLoop` becomes one day) applied to a scratch copy of the tree, plus `-Dfleetrelay.store.leader-read-bound-ms=0` | the frozen-path case fails on the Java dispatcher (no "leadership lost" in time); the Go side of the same method still passes. Its `run.txt` names the patch instead of HEAD; `check.py` checks the patch touches only `DispatcherLoop.java` |
| `control-api-no-watchdog` | `mutation.patch` on a scratch copy makes `StoreDeadline` schedule an empty task instead of `call::expire`. The run selects only `HungStoreReplyIT#lockWaitFailsAtTheBoundWhileOtherRequestsSucceed` | that method fails: the first acquire does not reply at its watchdog deadline |
| `control-api-expire-all` | `mutation.patch` on a scratch copy makes the scheduled task expire every active call | that same method fails: the independently blocked acquire does not return 201 |

The in-build negative controls run in every build and are in the detection run's reports. Each passes only when
its positive assertion throws: `StoreHalfOpenIT.withoutBoundsAFrozenReadStaysBlocked`,
`withoutTheWatchdogAFrozenWriteStaysBlocked`, `withAbortAloneAFrozenTlsWriteStaysBlocked`, and
`withTheTokenOnSocketFactoryArgTheOpenFailsClosed` (a token carried in `socketFactoryArg` would be lost on a bare
`socketFactoryArg` URL, the tracker would record no socket, and
`bareSocketFactoryArgTlsWriteFailsWithinTheCallBound` could not open its store);
`StoreLoginBoundTest.withTheDriverExecutorAThreadStaysBehind`;
`StoreLoginOptionsTest.withoutTheClampALongUrlDoesNotEndAtTheCap`;
`OpenCancelIT.anExtraSocketMakesTheLiveEofWaitTimeOut` and `inlineCloseLeavesHikariWorkers`;
`DispatcherStartupSignalIT.withoutTheStartupContextTheSilentLoginMissesTheDeadline` and
`withoutCreatorInterruptTheFillMissesTheDeadline`. The same reports' positive cases passed: every
`StoreShutdownTest` case, every `StoreLoginOptionsTest` case, every `DispatcherStartupSignalIT` case, and
`OpenCancelIT.firstPingCancelEndsPeersWhileTheJvmIsAlive`.

## mechanism-probe/

The measurements behind the design's choice of mechanism (single observations, design input, not results):
`v1` (read timeout, keepalive and network timeout against a frozen proxy and a paused container; silent login),
`v2` (a read timeout against a blocked write; abort), `v3` (TLS: abort alone, closing the plain socket under TLS
then aborting, platform and virtual callers, Hikari borrow validation; `javap/` holds the bytecode excerpts the design
relies on). Each directory contains the probe sources and original logs. The reproduction scripts
(`docker-resources.sh`) track the Docker IDs they create and remove their anonymous volumes. The first probe uses
the JDK selected by the environment.

## collect.py

Copies and cleans the files above from a run (`detection` and `negative` modes). A detection copy of a TSV keeps
only rows measured inside the recorded window. Image rows are the `container-images.tsv` lines inside that same
window, from every module for a detection run and from the targeted modules for a negative control.
