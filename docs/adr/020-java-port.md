# ADR-020: Java 25 / Spring Boot 4 implementation behind the unchanged contracts

Status: Accepted. Date: 2026-11-25. Scope: the `java/` implementation line on branch `java-track`.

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
   `deploy/docker/java-service.Dockerfile` (`--build-arg SERVICE=<module>`).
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
- **Operations:** the runtime image is `eclipse-temurin:25-jre` plus `wget` (the base image has neither wget
  nor curl) for the compose healthcheck.
- **Cost:** about 135 MiB idle and about 178 MiB under 200 streams, against the 256 MiB limit.
- **Migration:** Go remains the default lab image set. The per-service `*_IMAGE` variables in `tests/docker/compose.yml` select Java images.
- **Build note:** the host's Ubuntu Java 25 runtime has `jdk.compiler` but no `lib/ct.sym`, so
  `--release 25` fails there. The parent POM's `no-ct-sym` profile (activated when `${java.home}/lib/ct.sym` is
  missing) falls back to `-source/-target 25`. Temurin, used in Docker and CI, keeps `--release 25`.

## Porting risks

### gRPC `Send` vs `onNext` (grpc-java 1.86.0)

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
