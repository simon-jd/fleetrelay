# ADR-021: Dispatcher leadership connection outside the connection pool

## Status

Accepted (java/ implementation line). Date: 2026-12-03. Scope: the `java/` implementation line on branch `java-track`, the same scope line as `docs/adr/020-java-port.md` line 3.

`docs/adr/020-java-port.md` is the umbrella decision. This record is one part of it: the follow-up that lines 34-36 leave for the dispatcher leader-election connection. ADR-020 is unchanged.

## Context

Go holds dispatcher leadership with a session advisory lock on one connection taken from the pgx pool and kept until release.

`internal/control/postgres/store.go` lines 32-35 say `check` must run for the life of the dispatcher, because PostgreSQL releases session locks when the connection is lost and a failed check that was ignored could leave two active leaders. `TryDispatcherLeadership` (lines 36-71) does this:

- Line 37: `s.pool.Acquire(ctx)` takes one connection from the pool.
- Line 42: that connection runs `SELECT pg_try_advisory_lock(hashtext('fleetrelay-dispatcher-v1'))`. The lock string is `pg_try_advisory_lock(hashtext('fleetrelay-dispatcher-v1'))`.
- Lines 46-48: a false result releases the connection and returns acquired false with a nil error.
- Lines 50-55: `release` runs `SELECT pg_advisory_unlock(hashtext('fleetrelay-dispatcher-v1'))` under a 2 s context, ignores the unlock error, then `conn.Release()`.
- Lines 56-69: `check` reads `SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid() AND granted)`. An error is returned as-is. A false result is the error `dispatcher advisory leadership lost`.

`cmd/dispatcher/main.go` lines 36-70 call that pair. An acquire error logs `acquire dispatcher leadership` and `os.Exit(1)` (lines 37-39). A false acquire logs `another dispatcher is already active` and `os.Exit(1)` (lines 41-43). A 1 s ticker (line 48) runs `check` under a 2 s context (lines 55-57). A failed check logs `dispatcher leadership lost; stopping` and cancels the process context (lines 58-61). Lines 66-70 defer the release: cancel, wait for the checker, then `release`. Deferred calls run in reverse order when main returns, so the order is HTTP `Shutdown` (deferred at line 80), then `rdb.Close()` (line 72), then the leadership release; the Java order in decision 5 is the same: HTTP, Redis, leadership. The main loop returns when that context is done (lines 91-93). No `os.Exit` runs on the failed-check path, so the process status is 0. `docs/java-port/contract-inventory.md` line 627 records the same row: leadership lost exits 0 because main returns. An acquire failure stays exit 1 (line 626).

The wire SQL is the block at `docs/java-port/contract-inventory.md` lines 278-282: the try-lock, the `pg_locks` exists check every 1 s with a 2 s timeout, and the unlock on shutdown. The three Java constants below are the same character sequences as the three Go query strings.

`docs/adr/020-java-port.md` lines 13-14 freeze the PostgreSQL schema: Java services never create tables. Lines 32-36 keep hand-written SQL on HikariCP and already place this lock on its own connection outside the pool.

ADR-020 lines 35-36 give one reason for that: inside the pool, `maxLifetime` would retire the connection and release the lock unnoticed. Checked against HikariCP 7.0.2 (below), that reason does not hold for a connection that is borrowed and never returned: Hikari does not retire an in-use connection at `maxLifetime`, it only marks it and closes it when it is returned. The reasons this record keeps are the ones in "Why the lock is not a pooled connection". ADR-020 is not edited here; this record replaces that sentence's reasoning.

## Decision

1. The lock stays a session advisory lock with the Go SQL, on one dedicated connection that is not borrowed from Hikari.

   `java/fleetrelay-store/src/main/java/dev/fleetrelay/store/DispatcherLeadership.java` lines 17-35 and 38-44. `TRY_LOCK`, `UNLOCK` and `HELD` are:

   - `SELECT pg_try_advisory_lock(hashtext('fleetrelay-dispatcher-v1'))`
   - `SELECT pg_advisory_unlock(hashtext('fleetrelay-dispatcher-v1'))`
   - the `HELD` text block, the same `pg_locks` exists query as `internal/control/postgres/store.go` lines 58-61, including its tabs.

   Line 89 opens that connection with `DriverManager.getConnection`. It is not a Hikari borrow. `java/fleetrelay-store/src/main/java/dev/fleetrelay/store/PostgresStore.java` lines 402-411 call `DispatcherLeadership.tryAcquire` and say pool eviction cannot drop the lock.

2. The leader connection has its own bounds. Its 2 s read bound predates phase 3; `docs/java-port/phase3/P3-3.md` (lines 5-6, 46, and 153-161) kept it and added the store's login bound and virtual-thread connect executor.

   `PgBounds#leaderRead` defaults to 2 s (`java/fleetrelay-store/src/main/java/dev/fleetrelay/store/PgBounds.java` lines 21-22 and 40-41). `leaderProperties` sets pgjdbc `socketTimeout` to that duration in whole seconds, rounded up (lines 115-119 and 177-179). After connect, `DispatcherLeadership.java` lines 93-95 call `setNetworkTimeout` with the same duration in milliseconds. Login uses `PgBounds#login` (default 10 s, line 41) through `addLogin` (lines 143-150), which sets `loginTimeout` and `connectExecutor` to `java/fleetrelay-store/src/main/java/dev/fleetrelay/store/PgConnectExecutor.java` (lines 7-14). Statements on this connection do not call `setQueryTimeout`: PgJDBC's query timeout opens a second connection to send `CancelRequest`, and a peer that accepts and then does not answer stalls that cancel for the driver's default 10 s (`DispatcherLeadership.java` lines 32-34 and 168).

3. `check()` runs on the caller and never releases the lock (`DispatcherLeadership.java` lines 22-25 and 120-150). Any failure moves the phase to `LOST`. A later `check()` throws `dispatcher advisory leadership lost` and runs no query (lines 126-127). `close()` from `OPEN` or `LOST` runs `UNLOCK`, ignores the error, then `Connection.abort` (lines 165-185). From `CHECKING` it only aborts. `discard()` aborts with no unlock (lines 187-198).

4. `java/dispatcher/src/main/java/dev/fleetrelay/dispatcher/Leadership.java` is only the interface over `DispatcherLeadership` (lines 5-25). It does not own the loop. The 1 s ticker and the 2 s check bound are in `java/dispatcher/src/main/java/dev/fleetrelay/dispatcher/DispatcherLoop.java` lines 61-76 (`Duration.ofSeconds(1)` at line 62, `Duration.ofSeconds(2)` at line 65). A failed check logs `dispatcher leadership lost; stopping` and cancels the signal context (lines 75-76), unless the group context is already done. `java/dispatcher/src/main/java/dev/fleetrelay/dispatcher/DispatcherApplication.java` lines 19-21 and 114: after `DispatcherLoop.run` returns, `run` returns 0, which is the failed-check exit. An acquire exception returns 1 (lines 88-90). An empty acquire logs `another dispatcher is already active` and returns 1 (lines 92-94). A try-lock that returns empty closes the dedicated connection first (`DispatcherLeadership.java` lines 98-101).

5. Shutdown closes leadership after Redis. `DispatcherLoop.java` lines 27-32 register a release hook that closes Redis and then `lead.close()`. `java/fleetrelay-runtime/src/main/java/dev/fleetrelay/runtime/WorkerGroup.java` lines 76-124 cancel the group, interrupt and join every member, then run that hook. `DispatcherApplication.java` lines 109-121 run the HTTP shutdown as `beforeShutdown`, then the loop, and close the store in `finally`. `docs/adr/020-java-port.md` lines 239-244 state the same order: HTTP shutdown, then `WorkerGroup.shutdown` (Redis close, then leadership close), then the store. control-api installs no handler, so SIGTERM ends that JVM with 143 (lines 244 and 329). That sentence is about control-api, not the dispatcher.

### Why the lock is not a pooled connection

Two layers apply to the data pool. They must not apply to the session that holds this lock.

The pool this tree builds is `java/fleetrelay-store/src/main/java/dev/fleetrelay/store/PostgresStore.java` lines 305-329. The `HikariConfig` is named `fleetrelay-pg` (line 312). `setMaximumPoolSize` is `url.maxPoolSize()` (line 315). `setMinimumIdle` is the DSN minimum clamped to that maximum (line 317). `setMaxLifetime` runs only when `url.maxLifetimeMs()` is greater than 0 (lines 319-321); otherwise the call is skipped and Hikari's default stays. `setIdleTimeout` is the same for idle time (lines 322-324). Validation and connection timeouts come from `PgBounds` (lines 325-326). The pool object is `PostgresStore.WakingPool` (line 329; class at lines 205-242), a `HikariDataSource` subclass: when a borrow finds no idle connection while a connection creator is sleeping in Hikari's backoff after a failed dial, it wakes that creator first, so the next dial starts at once (`docs/java-port/phase3/P3-20.md`). It sets nothing, and every setting and Hikari behaviour in this section applies to it unchanged. A search of `java/fleetrelay-store/src/main` finds no `leakDetectionThreshold` and no `keepaliveTime`.

`java/fleetrelay-store/src/main/java/dev/fleetrelay/store/PgUrl.java` lines 70-73 and 137-141 map pgx pool options onto Hikari's limits: `pool_max_conn_lifetime` is applied only at or above 30 s, and `pool_max_conn_idle_time` only at or above 10 s. Shorter, zero and negative durations are left at Hikari's default, because Hikari uses 0 for "never expire" and for "idle eviction off". Lines 406-407 turn a duration below those floors into 0 ms, which is what makes `PostgresStore.java` lines 319-324 skip the setters. The default maximum, when `pool_max_conns` is unset, is `max(4, CPUs)` (lines 70-71 and 176).

Beside the pool, `StoreDeadline` is the per-call watchdog behind `PostgresStore.guard` (`PostgresStore.java` lines 439-459; `inTx` calls `guard`). `java/fleetrelay-store/src/main/java/dev/fleetrelay/store/StoreDeadline.java` lines 22-34: every public store call attaches the pooled connection it borrowed, and on expiry the watchdog closes that connection's plain TCP socket, aborts the connection, and evicts it. The leader connection is opened with `DriverManager` and is never attached.

HikariCP in this build is 7.0.2. `docs/evidence/2026-12-03-java-runbook/adr-021/hikari-dependency-tree.txt` resolves `com.zaxxer:HikariCP:jar:7.0.2`. `java/pom.xml` line 62: HikariCP is managed by the Spring Boot 4.0.10 BOM. The rows below that are general Hikari behaviour were checked against tag `HikariCP-7.0.2`:

- https://github.com/brettwooldridge/HikariCP/blob/HikariCP-7.0.2/README.md
- https://github.com/brettwooldridge/HikariCP/blob/HikariCP-7.0.2/src/main/java/com/zaxxer/hikari/HikariConfig.java
- https://github.com/brettwooldridge/HikariCP/blob/HikariCP-7.0.2/src/main/java/com/zaxxer/hikari/pool/HikariPool.java
- https://github.com/brettwooldridge/HikariCP/blob/HikariCP-7.0.2/src/main/java/com/zaxxer/hikari/pool/ProxyConnection.java

| behaviour | configured fact or general Hikari behaviour | source | effect on a lifetime borrow |
|---|---|---|---|
| `maximumPoolSize` | Configured: `setMaximumPoolSize(url.maxPoolSize())`. General: README, the maximum the pool may reach, idle and in-use together; default 10 | `java/fleetrelay-store/src/main/java/dev/fleetrelay/store/PostgresStore.java` line 315; README `maximumPoolSize` | takes a data connection away |
| `maxLifetime` | Configured: set only for a usable `pool_max_conn_lifetime`, else Hikari's default (30 min, minimum 30 s). General: README, an in-use connection is never retired, only removed once closed. `HikariPool.MaxLifetimeTask` calls `softEvictConnection(entry, "(connection has passed maxLifetime)", false)`, which marks the entry and closes it only when the bag can reserve it (it is idle) | `java/fleetrelay-store/src/main/java/dev/fleetrelay/store/PostgresStore.java` lines 318-321; `java/fleetrelay-store/src/main/java/dev/fleetrelay/store/PgUrl.java` lines 137-138 and 406; README `maxLifetime`; HikariPool.java at the tag above | none while held |
| `keepaliveTime` | Not set on this pool. General: README, a keepalive runs only on an idle connection; default 2 min, minimum 30 s. `HikariPool.KeepaliveTask` acts only when `connectionBag.reserve(entry)` succeeds | search of `java/fleetrelay-store/src/main`; README `keepaliveTime`; HikariPool.java at the tag above | none while held |
| broken-connection eviction | General: `ProxyConnection.checkException`. An `SQLException` whose SQLSTATE starts with `08`, or is `0A000`, `57P01`, `57P02`, `57P03`, `01002`, `JZ0C0` or `JZ0C1`, or whose vendor code is 500150, 2399 or 1105, marks the connection broken: a warning, the leak task cancelled, `poolEntry.evict("(connection is broken)")` (the physical connection is closed), and the delegate replaced with a closed connection | ProxyConnection.java at the tag above | ends the session and drops the lock |
| `leakDetectionThreshold` | Not set on this pool. General: README, how long a connection may be out of the pool before a leak is logged; default 0, disabled. The `HikariConfig` field has no initializer | search of `java/fleetrelay-store/src/main`; README `leakDetectionThreshold`; HikariConfig.java at the tag above | none while held |
| `StoreDeadline` | Configured store behaviour, not a Hikari setting. A pooled connection attached to a store call that overruns `PgBounds#call` is aborted and evicted | `java/fleetrelay-store/src/main/java/dev/fleetrelay/store/StoreDeadline.java` lines 22-34; `java/fleetrelay-store/src/main/java/dev/fleetrelay/store/PostgresStore.java` lines 331-347 and 452-459 | ends the session and drops the lock |

`maxLifetime` and `keepaliveTime` do not end a session that is never returned. They would matter for a design that returned the connection to the pool between checks, and that design cannot work: the next borrow may be a different backend, `pg_locks` filtered by `pg_backend_pid()` does not show the lock there, and the lock stays on the old backend or is dropped when Hikari retires that backend. The lock has to stay on one session for its lifetime.

A borrowed leader connection that saw, for example, SQLSTATE `0A000` on any statement would have its session closed by the pool. The next check would fail with a closed connection and the dispatcher would stop. With the dedicated connection, only the dispatcher's own code ends the session. If an operator set `leakDetectionThreshold`, a lifetime borrow would be logged as a leak for as long as it was held. That log would not close the connection.

## Rejected alternatives

1. **A pooled connection held for the process lifetime.** It takes one slot of `maximumPoolSize` for good (the table above). It is subject to `ProxyConnection.checkException`, to `StoreDeadline` if a store call attaches it, and to `PostgresStore.close`, which closes the Hikari pool (`java/fleetrelay-store/src/main/java/dev/fleetrelay/store/PostgresStore.java` lines 138-153 and 392-395). The shutdown order closes leadership before the store, so a lock that lived on a pool connection would still be tied to pool eviction and to pool close. The variant that borrows a fresh pool connection for each check loses the session: the next borrow can be another backend, and the `pg_backend_pid()` check does not see the old lock.

2. **`pg_advisory_xact_lock` per batch.** A transaction-scoped lock holds exclusivity only inside that transaction. Two dispatchers could take turns between batches. The fixed contract is a session lock checked every 1 s (`docs/java-port/contract-inventory.md` lines 278-282), the same `pg_try_advisory_lock(hashtext('fleetrelay-dispatcher-v1'))` Go runs.

3. **A lease row with an expiry.** That needs a new table or a new column. The schema under `migrations/` is unchanged, and Java services create no tables (`docs/adr/020-java-port.md` lines 13-14).

## Consequences

### Correctness

One dispatcher holds `pg_try_advisory_lock(hashtext('fleetrelay-dispatcher-v1'))` for the life of its leader session. The three statements on the wire are the Go strings. A failed check stops the process with status 0 in both implementations. An acquire error, and a try-lock that returns false, exit 1. The same overlap Go has remains: after the lock is gone and before the old process sees the failed check, a publication already started can finish (`docs/java-port/phase2/P2-4.md` line 74). A Go dispatcher and a Java dispatcher exclude each other because they issue that same try-lock. None of the leadership tests cited below runs a Go dispatcher and a Java dispatcher against one database at the same time. `LeadershipHalfOpenIT` runs each binary on its own database (`java/dispatcher/src/test/java/dev/fleetrelay/dispatcher/LeadershipHalfOpenIT.java` lines 87-91, via `HalfOpenRig.eachBinary`). The cross-implementation exclusion follows from the SQL. It is not a recorded paired run.

### Safety

Losing the leader session releases the lock on the server (`internal/control/postgres/store.go` lines 32-35). A failed check moves to `LOST` and keeps throwing, and does not unlock (`java/fleetrelay-store/src/main/java/dev/fleetrelay/store/DispatcherLeadership.java` lines 120-150). `close()` is what unlocks, ignoring unlock errors, then aborts. The leader connection's bounds are its own: 2 s read (`socketTimeout` and `setNetworkTimeout`), login bound `PgBounds#login` via `PgConnectExecutor`, and no query timeout.

### Operations

A running dispatcher has one extra PostgreSQL backend, the leader connection, in addition to the pool. A standby that loses the try-lock closes that connection and exits 1. The Java section of `docs/runbook.md` tells an operator about the extra backend. Shutdown order is ADR-020 lines 239-244, cited above.

### Cost

One extra backend per running dispatcher. Negligible next to the pool.

### Migration

None. No schema change and no new lock key. A Go dispatcher and a Java dispatcher that both run this SQL take the same lock.

## Rollout, rollback, verification

The `java/` dispatcher already runs this. Rollback of the Java process is a build that does not acquire the lock. The schema and the lock key stay. While both implementations take the lock, they exclude each other. There is no data migration.

### Verification

Each test below was read for what it asserts.

- `java/fleetrelay-store/src/test/java/dev/fleetrelay/store/DispatcherLeadershipIT.java`. `singleLeaderUntilReleaseAndLossIsDetected` (line 54): a second acquire is empty, closing the pool does not drop the lock, the pool backend pid differs from the leader pid, and after `close` a new acquire succeeds. `failedCheckIsTerminal` (line 80): an interrupted check ends in `LOST`, a later check throws, and the lock is still held until `close`. `closeDuringHeldDoesNotReturnSuccess` (line 116): `close` during an in-flight check does not return success. `terminateOnlyThatBackend` (line 148): `pg_terminate_backend` of the leader pid makes `check` fail, and another session's `pg_advisory_lock(1)` survives.

- `java/fleetrelay-store/src/test/java/dev/fleetrelay/store/FrozenPeerLeadershipIT.java` (class note, lines 13-14: a query timeout would open a second connection, and every test asserts the proxy accepted none). `tryAcquireOnFrozenProxyFails` (line 40) returns inside 3 s. `closeOnFrozenIdleLeaderIsBounded` (line 66) returns inside 2.5 s. `closeDuringBlockedCheck` (line 84) returns while `check` is blocked. `failedCheckKeepsTheLockUntilClose` (line 126): after a failed check a second acquire on the direct URL is still empty, and line 133 requires the harness order cancel, then the check thread returned, then close. `shutdownHarnessFailsInsteadOfHanging` (line 148): with the leader read bound off, the harness fails inside its join instead of hanging.

- `java/fleetrelay-store/src/test/java/dev/fleetrelay/store/LeadershipPoolIsolationIT.java`. `aPoolOfOneServesStoreCallsWhileTheLockIsHeld` (line 41): `pool_max_conns=1` still serves `listDevices` and `ping`, the pool reports one connection, and the lock holder is the leader backend, not the pool backend. `replacingThePoolConnectionsLeavesTheLockHolderAlone` (line 56): `softEvictConnections` replaces the pool backend and leaves the leader pid and the lock in place.

- `java/dispatcher/src/test/java/dev/fleetrelay/dispatcher/LeaderExclusivityIT.java` (the Java launcher from `java/dispatcher/src/test/java/dev/fleetrelay/dispatcher/Support.java` line 45, not the Go binary). `quiescentPeerExitsWithoutPublishing` (line 117): a second process exits 1 with `another dispatcher is already active` and adds no fleet event. `successorPublishesEveryRowCommittedBeforeItStarts` (line 37): terminating the leader backend exits 0, and a successor started after that exit publishes the rows committed before it starts.

- `java/dispatcher/src/test/java/dev/fleetrelay/dispatcher/LeaderFrozenPeerIT.java`. `frozenLeadershipPublishesNothingThatStartsAfterLoss` (line 49): freezing the leader path stops publications that start after the loss; the pool stays on the direct URL. `forkedProcessExitsWhenThePeerFreezes` (line 172): the process logs `dispatcher leadership lost; stopping`, exits 0, and after the proxy is cut a new acquire succeeds.

- `java/dispatcher/src/test/java/dev/fleetrelay/dispatcher/LeadershipHalfOpenIT.java`, the half-open bound from `docs/java-port/phase3/P3-3.md` lines 265-270. `frozenPathEndsLeadershipAndASuccessorTakesOver` (line 51) runs on Go and on Java: a frozen path logs leadership lost within 3.5 s, the process exits 0, the frozen backend keeps the lock until the path is cut, and a successor then holds the lock. The Java process uses `pool_max_conns=1` (lines 152-155), so the lock is not on the pool connection. `acquisitionFreezeExitsWithinTheReadBound` (line 61) is Java only: a frozen `TRY_LOCK` exits 1 within 5 s and logs `acquire dispatcher leadership`.

`docs/evidence/2026-12-02-phase3-pg-half-open/README.md` is the P3-3 record of that leader path: the detection run includes `LeadershipHalfOpenIT` (lines 14-16), and `dispatcher-leader-read-off` (line 47) shows the frozen try-lock case failing when the leader read bound is off.

## Supersedes / superseded by

Supersedes nothing. Part of ADR-020. Not superseded. The decision of ADR-020 is unchanged; this record replaces the reasoning at ADR-020 lines 35-36 (see Context).
