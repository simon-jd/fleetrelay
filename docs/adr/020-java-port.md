# ADR-020: Java 25 / Spring Boot 4 implementation behind the unchanged contracts

Status: Accepted. Date: 2026-11-25. Scope: the `java/` implementation line on branch `java-track`.
Updated: phase-2 decisions added 2026-11-28.

## Context

FleetRelay's four services (control-api, dispatcher, stream-gateway, device-sim) are written in Go. A second
implementation in Java is being built so the two can be compared on the same machine, under the same Docker lab
and the same contracts. The Go code is the baseline and keeps working; nothing in it changes for the Java
work.

Fixed constraints, all owned by the Go side: the gRPC proto (`api/fleetrelay/v1/relay.proto`), the
PostgreSQL schema (`migrations/`; Java services never create tables), REST paths, the WebSocket JSON
protocol, Redis Streams keys, consumer groups and command parameters, Prometheus metric names and environment
variable names. The lab (`tests/docker/compose.yml`) runs each service with 1 CPU, 256 MiB, 128 pids, a
read-only root fs, `/tmp` as tmpfs, all capabilities dropped, and a `wget .../readyz` healthcheck. The Java
images have to run under those same limits.

## Decision

1. **Layout.** Maven multi-module build under `java/` (parent `dev.fleetrelay:fleetrelay-parent`, Spring Boot
   4.0.10 parent, Maven Wrapper pinned to 3.9.16). Modules: `fleetrelay-contract` (Java generated from the
   unchanged proto by `io.github.ascopes:protobuf-maven-plugin` 5.1.12 with `protoc-gen-grpc-java`, plus the
   WebSocket envelope record), `fleetrelay-core`, `fleetrelay-store`, `control-api`, `dispatcher`,
   `stream-gateway`, `device-sim`, `loadgen`, `wsprobe`, `benchmarks` (JMH 1.37), `jcstress-tests` (jcstress
   0.16), `fleetrelay-config` (Go environment parsing, no Spring) and `fleetrelay-test-support`.
   `java/spike` is only built with `-Pspike`. One image recipe covers every service:
   `deploy/docker/java-service.Dockerfile` (`--build-arg SERVICE=<service>`, one of the five modules with a final
   stage: control-api, dispatcher, stream-gateway, device-sim, spike; P3-19).
   `python3 scripts/build-docker-lab.py --image-set java` builds `fleetrelay-java-<service>:candidate`
   from that recipe for every lab service. The default `--image-set` stays `go`.
2. **Persistence: Spring `JdbcClient` with hand-written SQL on HikariCP, not JPA.** The store relies on
   `SELECT … FOR UPDATE`, conditional UPDATEs and session-level advisory locks, and each of these has to stay
   visible and match `postgres/store.go` statement by statement. The leader-election advisory lock uses its
   own connection outside the Hikari pool. Inside the pool, `maxLifetime` would retire the connection and the
   session lock would be released without anyone noticing. A follow-up ADR covers this.
3. **Redis: Lettuce Streams API directly** (`XREADGROUP`, `XAUTOCLAIM`, `XACK`; version managed by Boot,
   6.8.2). Calling Lettuce directly lets every command and its arguments be compared one-to-one with the Go
   code. Spring Data Redis abstractions are not used for Streams.

   One shared Lettuce connection is the wrong topology. `XREADGROUP … BLOCK 2000` occupies the connection:
   other commands on it waited up to 2028 ms, against 0.8 ms when the connection was free, and the alive
   key's remaining TTL can fall to about 990 ms while its refresh sits behind that block. Nested `MULTI`
   on a connection that is already in a transaction errors. An alive-key expiry does not by itself stop
   the gateway: the refresh script sets the key again when it is missing.

   Phase 2 uses three connections. A dedicated consumer connection, with a command timeout longer than the
   2 s block, runs `XREADGROUP` and `XAUTOCLAIM`. One shared connection runs Lua, `SET`, `XADD` and `PING`.
   `MULTI`/`EXEC` (the gateway's XACK+XDEL) uses a dedicated locked connection or a pool, not the Lua
   connection.
   Phase 2 built this split in stream-gateway, with a dedicated locked transactions connection; dispatcher and
   control-api each use one shared connection (Phase 2 decisions, b).
4. **gRPC: Spring gRPC 1.0.3 server starter (Netty transport) with grpc-java 1.86.0 and protobuf-java/protoc
   4.33.4.** The spike showed the starter works with Boot 4.0.10:
   - it registered `fleetrelay.v1.DeviceRelayService` (plus gRPC health and reflection), bound the configured
     port, and served 200 concurrent bidi streams for 180 s with 0 errors in each of the three runs below;
   - a `ServerBuilderCustomizer` bean sets a virtual-thread-per-task executor, and every server handler call
     ran on a virtual thread (`frames_handled_on_virtual_thread == frames_in`, e.g. 360,504/360,504 in
     `c-tuned`).

   We override Spring gRPC's BOM, which pins grpc 1.77.1. That version's `grpc-netty` is built against Netty
   4.1.127, but Boot 4.0.10 manages Netty 4.2.20. grpc 1.86.0 is built against Netty 4.2.17, the same line
   as Boot, so we import `grpc-bom` 1.86.0 before `spring-grpc-dependencies`. protobuf 4.33.4 is the version
   Spring gRPC 1.0.3 is tested with. protoc and protobuf-java always use the same version.

   One pitfall: setting `spring.grpc.server.address` makes Spring gRPC ignore `spring.grpc.server.port`, so
   only the port is set.

   The fallback named in the plan was a grpc-java `NettyServerBuilder` wrapped in a `SmartLifecycle` bean. It
   was not needed. If a later Spring gRPC/Boot combination breaks, it can be dropped in without touching
   service code.
5. **Virtual threads.** `spring.threads.virtual.enabled=true` (Tomcat request handling runs on virtual
   threads; the spike's `/spike/stats` handler reported `http_handler_virtual: true`). gRPC handlers use a
   virtual-thread executor, as above. Blocking JDBC/HTTP calls are written in plain blocking style. Phase 5
   compares against platform threads.
6. **Java 25, not 21.**
   - JEP 491 (JDK 24): virtual threads no longer pin their carrier inside `synchronized`. The gRPC
     `StreamObserver` is not thread-safe and the obvious guard is `synchronized`. The spike takes that
     lock around every outbound frame, but the lock is uncontended and nothing parks inside it, so these
     runs show nothing about pinning.
   - Generational ZGC is mature, and the AOT cache (JEPs 483/514/515) is available for startup work.
   - Boot 4 supports Java 25 as an LTS.
   - Phase 5 runs a Java 21 pinning comparison (eclipse-temurin:21) to measure whether the fix matters here.
7. **JVM flags for a 256 MiB / 1 CPU container** (image default `JAVA_TOOL_OPTIONS`, can be overridden per
   service):

   ```
   -XX:MaxRAMPercentage=50 -XX:InitialRAMPercentage=25 -Xss512k -XX:MaxDirectMemorySize=32m
   -XX:ReservedCodeCacheSize=48m -XX:MaxMetaspaceSize=128m -XX:+ExitOnOutOfMemoryError
   -XX:ErrorFile=/tmp/hs_err_pid%p.log -Djava.io.tmpdir=/tmp
   ```
   Phase 5 changed these defaults. The current values are in [ADR-022](022-java-jvm-defaults.md).
   The entrypoint adds `--enable-native-access=ALL-UNNAMED` and `-Djava.library.path=/app/native`. The image
   unpacks Netty's epoll `.so` into `/app/native` at build time. `JAVA_TOOL_OPTIONS` does not select a
   collector and does not set `io.netty.native.workdir`.

   Why these flags:
   - A 128 MiB heap cap (50 %) leaves about 128 MiB for metaspace (~45 MiB used), code cache (~13 MiB), thread
     stacks and Netty direct buffers.
   - `MaxDirectMemorySize=32m` gives Netty a fixed direct-memory budget instead of one equal to the heap cap
     (122–186 MiB in runs A/B).
   - No garbage-collector selector is baked in. At 1 CPU the JVM's ergonomics select Serial. `JDK_JAVA_OPTIONS`
     is the only place to set another collector (for example `-XX:+UseG1GC`). The `java` launcher does not
     expand `@argfiles` in `JDK_JAVA_OPTIONS`. A selector in both variables aborts the process with
     "Multiple garbage collectors selected". Replacing `JAVA_TOOL_OPTIONS` drops every cap above.
   - `ExitOnOutOfMemoryError` turns a heap OOM into a restart rather than a half-working process.
   - The lab mounts `/tmp` `noexec`. Unpacking epoll there, including with `-Dio.netty.native.workdir=/tmp`,
     leaves the server on NIO. Loading the library from `/app/native` is what makes epoll work under that
     mount. `--enable-native-access` allows `System.loadLibrary`; it does not itself select the transport.

## Phase 2 decisions (2026-11-28)

Decisions made while porting the four services in packages P2-1 to P2-11. The record for each is its package
document, `docs/java-port/phase2/P2-<n>.md`; line numbers below refer to those files. P2-10, the integration
package, has no package document; its record is the phase-2 verify run in `docs/evidence/2026-11-28-phase2-verify/`.
Some archived phase-2 files (raw evidence and pinned or checked files such as `P2-15.md`) still name commits by the
ids they had before the branch's first publication; [commit-ids.md](../java-port/commit-ids.md) maps each of those
ids to its published id. Contracts are unchanged. Java-vs-Go differences are listed in each package's Deviations
table, not here.

### a. gRPC integration

stream-gateway serves `Connect` through the Spring gRPC 1.0.3 server starter on grpc-java 1.86.0 (versions as in
decision 4). `grpc-netty` is a compile-scope dependency, because the starter treats `NettyServerBuilder` as optional
and the repackaged jar does not listen without it. Handler calls run on a `grpc-vt-` virtual-thread-per-task
executor set by a `ServerBuilderCustomizer`; reflection and the gRPC health service are off,
`shutdown-grace-period=-1s` waits until handlers return, keep-alive stays at the starter default (2 h), and no RPC
deadline is set. The only deadlines derived from the stream `Ctx` are the ACK and `/dispatched` POSTs, which run on
`streamCtx.withTimeout(3 s)`, so a client cancel aborts them.

`ConnectService.send` is the one gate for ServerHello, ServerHeartbeat and commands. It parks 50 ms at a time
until `isReady`, reads the cancel flag again after `beforeOnNext`, `afterOnNext` and `afterDispatched`, never treats
the return of `onNext` as delivery, and holds `synchronized` only around `isReady` and `onNext`. The queue in front
of it is the `DeviceConnection` command buffer (default 16, P2-5.md:51). The cancel flag is set first by an
`io.grpc.Context` listener (run with `Runnable::run`), which also cancels the stream `Ctx` and unparks the sender.
`setOnCancelHandler` is only a late second setter, because grpc-java 1.86.0 runs it on the serializing call
executor behind a blocking `onMessage`.

device-sim is a plain grpc-java client, not Spring gRPC: `ManagedChannelBuilder.forTarget(addr).usePlaintext()`
over grpc-netty, one channel per reconnect attempt, `shutdownNow()` when the attempt ends, no call deadline and no
keep-alive. `RelayStream` gives the bidi call Go's blocking Send/Recv shape: sends and
`cancel("context canceled", null)` share one lock, and a send after the server ended the call fails as Go's
`SendMsg` does. It calls `onNext` without waiting for `isReady`; P2-8.md does not discuss client flow control. In
the image Netty loads epoll from `/app/native` (decision 7). P2-8.md:18 records the executable epoll mapping for
device-sim. stream-gateway's pom declares no epoll classifier (changed in phase 3, see below), but its jar carries
`netty-transport-native-epoll` linux-x86_64 transitively, and its `service-image-check` pass (P2-6.md:19) requires an
executable epoll mapping (`check_epoll` in `java/scripts/image-check`).

Why: decision 4's starter is kept, and Go's `grpc.NewServer()` exposes only `fleetrelay.v1.DeviceRelayService`, so
reflection and health are off (P2-6 design, Key Decision 1; P2-6.md does not record it). The send gate exists
because a returning `onNext` says nothing about delivery (Porting risks); the mutation that left only the cancel
handler failed `DeliveryAckOrderingIT.cancelWhileExecutorBusy` (cancel not observed within 1 s).

Code: `java/pom.xml` (`grpc-bom` 1.86.0 before `spring-grpc-dependencies` 1.0.3, protobuf 4.33.4),
`java/stream-gateway/pom.xml`, `java/stream-gateway/src/main/resources/application.properties`,
`java/stream-gateway/src/main/java/dev/fleetrelay/gateway/GatewayGrpcConfig.java`,
`java/stream-gateway/src/main/java/dev/fleetrelay/gateway/connect/ConnectService.java`,
`java/stream-gateway/src/main/java/dev/fleetrelay/gateway/connect/ControlClient.java`,
`java/device-sim/pom.xml`, `java/device-sim/src/main/java/dev/fleetrelay/devicesim/Simulator.java`,
`java/device-sim/src/main/java/dev/fleetrelay/devicesim/RelayStream.java`. Tests: `DeliveryAckOrderingIT`
(`notReadyCancelScripted`, `notReadyCancelInProcess`, `cancelBeforeOnNext`, `cancelWhileExecutorBusy`,
`cancelAfterOnNextSkipsDispatched`, `cancelAfterDispatchedSkipsAck`), `ConnectStateMachineIT`,
`SimulatorProtocolIT`.

Record: P2-6.md:46-52, :60, :97-100, :108, :113, :125, :127; P2-8.md:18, :37, :50, :71-76.

### b. Lettuce topology

Decision 3's three-connection split is the stream-gateway topology. Each service has its own; all use Lettuce
6.8.2 with `DisconnectedBehavior.REJECT_COMMANDS`, and none uses Spring Data Redis. device-sim uses no Redis.

- stream-gateway (`GatewayRedis`): two clients, three connections. The consumer client (5 s command timeout, longer
  than `BLOCK 2000`) runs `XGROUP CREATE` at start-up, then only `XREADGROUP` and `XAUTOCLAIM`. The shared connection (3 s) runs Lua, `SET`, `XADD`,
  `PING` and the 1 s alive refresh. A transactions connection from the shared client runs `MULTI` / `XACK` /
  `XDEL` / `EXEC` under `txLock`; a failed sequence sends `DISCARD`, then closes and reopens only that connection,
  and the id stays in the PEL. `autoReconnect` is on, ping-before-activate is on, and there is no command retry
  (`replayFilter(command -> false)` is Lettuce's default and does not turn replay off; accepted deviation A4 of the P2-6 amendments). After
  a non-timeout `XREADGROUP` error the loop backs off 100 ms, doubling to 1 s.
- dispatcher (`LettuceRedisOps`): one shared connection, states IDLE/CONNECTING/OPEN/CLOSED under a
  `ReentrantLock`. The dial runs outside the lock, and a caller that arrives during a dial fails at once
  (`redis: connection is connecting`). `autoReconnect(false)`, ping-before-activate off, 2 s connect and command
  timeouts. A closed connection is closed before the next dial; a `RedisConnectionException` drops it; a command
  timeout, a cancel or `WRONGTYPE` keeps it, so a late reply is read on the same socket. No blocking stream reads
  and no `MULTI`.
- control-api (`RedisPresence`): one lazily dialled shared connection for `GET` and `PING` only; concurrent callers
  share one in-flight `connectAsync` installed as a placeholder with `compareAndSet`. 5 s connect and command
  timeouts (go-redis v9.22 `ReadTimeout`), `autoReconnect(true)` with a 500 ms reconnect delay, ping-before-activate
  off. go-redis v9.22's dial retries, command retries and `PoolSize` dial-error circuit are reproduced in this
  class, not by Lettuce. A `REDIS_ADDR` starting with `/` is a unix socket.

Why: the gateway is the only service with a blocking stream read and a transaction, which is the case decision 3
measured (F23); `GatewayLivenessIT` asserts the production split at or above 1500 ms (P2-6.md:124). The dispatcher's
single connection is accepted deviation A4 of the P2-4 amendments (not the go-redis pool); auto-reconnect off plus close-before-dial keep the
`CLIENT LIST` count at most 1 (F07, `RedisReconnectIT`). Follow-up FU-3 (the `/` unix-socket rule in stream-gateway
and dispatcher, P2-3.md:189) is open: neither `GatewayRedis` nor `LettuceRedisOps` has it (changed in phase 3, see
below).

Code: `java/stream-gateway/src/main/java/dev/fleetrelay/gateway/redis/GatewayRedis.java`,
`java/stream-gateway/src/main/java/dev/fleetrelay/gateway/delivery/DeliveryLoop.java`,
`java/dispatcher/src/main/java/dev/fleetrelay/dispatcher/LettuceRedisOps.java`,
`java/control-api/src/main/java/dev/fleetrelay/controlapi/RedisPresence.java`.

Record: P2-6.md:46, :89, :92, :112, :124; P2-4.md:47, :57, :67; P2-3.md:133, :163-165, :189.

### c. Ctx, cancellation and interrupts

`dev.fleetrelay.runtime.Ctx` (module `fleetrelay-runtime`, no Spring) is the one port of Go `context`; no service
defines its own. Children come from `withCancel`, `withTimeout` and `withDeadline` (earliest deadline wins), `err()`
is `Ctx.CANCELED` (`context canceled`) or `Ctx.DEADLINE_EXCEEDED` (`context deadline exceeded`), the first cause
wins, and deadlines and tickers run on an injectable `GoClock`. `Ctx.call` runs a task on a fresh `ctx-call`
virtual thread, joins it, and interrupts it when the context ends. The task does not see the caller's plain
`ThreadLocal` values; `InheritableThreadLocal` values are copied in, because `Thread.ofVirtual()` inherits them by
default. Where it is used differs per service:

- dispatcher: every blocking store and Redis call of the outbox, retry and leadership arms goes through
  `ctx.call` (`Outbox`, `DispatcherLoop`). In a blocked JDBC data operation, the store translates an interrupt
  to `OperationCancelledException`. If the context deadline triggered it, the caller of `Ctx.call` receives
  `DeadlineExceededException` with that store failure as its cause; explicit context cancellation gives
  `CanceledException`. An interrupt during pgjdbc socket I/O closes the socket. Hikari evicts broken pooled
  data connections. Leadership owns a separate `DriverManager` connection: a failed check marks leadership
  lost, and `DispatcherLeadership.close()` aborts the dedicated connection after attempting unlock when no
  check is in progress. An interrupted Redis call does not lose its connection: `LettuceRedisOps` waits on the Lettuce
  future, cancels it, throws `redis: command canceled` and keeps the connection (a late reply is read on the same
  socket); only a `RedisConnectionException` drops it. There is no Redis pool.
- stream-gateway: every control-api HTTP call (`ControlClient`, including the delivery loop's command read) runs
  under `ctx.call`; the `/dispatched` and ACK POSTs use `streamCtx.withTimeout(3 s)`. Redis commands (`GatewayRedis`) run on the calling thread through Lettuce's
  synchronous API with no `Ctx`; nothing cancels them, and they are bounded by the Lettuce command timeouts (3 s
  shared, 5 s consumer) and fail at once while disconnected (`REJECT_COMMANDS`). (The `/readyz` `PING` changed in
  phase 3, see below.)
- control-api: no `Ctx` in main code. The bounds below interrupt the request thread or the readiness worker
  directly.

A platform thread blocked in a lock wait does not see an interrupt; the store's javadoc calls that path
unsupported (changed in phase 3, see below).

Bounds stay in service code: dispatcher 15 s batch child of the group context per outbox or retry arm, 2 s per
item, 1 s defer, 2 s leadership check every 1 s, 1 s metrics stats; gateway 3 s ACK and `/dispatched`; HTTP
shutdown 3 s (dispatcher) and 5 s (gateway). control-api has no request context: a disconnect does not cancel a
store call (D-3). `/readyz` waits at most 5 s (`READY_BOUND`) for one virtual worker and interrupts only that
worker. Store-backed routes run under `STORE_BOUND` = 35 s, which interrupts only the request thread, again every
second until disarmed, and is disarmed with the flag cleared before any byte is written; pgjdbc `loginTimeout=10`
with `PgConnectExecutor` bounds each login (moved into `fleetrelay-store`, with store-level bounds, in phase 3, see
below). The WebSocket writer is never interrupted and clears the interrupt flag before every send and close, because
an interrupt that reaches Tomcat's blocking semaphore becomes a 1001 close.

Shutdown order: `GoSignal.notifyContext(Ctx.background())` is installed first and its handler only cancels.
dispatcher runs the HTTP shutdown, then `WorkerGroup.shutdown` (cancel, interrupt, join with no timeout, release:
Redis close, then leadership close), then closes the store. stream-gateway calls `context.close()`
(`GatewayShutdown`: compare-and-delete the alive key, stop Tomcat within 5 s, then gRPC with the negative grace),
`handle.stop()`, `System.exit(0)`. device-sim returns from the reconnect loop, closes the journal state, stops the
handle and exits through `System.exit(run(...))`. control-api installs no handler, so SIGTERM ends the JVM with 143.

Why: JDBC and Lettuce take no Go context, so a cancel is an interrupt of the thread doing the call (P2-2.md:15).
Tomcat does not cancel a request when the client goes away, so control-api's 5 s and 35 s bounds stand in for Go's
request context (AM3, AM16) until FU-4 adds a socket bound or keepalive to the store's pool (FU-4 landed in phase 3,
see below).

Code: `java/fleetrelay-runtime/src/main/java/dev/fleetrelay/runtime/Ctx.java`, `WorkerGroup.java`, `GoSignal.java`,
`GoClock.java` (same directory),
`java/fleetrelay-store/src/main/java/dev/fleetrelay/store/OperationCancelledException.java`,
`java/dispatcher/src/main/java/dev/fleetrelay/dispatcher/DispatcherLoop.java`,
`java/dispatcher/src/main/java/dev/fleetrelay/dispatcher/Outbox.java`,
`java/control-api/src/main/java/dev/fleetrelay/controlapi/ControlRouter.java`,
`java/control-api/src/main/java/dev/fleetrelay/controlapi/PgConnectExecutor.java` (since phase 3
`java/fleetrelay-store/src/main/java/dev/fleetrelay/store/PgConnectExecutor.java`),
`java/stream-gateway/src/main/java/dev/fleetrelay/gateway/GatewayApplication.java`,
`java/stream-gateway/src/main/java/dev/fleetrelay/gateway/GatewayShutdown.java`,
`java/stream-gateway/src/main/java/dev/fleetrelay/gateway/ws/SessionWriter.java`,
`java/device-sim/src/main/java/dev/fleetrelay/devicesim/DeviceSimApplication.java`. Tests: `CtxTest`, `CtxCallTest`,
`CtxCancelRaceStress`, `WorkerGroupShutdownRaceStress`, `StoreBoundTest`, `ReadyTimeoutTest`,
`TomcatCloseProbeIT.g7_interruptBeforeABlockingSendGives1001`.

Record: P2-2.md:13-19, :32-47, :63-65; P2-3.md:99, :125, :164-165; P2-4.md:41-45, :66; P2-6.md:44, :101;
P2-7.md:85-87; P2-8.md:37, :50.

### d. Journal owner lock (device-sim)

The single-owner lock is `open(path + ".lock", O_RDWR|O_CREAT|O_CLOEXEC, 0600)`, then `flock(LOCK_EX|LOCK_NB)`, both
through `java.lang.foreign` (`PosixIo`; errno from `Linker.Option.captureCallState("errno")`). A held lock fails
with `journal already owned: resource temporarily unavailable`, ERROR `open execution journal`, exit 1.
`FileChannel.tryLock` is not used: it is an fcntl lock, and on Linux it does not exclude a Go `flock` owner. No
shutdown hook releases the lock; the descriptor stays open until `DeviceState.close()` or process exit, when the
kernel drops the flock as it does after Go's `os.Exit`, and the lock file stays on disk (`/tmp/journal.json.lock`
in `service-image-check`). `ProcessEnv` reads `DEVICE_JOURNAL_PATH` from `/proc/self/environ` and fails closed when
the path cannot be used byte for byte, and any `os.arch` other than `amd64` with a journal path fails closed before
the first native call (the flag values are x86-64 Linux constants); memory-only mode makes no native call. The jar
manifest carries `Enable-Native-Access: ALL-UNNAMED`.

Why: a shutdown hook runs while other threads may still persist, and releasing the flock then would let a new owner
load a stale snapshot. The byte-path check keeps Java from locking a different file than a Go owner would.
`OwnerLockInteropTest` shows a Go holder excludes the Java simulator and a Java holder excludes Go
`openDeviceState` and a second Java process. Exclusion is shown on local filesystems only; NFS `flock` semantics
differ (residual risk).

Code: `java/device-sim/src/main/java/dev/fleetrelay/devicesim/PosixIo.java`, `DeviceState.java`, `ProcessEnv.java`,
`DeviceSimApplication.java` (same directory), `java/device-sim/pom.xml`. Tests: `OwnerLockInteropTest`
(`goHolderMakesJavaSimulatorExitOne`, `javaHolderExcludesGoAndASecondJavaProcess`,
`runningJavaSimulatorHoldsTheLockUntilItDies`), `JournalTest.rejectsCorruptionWrongDeviceAndConcurrentOwner`,
`PosixIoTest`.

Record: P2-8.md:18, :37, :39, :43, :77-78, :177.

### Other

- **Modules.** Phase 2 added `fleetrelay-runtime` (P2-2: `Ctx`, `WorkerGroup`, `GoSignal`, `GoTicker`, `GoSelect`,
  `GoMux`, `GoMuxFilter`; production code needs only the JDK and the servlet API (changed in phase 3, see below)),
  `fleetrelay-relay` (P2-5: port of `internal/relay`, compile dependency on `fleetrelay-contract` only) and
  `fleetrelay-it` (P2-10: Failsafe class `dev.fleetrelay.it.RealServicesDeliverCommandToSimulatorIT`, method
  `realServicesDeliverCommandToSimulator`, parameterized `[java]` with the four Java boot jars and `[go]` with the
  four Go services built with `go build -race`, as `scripts/test-integration.sh` builds them; it ports
  `TestRealServicesDeliverCommandToSimulator`). Decision 1's list does not name them; `java/pom.xml` does. Each
  service has one `spring-boot:repackage` execution and `finalName` is the artifact id, so the jar is
  `java/<svc>/target/<svc>.jar` (P2-1.md:51). P2-10 changes no service code; its one recorded deviation is
  `it-no-jvm-race-detector` (the JVM has no race detector, `docs/java-port/contract-inventory.md` §16).
- **HTTP.** Tomcat 11.0.27 stays the container for every Java HTTP service (AM5, owner decision, Option A). Requests
  Tomcat handles before any filter differently from Go (it rejects them, rewrites them or serves them) are recorded
  deviations (P2-2.md:83, 130 rows; P2-3 D-9 to D-19 and D-24 to D-28). `GoMuxFilter` is registered first
  (`Ordered.HIGHEST_PRECEDENCE`; changed in phase 3 for dispatcher and stream-gateway, see below) and answers unknown
  paths and wrong methods with Go's mux replies, so Spring error JSON never does. control-api wraps it in
  `ControlFilter` and sets the AM7/AM11 connector values (`ContainerDefaultsTest`); its header limit is 64 KiB, not Go's
  1 MiB + 4 KiB, because Tomcat allocates the limit per processor while a request head is incomplete, and sibling
  services must not copy a large limit. The dispatcher starts `TomcatServletWebServerFactory` directly, without a Spring
  context, and sets a virtual-thread-per-task executor on the connector, so decision 5's property has no effect there.
  stream-gateway turns the `Keep-Alive` response header off connector-wide. Deployment rule: Java services are addressed
  by RFC 1123 host names, because Tomcat rejects `Host: control_api:8080` (D-24). Record: P2-2.md:21, :79-105, :152;
  P2-3.md:63, :97-98, :120, :153-157, :182; P2-4.md:49; P2-7.md:95.
- **JSON readers.** Since P2-11 every `GoJson` reader (`mapper()`, `restReader()`, `strictReader()`) passes its
  input through `GoInput` inside the parser factory before Jackson runs: Go's scanner checks the first value and
  gives Go's error texts, each ill-formed UTF-8 byte becomes U+FFFD, unpaired surrogate escapes become U+FFFD, and
  `CHARSET_DETECTION` is off. `RawJson` refuses a raw value that spans a replaced byte (B7). On top of that,
  control-api's `GoDecode` rejects non-UTF-8 values (D-20) and matches names with `Locale.ROOT` (changed in phase 3,
  see below), device-sim's journal load has its own byte gate and `strictReader().with(Locale.ROOT)`, the gateway's
  WebSocket inbound path uses codecs without Jackson (`GoScanner`, `EnvelopeDecoder`, `GoBody`), and wsprobe uses
  neither Jackson nor `GoJson`. Code: `java/fleetrelay-core/src/main/java/dev/fleetrelay/core/json/GoJson.java`,
  `GoInput.java`, `RawJson.java`. Record: P2-11.md:29-39, :102; P2-3.md:69; P2-7.md:59; P2-8.md:44.
- **Signals and exit codes.** dispatcher, stream-gateway and device-sim install `GoSignal.notifyContext`
  (`sun.misc.Signal`) and exit 0 on SIGTERM and SIGINT. Only one handle may be active per process, and an inherited
  `SIG_IGN` leaves the handler unset, so Java services must not be started with INT or TERM ignored. control-api,
  stream-gateway and device-sim call `setRegisterShutdownHook(false)`; the dispatcher never runs a Spring context.
  control-api installs no handler (SIGTERM 143) and ends a startup failure with `Runtime.halt(1)`. Exit 2 is kept
  where Go exits 2 or panics: dispatcher without `DATABASE_URL` or after a worker `Throwable`, and stream-gateway
  when the gRPC port cannot be bound. P2-2's generic table (P2-2.md:25-30) maps a Go panic to 1; the service
  packages follow Go's 2. An occupied gateway `HTTP_ADDR` exits 1 (A5.5). device-sim exits 86 after a persist
  under `SIM_EXIT_AFTER_PERSIST` and resets SIGHUP to `SIG_DFL`. Record: P2-2.md:25-57; P2-3.md:102, :164;
  P2-4.md:43, :58; P2-6.md:44, :93-94; P2-8.md:37, :50.
- **Logging.** Not unified. control-api and device-sim each have a package-local `Slog` that writes Go
  `slog.NewJSONHandler` lines on stdout; library logging goes to stderr at WARN (control-api `logback.xml`) or is
  off (device-sim `logback.xml`). dispatcher's `logback.xml` writes `time`/`level`/`msg` lines to stdout without
  attributes, and stream-gateway has no `logback.xml` (both changed in phase 3, see below); P2-4.md and P2-6.md record
  no logging decision. Record: P2-3.md:71, :155; P2-8.md:37.

## Phase 3 decisions (2026-12-03)

Phase 3 drove the Go and Java services with the same external tests and closed the phase-2 follow-ups FU-1 to FU-4. Each
decision below has its own package document in `docs/java-port/phase3/`, with the measurements and tests behind it; the
[verification report](../java-port/phase3/verification-report.md) collects the results, and inventory §16 lists the
deviations that remain. Statements in the phase-2 section marked "changed in phase 3" are superseded by this section.

### a. Store-level half-open and login bounds (P3-3)

JDBC has no context deadline, so the store bounds every call itself, for control-api and the dispatcher, reads and
writes, plain and TLS: `PgBounds.DEFAULT` is a 35 s call bound (a watchdog closes the call's plain TCP socket, the one
under TLS, then aborts the connection, and Hikari evicts it), a 35 s read floor, a login bound of min(10 s,
`connect_timeout`) applied through `PgLogin` to pooled and leadership connections alike, and a 2 s leader read bound.
The store's own socket factory records the transport socket of every pooled connection; a user-selected factory is
wrapped. The half-open path is half-open, not a lock wait: a platform thread blocked in a socket read or write does not
see an interrupt, so the store's bounds end it (`OperationCancelledException` javadoc). `PgConnectExecutor` moved from
control-api into `fleetrelay-store`, and AM17's local login executor is retired. control-api keeps its per-request
`STORE_BOUND` (D-30, AM16) as the outer bound, so a hung store-backed request still gets its 500 at 35 s from the start
of the handler; removing it and measuring the cost is a phase-4 follow-up. The aborted backend gets no cancel request.
Record: [P3-3](../java-port/phase3/P3-3.md); evidence
[`docs/evidence/2026-12-02-phase3-pg-half-open/`](../evidence/2026-12-02-phase3-pg-half-open/README.md).

### b. pgx DSN resolution (P3-2)

`PgUrl` resolves `DATABASE_URL` the way pgx v5's `ParseConfig` and pgxpool do: the URL and keyword/value forms, the
`PG*` variables, pgconn's defaults (port, user, the default host candidates; an empty `sslmode` is treated as `prefer`),
`pool_*` keys mapped to Hikari, the three pgx keys, runtime parameters, and TLS settings. A setting the JDBC driver
cannot express makes startup fail closed with a message that names the setting (P3-2-D1 to P3-2-D24 in inventory §16).
Apart from P3-2-D21 (a `jdbc:postgresql:` URL, which Java passes to the driver and pgx rejects) and the TLS library's
host-name check (`verify-full-common-name`: in `verify-full` the driver accepts a host name found only in the
certificate's common name, which Go refuses; open, see the phase-3 verification report), no connection string makes Java
connect where pgx would not. A golden generated from pgx (`pgurl.txt`, 212 rows) is compared row by row. D-22 (FU-1) is
closed. Record: [P3-2](../java-port/phase3/P3-2.md).

### c. Unix-socket Redis (P3-5)

A `REDIS_ADDR` that starts with `/` is a unix socket path in all three services, as go-redis selects it:
`GatewayRedis.uri` and `LettuceRedisOps.uri` build a Lettuce socket URI with the TCP timeouts, and the stream-gateway
pom now declares `netty-transport-native-epoll` for the `linux-x86_64` and `linux-aarch_64` classifiers the socket
needs. FU-3 is closed. Record: [P3-5](../java-port/phase3/P3-5.md).

### d. REST decoding rules (P3-4)

control-api's request bodies are decoded by fleetrelay-core's `GoJson.restReader()` with `encoding/json`'s rules:
`GoNames` matches a member name exactly first and then under Go's `foldName` (ASCII, U+017F as `S`, U+212A as `K`; no
`Locale`), in all three readers and for records; a repeated key decodes into the existing value for struct and
`[]string` members (`GoStringSlice` keeps Go's backing-array reuse) and the last scalar wins; ill-formed UTF-8 becomes
one U+FFFD per byte in strings and an unknown name in keys; numbers may be as long as the 1 MiB body
(`GoJson.MAX_NUMBER_LENGTH`, on every reader of the command payload; the journal keeps 10 000 digits). control-api's
`FoldHandler`, its `Locale.ROOT` reader and the strict UTF-8 rejection of D-20 are deleted. A `payload` that holds
ill-formed UTF-8 stays a recorded, fail-closed difference (`rest-raw-invalid-utf8`): `RawJson` holds the payload as a
`String`. D-20 and D-21 (FU-2) are closed. Record: [P3-4](../java-port/phase3/P3-4.md). The gateway's command-status
lookup reads the whole reply through the console decoder ([P3-13](../java-port/phase3/P3-13.md)), and the delivery
payload becomes a protobuf `Struct` through `GoPayloadStruct`, with `strconv`'s number rules and an explicit stack
([P3-5](../java-port/phase3/P3-5.md)).

### e. HTTP server settings shared by the dispatcher and the stream-gateway (P3-10)

`fleetrelay-runtime` holds what control-api already did on its connector, for the other two Tomcat-based services:
`GoTomcatDefaults.customize(Connector)` (no `Keep-Alive` field, no request cap, no connection or keep-alive timeout, no
connection cap, no header-count cap, a 64 KiB head limit (AM11), the relaxed target characters, encoded `/` and `\`
passthrough, `continueResponseTiming` `onRead`, a 4092-byte chunk-extension limit), `GoTomcatDefaults.quietErrorPage`,
and the `GoServerRules` filter (Go's unread-body and `Expect` closes, `Content-Length` for a finished body of at most
2048 bytes, async replies settled on flush or `complete()`). `tomcat-embed-core` is a provided dependency of the runtime
for these classes. In the dispatcher and the gateway `GoServerRules` sits ahead of `GoMuxFilter`; control-api is not
changed. Both services keep their own log lines on stdout and send framework loggers to stderr at WARN (dispatcher
`logback.xml`, gateway `logback-spring.xml`), as control-api does. The head limit, the 503 close and D-10 remain as
recorded deviations. Independently of P3-10, AM14 d applies D-24's `_` Host case to every Tomcat-based Java service
(inventory §16, D-24). Record: [P3-10](../java-port/phase3/P3-10.md); evidence
[`docs/evidence/2026-12-03-phase3-http-defaults/`](../evidence/2026-12-03-phase3-http-defaults/README.md).

### Other

- **Readiness cancellation.** The gateway's `/readyz` binds its Redis PING wait and its control-api GET to the request
  through `CloseWatch` (shared with the dispatcher), so an abandoned probe releases its thread; no timeout is added.
  Record: [P3-5](../java-port/phase3/P3-5.md).
- **Java images.** The build stage installs `unzip` so that, with an empty Maven cache, the Maven wrapper downloads the
  `.zip` distribution and its checksum (`distributionSha256Sum`, unchanged) applies; only the device-sim image has a
  healthcheck, which passes after the simulator's first accepted session, because the frozen lab expects devices
  registered when `compose up --wait` returns (`device-sim-image-healthcheck`). Record:
  [P3-19](../java-port/phase3/P3-19.md); evidence
  [`docs/evidence/2026-12-03-phase3-java-image-readiness/`](../evidence/2026-12-03-phase3-java-image-readiness/README.md).
- **Phase-3 harness.** `java/scripts/lab-run`, `lab-failover`, `console-e2e` and `evidence-complete` run the frozen
  Docker lab, the mixed-gateway failover check and the console e2e against any mix of Go and Java images, record each
  attempt with a code fingerprint in a ledger, and check that every counted attempt is published. Record:
  [P3-1](../java-port/phase3/P3-1.md), [P3-15](../java-port/phase3/P3-15.md), [P3-17](../java-port/phase3/P3-17.md).
- **PostgreSQL restart under load.** control-api turns off the JDK's cache of failed name lookups as the first
  statement of `main` (`GoDns.noNegativeCache()`), so a container name that is briefly unresolvable while PostgreSQL
  restarts resolves again on the next dial, as Go's resolver does; the dispatcher, the stream-gateway and the device
  simulator keep the JDK default. The store's pool is `PostgresStore.WakingPool`: a borrow that finds no idle
  connection while Hikari's connection creator sleeps in its backoff after a failed dial wakes that creator, so once
  PostgreSQL is back the pool dials at once, as pgx dials for each acquire; no timeout, bound or pool setting changes,
  and no §16 row changes. Record: [P3-20](../java-port/phase3/P3-20.md); evidence
  [`docs/evidence/2026-12-03-phase3-pg-restart/`](../evidence/2026-12-03-phase3-pg-restart/README.md).
- **Verification runs.** P3-6 (lab reliability with Java images and the Go/Java cross matrix), P3-7 (mixed gateways with
  failover) and P3-8 (console e2e) ran the unchanged Go lab script (`scripts/verify-docker-lab.py`) and e2e topology
  through the phase-3 harness (`lab-run`, the failover check `lab-failover`, `console-e2e`): P3-6 with Java and mixed Go
  and Java image sets, P3-7 with one Go and one Java gateway, P3-8 with the Go and then the Java services. They made no
  design decision: they found no client-observable difference and changed no code. Every counted run carries one code
  fingerprint, that of the final phase-3 tree. Records: [P3-6](../java-port/phase3/P3-6.md),
  [P3-7](../java-port/phase3/P3-7.md), [P3-8](../java-port/phase3/P3-8.md); summary: [phase-3 verification
  report](../java-port/phase3/verification-report.md).

## Evidence (spike)

Raw output is in `docs/evidence/2026-11-25-java-spike/<run>/`: `run.txt`, `client.log`, `container.log` and
`host-state.txt` per run, plus `docker-build.log`.
- Harness: `java/scripts/spike-measure`, image `fleetrelay-java-spike:dev`
  (sha256:bdd961d9…, built from `deploy/docker/java-service.Dockerfile` with `SERVICE=spike MAVEN_ARGS=-Pspike`).
- Repo HEAD: 9c97fa07717909b787ede5d8c3a3185b4d941d3c, plus the uncommitted `java/` tree.
- Container flags: `--cpus 1 --memory 256m --pids-limit 128 --read-only --tmpfs /tmp --cap-drop ALL
  --security-opt no-new-privileges:true`. It ran without `--rm` so `State.OOMKilled` could be read
  afterwards, then `docker rm -f`.
- Machine: home-ubuntu, i9-13900K, 24 cores / 32 logical CPUs, Docker 29.10.1, Temurin 25.0.5.1 (image).
  The base image is `eclipse-temurin:25-jre`. These runs did not record `/etc/os-release`.
- Load: host-side `LoadClient`, 200 bidi streams on 200 channels, one frame per stream every 100 ms (2,000
  frames/s offered), 180 s; the server answers every frame.
- Server transport: NIO in every run below, including smoke. Each `container.log` line 8 says the epoll
  library under `/tmp` could not be executed (`noexec`). `-Dio.netty.native.workdir=/tmp` does not fix that.
  `--enable-native-access` only suppresses the restricted-native warning. The host-side load client was not
  on that tmpfs and likely used epoll. Decision 7 is the later image, which loads epoll from `/app/native`.

Spike image `JAVA_TOOL_OPTIONS` (what row c ran; not the flags in decision 7):

```
-XX:MaxRAMPercentage=50 -XX:InitialRAMPercentage=25 -Xss512k -XX:MaxDirectMemorySize=32m
-XX:ReservedCodeCacheSize=48m -XX:MaxMetaspaceSize=128m -XX:+UseSerialGC -XX:+ExitOnOutOfMemoryError
-XX:ErrorFile=/tmp/hs_err_pid%p.log -Djava.io.tmpdir=/tmp -Dio.netty.native.workdir=/tmp
```

| Run | JAVA_TOOL_OPTIONS | docker run → readyz | Spring "Started" | docker mem idle | peak sampled under load | heap max / committed | Netty direct used / max | pids | OOMKilled | errors |
|---|---|---|---|---|---|---|---|---|---|---|
| a-jvm-defaults (server on NIO) | `-XX:+ExitOnOutOfMemoryError -Djava.io.tmpdir=/tmp` | 2,615 ms | 2.18 s | 133.3 MiB | 175.7 MiB | 121.8 / 39.2 MiB | 4.0 / 121.8 MiB | 24 | false | 0 |
| b-ram75 (server on NIO) | `-XX:MaxRAMPercentage=75 …` | 2,677 ms | 2.23 s | 133.7 MiB | 178.4 MiB | 185.6 / 39.1 MiB | 4.0 / 185.6 MiB | 24 | false | 0 |
| c-tuned (chosen, server on NIO) | spike image default above | 3,574 ms | 3.10 s | 138.3 MiB | 177.1 MiB | 123.8 / 61.9 MiB | 2.0 / 32.0 MiB | 24 | false | 0 |

What the runs show:
- All runs delivered every frame: 360,267, 360,332 and 360,504 frames, 0 errors.
- Platform threads peaked at 17 in every run; there is no per-stream thread.
- Steady-state round-trip time over the last 15 s interval (p50/p99/p999):
  - a: 155/1,074/2,705 µs
  - b: 2,063/6,179/12,967 µs
  - c: 163/869/2,495 µs
- Whole-run p999 is 0.6–1.0 s in every run. That comes from the first 15 s (JIT warm-up on 1 CPU).

Limits of these numbers:
- At 200 streams, live heap stays under 40 MiB, so the three flag sets differ mainly in their caps (heap max,
  direct-memory max), not in what the process actually uses.
- The JDK already uses 50 % heap at this memory size (`MinRAMPercentage` rule), so set A is not "25 %".
- The startup and latency differences are within shared-host noise. Neighbour CPU sum was 88 % for a, 188 % for
  b and 326 % for c, with load average 6.2, 8.7 and 33.5. Those sums leave out the compose project
  `fleetrelay-evidence-lab`, which was running during the spike. On the c-tuned host-state its containers
  add up to about 19 % CPU. The smoke run used an earlier image (`sha256:21a01274…`) whose build was not
  recorded; `smoke/run.txt` prints `spring_started_line: ?` while `smoke/container.log` records 2.291 s.
- A 2,000-stream stress run (`a2000-jvm-defaults`) was abandoned before load started and has no results.
  Heap and direct-memory behaviour at higher stream counts is still open for phase 5.
- `docker stats` memory is cgroup usage and includes some file cache.

## Rejected alternatives

- **JPA/Hibernate:** hides the locking SQL the store depends on.
- **Spring Data Redis Streams:** extra abstraction over commands we have to match exactly.
- **grpc-java `NettyServer` in a `SmartLifecycle` bean:** works, but repeats what the starter already does
  (lifecycle, service discovery, health/reflection). It stays the fallback.
- **grpc 1.77.1 from the Spring gRPC BOM:** built against Netty 4.1 while Boot ships Netty 4.2.
- **`grpc-netty-shaded`:** would avoid the Netty question, but Spring gRPC's default factory uses `grpc-netty`.
  Unshaded Netty also shares one Netty with the rest of the Boot stack.
- **Java 21:** see decision 6.
- **`MaxRAMPercentage=75`:** a 186 MiB heap cap plus about 65 MiB non-heap plus an unbounded direct-memory
  default can exceed 256 MiB under load, which would mean a cgroup OOM kill instead of a JVM OOM.

## Consequences

- **Correctness:** contracts are unchanged. The proto is consumed as-is: no `java_package` option, so the
  generated classes are `fleetrelay.v1.Relay.*` and `fleetrelay.v1.DeviceRelayServiceGrpc`.
  `ContractTest` pins the gRPC method name and the WebSocket envelope JSON shape.
- **Security:** images run as uid 100 / gid 101 (same as the Go images, so the device-sim journal volume
  `/var/lib/fleetrelay` stays writable across Go↔Java swaps), with a read-only root fs and only `/tmp`
  writable. Spring gRPC also exposes gRPC reflection and health. Phase 2 must decide whether to disable
  reflection (`spring.grpc.server.reflection.enabled=false`).
  Phase 2 turned both off in stream-gateway (Phase 2 decisions, a).
- **Operations:** the runtime image is `eclipse-temurin:25-jre` plus `wget` (the base image has neither wget
  nor curl) for the compose healthcheck.
- **Cost:** about 135 MiB idle and about 178 MiB under 200 streams, against the 256 MiB limit.
- **Migration:** Go remains the default lab image set. The per-service `*_IMAGE` variables in `tests/docker/compose.yml` select Java images.
- **Build note:** the host's Ubuntu Java 25 runtime has `jdk.compiler` but no `lib/ct.sym`, so
  `--release 25` fails there. The parent POM's `no-ct-sym` profile (activated when `${java.home}/lib/ct.sym` is
  missing) falls back to `-source/-target 25`. Temurin, used in Docker and CI, keeps `--release 25`.

## Porting risks

### gRPC `Send` vs `onNext` (grpc-java 1.86.0)

Handled in phase 2 (P2-6): `ConnectService.send` waits for `isReady`, keeps the cancel flag, and does not treat a
returning `onNext` as delivery; `DeliveryAckOrderingIT` covers send-after-cancel and not-ready backpressure (Phase 2
decisions, a). The text below is the original risk.

grpc-go `Send` returns an error when the stream is finished. The Go gateway then returns before
`POST /v1/commands/{id}/dispatched` and before XACK/XDEL, so the Redis entry stays in the pending list.

grpc-java `ServerCallStreamObserver.onNext` does not consult `isReady`. With an `onCancelHandler` set,
`onNext` after cancel returns normally and does not throw. A gateway that treated that return as a
successful send would mark the command `DISPATCHED` and XACK a frame the device never got. No service
code does that yet: `stream-gateway` is still a placeholder, and the spike only echoes.

A command the peer did not receive is recovered by the 3 s ACK deadline and the dispatcher retry scan.
`XAUTOCLAIM` only redelivers entries that were not acknowledged. Go can also mark `DISPATCHED` after
`Send` returns nil for a message the device never processed, because `Send` means the transport accepted
the message. grpc-java's outbound buffer is flow-controlled; it is not unbounded.

Phase 2 stream-gateway waits until `isReady` and keeps a cancel flag that refuses further sends. Tests
cover send-after-cancel and not-ready backpressure.

## Rollout, rollback, verification

Rollout happens per service, behind lab image variables. Rollback means selecting the Go image again.
Verification:
- `java/scripts/mvn -B verify` runs the default reactor, unit tests, Docker integration tests and `ContractTest`.
  `java/scripts/mvn` picks a JDK 25 when `JAVA_HOME` is older. `java/mvnw` alone follows `JAVA_HOME`.
- `-Pspike` builds the spike (`java/scripts/mvn -Pspike package`).
- `java/scripts/spike-measure` reproduces the table.
- Phase 3 compares the behaviour of the Java and Go implementations; phase 4 compares their performance.

Replaces nothing. Related: ADR-017, ADR-018 and ADR-019 describe the prototype behaviour that the Java services must reproduce.
