# FleetRelay — Java implementation

Java 25 / Spring Boot 4.0.10 port of the FleetRelay services. The contracts are unchanged: the proto, schema,
REST, WebSocket, Redis Streams, metrics and environment variables are all owned by the Go code in this repo.
Design decisions are in [ADR-020](../docs/adr/020-java-port.md).

## Build and test

Run from the repository root. `java/scripts/mvn` selects a JDK 25 even when `JAVA_HOME` is older, then runs the Maven Wrapper (3.9.16). Calling `java/mvnw` directly uses `JAVA_HOME` and fails when that JDK is 21. The parent POM enforces JDK 25 and Maven 3.9 and tells you to use `java/scripts/mvn`.

```sh
java/scripts/mvn -B verify                      # default reactor: compile, unit tests, Docker integration tests, package
java/scripts/mvn -pl fleetrelay-contract test   # one module
java/scripts/mvn -Pspike package                # also builds the phase-0 spike (java/spike)
```

`verify` runs Surefire and Failsafe. The `*IT` tests start Testcontainers `postgres:17.6-alpine` and need a running Docker daemon.

`fleetrelay-contract` generates Java from `../api/fleetrelay/v1/relay.proto` during the build; that file is
never edited here.

## Container images

```sh
docker build -f deploy/docker/java-service.Dockerfile --build-arg SERVICE=<module> -t fleetrelay-java-<module>:candidate .
python3 scripts/build-docker-lab.py --image-set java
```

`--image-set java` (or `--service <module>=java`) builds `fleetrelay-java-<service>:candidate` for the lab. The default image set is Go.

The images run as a non-root user with a read-only root fs and only `/tmp` writable. They also include `wget`,
which the lab healthcheck needs. Change JVM sizing or the garbage collector with `JDK_JAVA_OPTIONS`. The image
sets no collector; a selector in both `JAVA_TOOL_OPTIONS` and `JDK_JAVA_OPTIONS` aborts the process. Replacing
`JAVA_TOOL_OPTIONS` drops the image caps, so a full replacement must repeat every cap.

## Modules

| Module | Purpose |
|---|---|
| fleetrelay-contract | proto-generated gRPC/protobuf classes, WebSocket DTOs (inbound envelope, sorted-key outbound frames), Redis key and stream names |
| fleetrelay-config | Go-compatible environment and listen-address parsing (no Spring) |
| fleetrelay-core | domain model, state machine, ControlService, Store interface, Go-compatible JSON, in-memory store (unit tests) |
| fleetrelay-test-support | Shared PostgreSQL test fixture (container or FLEETRELAY_TEST_DATABASE_URL, migrations, schema lifecycle) |
| fleetrelay-store | PostgreSQL store on JdbcClient + HikariCP (SQL ported verbatim), dispatcher advisory-lock leadership |
| control-api, dispatcher, stream-gateway, device-sim | the four services |
| loadgen, wsprobe | load generator, WebSocket e2e probe |
| benchmarks, jcstress-tests | JMH and jcstress |
| spike (profile `spike`) | phase-0 gRPC + virtual threads + 256 MiB experiment |
