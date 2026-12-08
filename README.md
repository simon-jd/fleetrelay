# FleetRelay

## Experience Bank results

The results below are the owner-confirmed results from a separate cloud-hosted test environment, synchronized from the Experience Bank. The experiments retain the local, synthetic, simulator, CPU, Docker and single-host boundaries stated in each result; cloud hosting does not imply production deployment. This repository refresh does not represent a rerun of those measurements. Earlier dated evidence below remains tied to its own source, configuration and denominator.

1. Committed command intent together with its attempt/outbox row in one PostgreSQL 16 transaction and kept the Redis 7 Streams message as a wake-up hint only, so the outbox and the fixed 500 ms fallback scan remain the recovery path and nothing is dispatched before the commit.

2. Quarantined malformed rows and persisted retry eligibility as next_attempt_at, so a query is not stuck behind the first 64 bad records and pending work survives restarts.

3. Cut median per-round p95 of command accept to control-plane ACK from 532 ms to 271 ms (49.1%) across five alternating baseline/candidate pairs on four gRPC device simulators, 100 commands per side per pair and 1,000 commands total; baseline and candidate shared the same reliability logic and differed only in the immediate follow-up over committed intents.

4. Persisted an accept record and exactly one simulated result per command ID in a replayable device log before ACK, and carried lease epoch, device sequence number and session generation on commands so crash/restart and redelivery recover from the log with no second simulated effect.

5. Covered eight recovery scenarios, including crashes before and after ACK, Redis replay, old-session reconnect, bad-row isolation and recovery drills, and checked primary-key sets, state constraints and row contents across seven tables after restore on the local Docker host.

See the [implementation and reproduction map](docs/experience-bank-alignment.md) for per-result source/tests, reproduction commands and limitations.

FleetRelay is a prototype Go control plane for real-time device fleets. It uses bidirectional gRPC for devices, WebSocket for operators, PostgreSQL as the authoritative control store, and Redis Streams for cross-instance transport. The included reference application models three vacuum robots across three floors.

The design target is deliberately narrow: accepted commands are durable, delivery is at least once, and device execution is idempotent. The current implementation is a tested vertical-slice prototype: PostgreSQL command/outbox and atomic attempt/delivery-intent transactions, bounded deadline-driven redelivery, late-ACK reconciliation, cross-Gateway device failover, durable publication backoff, backlog metrics, and optional persistent simulator results exist. Durable browser replay, production identity, and real-hardware execution evidence are not complete. It therefore makes no production-readiness or exactly-once claim.

## Implementation status

| Area | Current status |
|---|---|
| Command persistence and fencing | Prototype/verified locally: database transactions, state-machine and attempt checks, stable-ID publication recovery, bounded same-command redelivery, late ACKs, single-active Dispatcher, and a historical cross-Gateway SIGKILL scenario have passed. This is not a distributed proof or production HA certification. |
| Browser recovery | Reconnect obtains a current snapshot and the console may refresh current status. Live WebSocket updates, point-in-time HTTP reads, polling, cursor storage, and the current zero-event `resume.complete` response are not durable replay; events during a disconnect can be missed. |
| Security | Development-only static tokens and identity headers over plaintext transports. The console's Bearer-shaped token is not a verified JWT, and production authentication, authorization, service identity, TLS, and device mTLS are pending. |
| Observability | Dispatcher exports real committed-state outbox gauges for pending rows, delayed retries and oldest age; backlog alerts and dashboard queries are wired. Other application series and OTLP traces remain unimplemented. |
| Reliability evidence | Real local PostgreSQL/Redis integration tests cover publication ambiguity, concurrent attempt creators, poison-row isolation and migrations. The [Docker lab](docs/evidence/2026-09-07-docker/report.md) additionally verifies application images, Gateway/Redis/PostgreSQL failure recovery, simulator restart replay, live Prometheus alerting and logical backup restore. Physical device idempotency, cloud deployment and production load targets remain unverified. |

## Architecture

```text
React console ── REST/WebSocket ──► stream-gateway (2 instances)
                                           │ gRPC device streams
                                           ▼
                                     device simulator
        │
        ├──► control-api ──► PostgreSQL (state, lease, audit, outbox)
        └──► dispatcher  ──► Redis Streams (routing and live fan-out)

Planned OTLP instrumentation ──► OpenTelemetry Collector ──► Prometheus/Grafana
```

The product thesis and V1 correctness arguments are in [the V1 specification](2026-08-31-fleetrelay-v1-design.md). The target security, tenancy, durable replay, HA/DR, SLO, release, and go-live gates are defined in [the production design baseline](docs/production-design.md). Operational procedures are in [the runbook](docs/runbook.md), and reproducible prototype evidence is summarized in [the validation report](docs/evidence/validation-report.md).

## Local stack

Requirements:

- Docker Engine 27+ with Compose v2
- 4 CPU cores and 6 GB of free memory recommended
- `curl` for smoke checks

Start the prototype stack:

```bash
cp deploy/compose/.env.example deploy/compose/.env
docker compose --env-file deploy/compose/.env -f deploy/compose/docker-compose.yml up --build -d
docker compose -f deploy/compose/docker-compose.yml ps
```

Open the operator console at <http://localhost:3000> and Grafana at <http://localhost:3001>. The development credentials in `.env.example` are intentionally local-only and must not be reused outside an isolated workstation.

| Endpoint | Purpose |
|---|---|
| `localhost:3000` | React operator console |
| `localhost:3001` | Grafana (`admin` / configured password) |
| `localhost:8080` | Control API REST, health and metrics |
| `localhost:8081` | Gateway A WebSocket and health |
| `localhost:8083` | Gateway B WebSocket and health |
| `localhost:9090` | Gateway A device gRPC |
| `localhost:9091` | Gateway B device gRPC |
| `localhost:9092` | Prometheus |

Readiness checks:

```bash
curl --fail http://localhost:8080/readyz
curl --fail http://localhost:8081/readyz
curl --fail http://localhost:8083/readyz
```

Stop the stack without deleting its durable volumes:

```bash
docker compose -f deploy/compose/docker-compose.yml down
```

Use `down --volumes` only when you explicitly want to erase local PostgreSQL, Redis, Prometheus, and Grafana data.

## Development

Run the backend checks:

```bash
go test -race ./...
# With Docker and psql available, run real PostgreSQL/Redis and simulator checks:
make test-integration
go vet ./...
buf format --diff --exit-code
buf lint
buf build
```

Run the console separately with REST and WebSocket proxies to the local Go services:

```bash
cd web
npm install --no-audit --no-fund
npm run lint
npm test
npm run dev
```

The console saves a static development token in session storage and a prospective cursor in local storage. It reconnects with bounded exponential backoff, subscribes for a fresh snapshot, and sends a `resume` request when a cursor exists. The Gateway currently answers that request with `resume.complete` and `replayed: 0`; it does not read or replay a durable event log. A current-state refresh or command-status poll can close some display gaps but cannot prove that every intermediate transition was observed. Telemetry is a latest-value view, not replayable audit history.

## Failure demonstrations

Start from a healthy stack, open the Failure Injection dashboard, then run exactly one scenario:

```bash
sh scripts/demo-failures.sh gateway
sh scripts/demo-failures.sh redis
sh scripts/demo-failures.sh postgres
```

Each run attempts to recover the stopped service and writes a machine-readable infrastructure result under `docs/evidence/failures/`. That file proves only dependency recovery. Command-path results must be recorded separately as described in the validation report; neither artifact proves durable browser replay or a production acceptance threshold.

## Delivery semantics and current limits

- PostgreSQL is the prototype's source of truth for leases, commands, attempts, audit records, and outbox rows.
- Redis does not authoritatively change command status. Gateway delivery uses consumer groups, pending-entry recovery, PostgreSQL attempt validation, and terminal-entry retirement. Each new attempt and its immutable `command.delivery` intent now commit together in PostgreSQL; Redis XADD remains a separate, retryable side effect with a stable `delivery_id`.
- `lease_epoch`, `device_sequence`, attempt, Gateway, and `session_generation` are checked before dispatch and ACK. A forced Gateway SIGKILL and session-generation failover passed locally; broader network partitions and multi-node PostgreSQL/Redis failover have not been certified.
- The Dispatcher scans expired attempt deadlines once per second (up to 64 candidates), re-resolves current Redis presence, revalidates the command, lease, latest session, and device ordering in PostgreSQL, then creates another attempt for the same `command_id`. Attempts use a three-second ACK deadline starting at confirmed publication and stop at `MAX_DELIVERY_ATTEMPTS` (default 3); there is no exponential backoff or per-command execution-state query.
- When the attempt limit or command expiry is reached after `DISPATCHED`, the worker can mark `ACK_TIMEOUT`. A `PENDING_TRANSPORT` command stops receiving attempts at the same limit but remains pending until its command expiry, when it becomes `EXPIRED`. A valid late ACK may reconcile `ACK_TIMEOUT` to its device result. Publication failures use persisted equal-jitter exponential backoff (0.5–1 seconds initially, capped at 15–30 seconds) and two-second per-item deadlines; ready rows are ordered by their next publication time. These transport retries are separate from the device ACK retry policy. An unpublished delivery intent suppresses new attempts so Redis publication failures do not consume additional device retry budget; command expiry still resolves pending state. Lost publication responses can produce duplicate Stream messages with the same delivery ID. Single-Dispatcher ownership, a 64-row polling batch, and the absence of durable claims/permits remain prototype limits.
- A slow WebSocket client can be disconnected with code 1013. Reconnect, snapshots, live updates, and any current-status polling do not provide durable cursor replay; transitions during the gap can be missed.
- After handling a created-command event, at most one additional 64-row pass reads newly committed delivery intents without waiting for another 250 ms tick. This bounded optimization preserves normal validation and retry handling; a backlog can still delay the new intent.
- Set `DEVICE_JOURNAL_PATH` to retain simulator results, command fingerprints and sequence/lease fences across process restart. A simulated effect counter and result share one fsynced snapshot; this does not establish atomicity with physical hardware. The journal stops at 10,000 records and fails closed on invalid data or uncertain writes. Default Compose remains ephemeral unless a journal path and durable volume are configured; the Docker lab configures both.

## Repository map

```text
api/                    versioned Protobuf contracts
cmd/                    Go service entry points
internal/               domain and infrastructure packages
migrations/             PostgreSQL schema
web/                    minimal React/TypeScript operator console
deploy/compose/         reproducible local topology
deploy/observability/   collector and Prometheus/Grafana scaffolding
scripts/                failure demonstrations
docs/                   runbook, design notes and generated evidence
```

The [documentation index](docs/README.md) distinguishes target specifications from currently verified behavior.

## Java implementation and harness

`java/` holds a Java 25 / Spring Boot 4 port of the four services ([ADR-020](docs/adr/020-java-port.md)). The Go services stay the reference: the Java services keep the REST, WebSocket, gRPC, Redis, metric and environment-variable contracts, except for the deliberate deviations recorded in [contract inventory §16](docs/java-port/contract-inventory.md). Every Go test function has a Java counterpart ([test mapping](docs/java-port/test-mapping.md)). The phase-2 run of the commands below is recorded in [docs/evidence/2026-11-28-phase2-verify](docs/evidence/2026-11-28-phase2-verify/README.md).

Phase 3 drove the Go and the Java services with the same external tests: the Docker lab reliability run with Java images, the Go/Java cross matrix, mixed Go and Java gateways with a gateway failover, and the React console e2e. The [phase-3 verification report](docs/java-port/phase3/verification-report.md) gives each result with the tree and the evidence it comes from, lists every Go/Java behaviour difference found or closed in phase 3 with its symptom, cause and fix, and states what phase 3 does not prove. The phase-3 package docs are indexed in [docs/java-port/phase3/README.md](docs/java-port/phase3/README.md).

Run from the repository root. The harness needs Docker, Go, Python 3 and a JDK 25; `java/scripts/mvn` selects a JDK 25 even when `JAVA_HOME` is older.

```bash
java/scripts/mvn -B clean verify     # unit tests, Docker integration tests, and the four service boot jars
java/scripts/require-tests fleetrelay-it RealServicesDeliverCommandToSimulatorIT
java/scripts/check-go-goldens        # regenerate the Go golden fixtures and compare them byte for byte
java/scripts/runtime-matrix --java all --label demo-all          # the Go integration test against the Java services
java/scripts/runtime-matrix --java dispatcher --label demo-di    # one Java service, the other three in Go
java/scripts/service-image-check stream-gateway                  # one Java lab image
```

- `RealServicesDeliverCommandToSimulatorIT` (module `java/fleetrelay-it`) is the JUnit port of `tests/integration/runtime_test.go`. It runs twice: against the four boot jars (`java/<service>/target/<service>.jar`) and against the four Go services built with the race detector into `build/go-race-bin` (`go build -race`, as `scripts/test-integration.sh` does), so the Go run checks the Java test. A supplied `FLEETRELAY_GO_BIN_DIR` must also contain four race-enabled executables; the IT checks each with `go version -m` before launch. A `WARNING: DATA RACE` line in a service log fails it; the JVM has no race detector, so that check is live only for the Go run.
- `runtime-matrix` runs the unchanged Go test `TestRealServicesDeliverCommandToSimulator` with `FLEETRELAY_TEST_BIN_DIR` pointing at a mix of Go binaries and Java launchers. `--java` is `none`, `all` or a comma list of `control-api`, `dispatcher`, `stream-gateway` and `device-sim`. It writes `build/runtime-matrix/<label>/go-test.log` and `result.json`.
- `service-image-check SERVICE` checks `fleetrelay-java-<service>:candidate` and builds it when it is missing: the `fleetrelay` user, a read-only root fs with only `/tmp` writable, `/readyz` under the lab limits of 1 CPU and 256 MiB (device-sim: still running after 15 s), and `/metrics` bytes equal to the Go golden in `java/scripts/goldens/`. It writes `build/service-image-check/<label>/`.
- Docker resources are named `frj-<label>-*` and are removed on every exit path. Host binds use ephemeral `127.0.0.1` ports and never 8080, 8081, 8082, 8083, 9090 or 3001. Exit code 0 means the check passed, 1 that it failed, 2 that the harness or Docker setup failed. The full command list is in [docs/java-port/phase2/README.md](docs/java-port/phase2/README.md).

### Module layout

Each module of `java/pom.xml`, with the Go code it ports. The design decisions are in [ADR-020](docs/adr/020-java-port.md); the [test mapping](docs/java-port/test-mapping.md) pairs every Go test with its Java test.

| module | what it is | Go code it ports |
|---|---|---|
| `java/fleetrelay-contract` | Java classes generated from the unchanged `api/fleetrelay/v1/relay.proto`, the WebSocket envelope and frame types, Redis key and stream names | `gen/fleetrelay/v1` and the wire names the services share |
| `java/fleetrelay-config` | environment-variable and listen-address parsing with Go's rules, no Spring | the `env` helpers in `cmd/*/main.go` |
| `java/fleetrelay-core` | domain model, command state machine, `ControlService`, the `Store` interface, in-memory store, Go-compatible JSON | `internal/control`, `internal/control/memory` |
| `java/fleetrelay-runtime` | Go runtime semantics without Spring: context cancellation, worker groups, signals, tickers, select, the `net/http` mux and server rules | the `context`, `os/signal`, `time` and `net/http` behaviour the services rely on |
| `java/fleetrelay-relay` | per-device outbound queues and the generation-fenced session registry | `internal/relay` |
| `java/fleetrelay-store` | PostgreSQL store on JdbcClient and HikariCP with the SQL ported verbatim, and the dispatcher's advisory-lock leadership | `internal/control/postgres` |
| `java/fleetrelay-test-support` | shared PostgreSQL test fixture (container or `FLEETRELAY_TEST_DATABASE_URL`, migrations, one schema per test) | `internal/testutil` |
| `java/control-api` | REST control API, Spring MVC on virtual threads | `cmd/control-api`, `internal/controlhttp` |
| `java/dispatcher` | outbox publisher, retry scanner and leader election | `cmd/dispatcher` |
| `java/stream-gateway` | gRPC device server, operator WebSocket endpoint and Redis Streams consumer | `cmd/stream-gateway` |
| `java/device-sim` | device simulator with the durable execution journal | `cmd/device-sim` |
| `java/wsprobe` | WebSocket probe for the end-to-end tests | `tests/e2e/wsprobe` |
| `java/fleetrelay-it` | the runtime integration test, run against the Java jars and the race-built Go binaries | `tests/integration` |
| `java/loadgen` | phase 4 placeholder for a fixed-rate, open-loop load generator with HdrHistogram latency recording | none (Java only) |
| `java/benchmarks` | placeholder for the JMH microbenchmarks planned for phases 5 and 6 | none (Java only) |
| `java/jcstress-tests` | jcstress concurrency tests | none (the Go side relies on the race detector) |
| `java/spike` (profile `spike`) | the first gRPC, virtual-thread and 256 MiB container experiment, built only with `-Pspike` | none |

### How behaviour equivalence was checked

The Go services are the reference. Phase 3 drove the Go and the Java services with the same external tests, unchanged, and compared the results. The [phase-3 verification report](docs/java-port/phase3/verification-report.md) gives every result with the tree it describes and the evidence it comes from; each evidence directory has a `check.py` that recomputes its figures from the raw files.

| check | what ran | result | evidence |
|---|---|---|---|
| Integration test | `RealServicesDeliverCommandToSimulatorIT` against the four Java jars and the four race-built Go binaries, inside the clean verify of the final phase-3 code | Passed for both service sets; the clean verify ran 1228 tests with no failure, error or skip | [phase-3 verify](docs/evidence/2026-12-03-phase3-verify/README.md) |
| Lab reliability with Java images | The unchanged Docker lab script with every service from its Java image, and the Java image checks | Passed all 8 lab scenarios, with every table equal across the logical backup; the 4 Java image checks passed | [lab matrix](docs/evidence/2026-12-03-phase3-lab-matrix/README.md) |
| Go/Java cross matrix | Lab cells with the Go control plane and the Java simulator and the reverse; the unchanged Go integration test against 6 race-built combinations (no Java service, every service Java, each Java service alone among Go services); the Go image checks | Passed; every Go and Java `/metrics` body equals the Go golden file | [lab matrix](docs/evidence/2026-12-03-phase3-lab-matrix/README.md) |
| Mixed gateways with failover | Lab cells with one Go and one Java gateway, and SIGKILL failover runs under load in both directions, with the Go or the Java control plane | Passed: 2 lab cells and 4 failover runs; every device moved to the surviving gateway, and every command succeeded and took effect exactly once | [mixed gateways](docs/evidence/2026-12-03-phase3-mixed-gateways/README.md) |
| Console e2e | The console's static files, REST path and WebSocket path through nginx, against the Go and the Java services | Passed; the Go and the Java WebSocket probe received the same message sequence and payload shapes from both | [console e2e](docs/evidence/2026-12-03-phase3-console-e2e/README.md) |

Every counted attempt of the lab, cross-matrix, failover and console runs passed on its first attempt. Each behaviour difference phase 3 found was either fixed or recorded with its symptom, cause and fix: the recorded ones are the rows of the table below, and the report's [follow-ups](docs/java-port/phase3/verification-report.md#follow-ups-carried-out-of-phase-3) name the differences still open at the end of phase 3 and how each is to be fixed. Phase 3 does not cover physical devices, browser rendering, performance or more than one host ([what phase 3 does not prove](docs/java-port/phase3/verification-report.md#what-phase-3-does-not-prove)).

### Behaviour differences

One row per entry of [contract inventory §16](docs/java-port/contract-inventory.md#16-java-port-recorded-deviations-phases-2-and-3), where each difference has its Go and Java behaviour, the test that pins it and its decision. Status: *accepted* is a deliberate difference that stays, *documented* is recorded and not changed, *closed* means Java now matches Go, *open* is still to be fixed. `python3 -B docs/java-port/phase8/readme-check.py --print-table` regenerates the table from the inventory, and the same script fails when the two disagree.

| id | package | what a client could notice | status |
|---|---|---|---|
| [`proto-recursion-limit`](docs/java-port/contract-inventory.md?plain=1#L743) | P2-8 | A command payload nested deeper than protobuf-java's limit (100 messages) fails with `CANCELLED` and is never executed or acknowledged; Go accepts up to 10,000. <!-- source-sha256:54ec1bf82effc7702e67e87d540217ac740d9e20e723684fe0af109089a4568e --> | accepted |
| [`payload-struct-conversion`](docs/java-port/contract-inventory.md?plain=1#L744) | P3-5 | Before P3-5 a command payload with an out-of-range number, `-0`, a very long integer or deep nesting reached the device changed, or ended the delivery thread; it now converts as in Go. <!-- source-sha256:6c66eebe0db1d16f537ca2f08e81946f7cde882cb07cb989170c3821a41744e1 --> | closed |
| [`command-buffer-below-1-rejected`](docs/java-port/contract-inventory.md?plain=1#L745) | P2-5 | Nothing with the default `COMMAND_BUFFER` of 16; a buffer below 1 is refused instead of giving an unbuffered queue. <!-- source-sha256:cf0d8aac287a84303ddf452797449a9fc2c727446927dd5530a326c90bfbb90f --> | documented |
| [`dial-error-text`](docs/java-port/contract-inventory.md?plain=1#L746) | P2-6 | The gateway's error text for a failed control-api connection lacks Go's `dial tcp ...` wording. <!-- source-sha256:55a71b4d99c3818b3f54d7ecd08ce749060eabc6a4158769d853f483a41ed230 --> | accepted |
| [`heartbeat-timer`](docs/java-port/contract-inventory.md?plain=1#L747) | P2-6 | Nothing: `ServerHeartbeat` keeps its 5 s period; only the timer mechanism differs. <!-- source-sha256:4328dc91c05dd5346500fcbf682cbc8aaef8fca9f7a2c0bcc580176ddb412f85 --> | documented |
| [`registry-lookup`](docs/java-port/contract-inventory.md?plain=1#L748) | P2-5 | Nothing: an extra registry lookup that only tests use. <!-- source-sha256:3d95f0052e3d704e17c03b49c27e60de0f74948233a1578b3898f322b8391f4d --> | documented |
| [`remove-returns-boolean`](docs/java-port/contract-inventory.md?plain=1#L749) | P2-5 | Nothing: an internal method returns a value the gateway ignores. <!-- source-sha256:b1c84eea7b1cea1d21ce0260207e8ec3a54d4af1c13261fed688feed3fd4fcac --> | documented |
| [`replaced-created-in-constructor`](docs/java-port/contract-inventory.md?plain=1#L750) | P2-5 | Nothing: the internal replacement signal is always allocated up front. <!-- source-sha256:e6a24726dbe5a48513981f93b9e3b08058b9112ede1b7a5625ff45d83ea2f745 --> | documented |
| [`second-signal-replaced-counter`](docs/java-port/contract-inventory.md?plain=1#L751) | P2-5 | Nothing: a second replacement signal is counted instead of panicking. <!-- source-sha256:476360885d145f29ff0bce9af3a86bd57f64e9b67003704e79fc6aa7fec57396 --> | documented |
| [`send-loop-choice`](docs/java-port/contract-inventory.md?plain=1#L752) | P2-6 | When a command and a disconnect or replacement are ready together, the gateway handles the signal first; Go picks at random. <!-- source-sha256:f9ee96367854b8aa6571e1b41053c49d9e2b9ee4cba4505297da47d706b5d6ba --> | documented |
| [`send-loop-polling`](docs/java-port/contract-inventory.md?plain=1#L753) | P2-6 | Nothing on the wire; an idle connected device costs about 200 gateway wakeups per second. <!-- source-sha256:fcc563a7eb60a1a4cca048e38a0d887d1539e22b01d3fe086113b2011e5e7ae5 --> | documented |
| [`D-5`](docs/java-port/contract-inventory.md?plain=1#L754) | P2-3 | Timestamps in REST bodies and logs are always UTC; Go follows the process `TZ`. <!-- source-sha256:3ccd57610354d3241bac0e6fdefa3572f6d0a35af0476a5fb7c29fe6645a8624 --> | accepted |
| [`D-8`](docs/java-port/contract-inventory.md?plain=1#L755) | P2-3 | Whether `Connection: close` is sent can differ within 8 KiB of the 256 KiB unread-body limit or the 1 MiB cap. <!-- source-sha256:28dda4049174c74abfab9b346e1cc28ce86c9a3ec4fc97105433b6c77aa1dc88 --> | documented |
| [`D-8-widened`](docs/java-port/contract-inventory.md?plain=1#L756) | P2-3 | After a chunked body, the unread-body and `Expect` close decisions can also differ near those sizes. <!-- source-sha256:30e472f44269287ea6d74ad8ce8bf1e6e3c7150876c25a90c7897711cd7625cf --> | documented |
| [`D-10`](docs/java-port/contract-inventory.md?plain=1#L757) | P2-3, P3-10 | Malformed chunked bodies get Tomcat's HTML 400 page and a close, and the chunk-extension limit is one byte shorter than Go's; since P3-10 also in the dispatcher and the stream-gateway. <!-- source-sha256:ffc6d48ab6f07eafb20754d95146a8695b4d26a6260b74f99753087ebe9a74cd --> | accepted |
| [`D-11`](docs/java-port/contract-inventory.md?plain=1#L758) | P2-3, P3-10 | HTTP/1.0 requests get an `HTTP/1.1` status line and, without keep-alive, `Connection: close`; since P3-10 the dispatcher and the stream-gateway share the setting (measured in control-api only). <!-- source-sha256:7e67bac1afa50d7bed2f67288c6d3e378a345d2a35ecc686c8e48b6dbc92cf61 --> | accepted |
| [`D-12`](docs/java-port/contract-inventory.md?plain=1#L759) | P2-3 | A request head over 64 KiB gets a 400 and a close; Go accepts up to 1 MiB + 4 KiB, then answers 431. <!-- source-sha256:d0767ac8f67137d6a1bc82c6940ed2304a2d3e3e10a925f447e1f6072122239e --> | accepted |
| [`D-13`](docs/java-port/contract-inventory.md?plain=1#L760) | P2-3 | On HTTP/1.1 an `Expect` value other than exactly `100-continue` gets Tomcat's 417 page. <!-- source-sha256:817155180f2ecf38adf67b751d983209f5096b426244ed315d8e952f2b6a5e83 --> | accepted |
| [`D-16`](docs/java-port/contract-inventory.md?plain=1#L761) | P2-3 | Two equal `Content-Length` fields get a 400; Go serves the request. <!-- source-sha256:65748fa9735db0c727bbfd0a9f5bab902361e43254af68f3ebb79e4636d174d9 --> | accepted |
| [`D-17`](docs/java-port/contract-inventory.md?plain=1#L762) | P2-3 | A request with both `Transfer-Encoding` and `Content-Length` is served, then the connection closes. <!-- source-sha256:4467caca0ea6c32fc741617fe4a51b2e3d429e04590aa34d326803a1c8210abd --> | accepted |
| [`D-18`](docs/java-port/contract-inventory.md?plain=1#L763) | P2-3 | An absolute-form target whose host differs from `Host` gets a 400 page and a close; Go serves it. <!-- source-sha256:1ab94153942e97725a9d6b71962090cc9dcd5522774a5d978a944bb07b1f5f58 --> | accepted |
| [`D-19`](docs/java-port/contract-inventory.md?plain=1#L764) | P2-3 | Malformed request heads get Tomcat's HTML page and a close instead of Go's plain-text reply; some statuses differ (400 for Go's 501 cases). <!-- source-sha256:f9f568465a168ecb0d255ea63221c5dfb69f75155b22b87a767e5390eebc86f5 --> | accepted |
| [`D-19-additions`](docs/java-port/contract-inventory.md?plain=1#L765) | P2-3 | Rare request lines (HTTP/0.9, `OPTIONS *` with `Expect` on HTTP/1.0, `HTTP/1.10`) get Tomcat's replies instead of Go's. <!-- source-sha256:94deec4e5b1aa2c4d7efa6df87bd348ef38cd669505eabc41e6e9b0794f6eaa4 --> | documented |
| [`D-24`](docs/java-port/contract-inventory.md?plain=1#L766) | P2-3 | `Host` values with `_` or a non-numeric port, `/%2e%2e/` paths, `http:/` targets and whitespace after a chunk size get a 400 page where Go serves them; the `_` case holds in all three HTTP services, the others are measured in control-api. <!-- source-sha256:ebdd4d6ef0956fb4c41b0fad0165b129624193e00bd471547a6acbb14b6195dd --> | accepted |
| [`D-25`](docs/java-port/contract-inventory.md?plain=1#L767) | P2-3 | A stray CRLF before or between requests, a bad userinfo escape and doubled spaces or tabs in the request line are served; Go answers 400. <!-- source-sha256:3cec00c7987ffa5809692bfbe17a226870f5abea6af4e11fdbe504077b103dde --> | accepted |
| [`D-27`](docs/java-port/contract-inventory.md?plain=1#L768) | P2-3, P3-10 | A trailer section over 8 KiB gets a 400 page without running the handler; Go runs the handler first. Since P3-10 the dispatcher and the stream-gateway share the setting (measured in control-api only). <!-- source-sha256:f66883052f8778559608d45ab10cc244b87c4df5b09a95e2239f5d7692e3063b --> | accepted |
| [`D-28`](docs/java-port/contract-inventory.md?plain=1#L769) | P2-3 | Folded (obs-fold) header values unfold differently, which can move some token and role checks between 403 and success. <!-- source-sha256:d140a3a4c1fdac739ac66e446c15ab15a489463e9e761dca7de1f99d16db601a --> | accepted |
| [`D-HTTP-1`](docs/java-port/contract-inventory.md?plain=1#L770) | P2-3, P3-10 | Status lines carry no reason phrase (`HTTP/1.1 400 `); since P3-10 also in the dispatcher and the stream-gateway. <!-- source-sha256:89a24f8cf1a4ec2fd701d7254cd4bd89850cb139c37a74ff7a5cb508da553303 --> | accepted |
| [`D-HTTP-2`](docs/java-port/contract-inventory.md?plain=1#L771) | P2-3 | 400, 500 and 503 replies add `Connection: close` and close the connection. <!-- source-sha256:6d39ca77f1d54c068c73ca899e3052f527bdec2187ba3141555e1892a17b7214 --> | accepted |
| [`expect-withheld-body-close`](docs/java-port/contract-inventory.md?plain=1#L772) | P2-3 | When the reply comes before an announced `Expect` body, the server may close before the body arrives. <!-- source-sha256:66e68ce45a005d028f1f0b0a92d6c8550dbf9a8e0edf0c2650adfb5b38aea826 --> | documented |
| [`header-buffer-per-connection`](docs/java-port/contract-inventory.md?plain=1#L773) | P2-3 | Each connection stalled in an incomplete request head holds about 72 KiB of server memory. <!-- source-sha256:d0f904e2407cf0a5f531e84aca0ce992737bf4740ace8775c2aa42178155e1fb --> | accepted |
| [`case-insensitive-name-fold`](docs/java-port/contract-inventory.md?plain=1#L774) | P2-11, P3-4 | Before P3-4 some JSON readers did not match U+017F to `s` in field names, and under a Turkish JVM locale an upper-case name could miss its field; names now fold as in Go. <!-- source-sha256:d08de217ad30503a3b01330dba63a21d2d027330fed6858cd1af0fc3fc36c18a --> | closed |
| [`content-type-restore-tomcat-only`](docs/java-port/contract-inventory.md?plain=1#L775) | P2-2 | Nothing on Tomcat; on another servlet container or behind a buffering filter, `Content-Type` could lose Go's exact spelling. <!-- source-sha256:57b0f2bdcfa7aa6e8849adbac430b0f9996ff6e038169546fb7c5203a50965a1 --> | documented |
| [`D-9`](docs/java-port/contract-inventory.md?plain=1#L776) | P2-3 | `OPTIONS *` carries an `Allow` header. <!-- source-sha256:5d9c3ce91b10cfe222b782a454892d093079273ddbc85bec9016afce4485eae1 --> | documented |
| [`D-14`](docs/java-port/contract-inventory.md?plain=1#L777) | P2-3 | `CONNECT` gets Tomcat's 501 page and a close instead of Go's 405 or 404. <!-- source-sha256:46c15e2befd31c48b506f20c0891f0b4bace4f79060df58e8b24497e8e76d813 --> | accepted |
| [`D-15`](docs/java-port/contract-inventory.md?plain=1#L778) | P2-3 | Targets with raw non-ASCII bytes, `#`, `%00` or `..` above the root get a 400 page. <!-- source-sha256:f1364f63f68413f66454713947653fbc18da69b8236ad9fb58d95fee0d2dde02 --> | accepted |
| [`D-26`](docs/java-port/contract-inventory.md?plain=1#L779) | P2-3 | `GET http://x` (empty path) gets a 404 instead of a 307 redirect to `/`. <!-- source-sha256:d1d30b20a5a7c5e113ebcf69d667ce81b06bd9675f4cefce680187c97b5c336f --> | accepted |
| [`jackson-limits`](docs/java-port/contract-inventory.md?plain=1#L780) | P2-11 | JSON strings and member names over 32 MiB are refused (member names over 50,000 bytes and numbers over 10,000 digits in the simulator's journal); Go has no limit. Since P3-4 request and stream numbers up to the 1 MiB body cap are accepted. <!-- source-sha256:b97eac26a5a0fd8eac5518ee4c24fc5d4f6f7c147d87321559a3423089d36472 --> | accepted |
| [`rest-number-beyond-body-cap`](docs/java-port/contract-inventory.md?plain=1#L781) | P3-4 | Nothing through control-api, whose 1 MiB body cap comes first; a stream entry from another writer with a number over 1,048,576 characters is acknowledged as malformed where Go delivers it with null at that key. <!-- source-sha256:f51956e6994d303fa03de0305924567d54afa097bd665a2513804a95a75d8612 --> | documented |
| [`tomcat-dotdot-invalid-uri`](docs/java-port/contract-inventory.md?plain=1#L782) | P2-2 | `/../` paths get a 400 `Invalid URI` page instead of a 307 to the cleaned path. <!-- source-sha256:49b65a04106a18d84d8b34932918dcdcf74b066559ef0a192b91b5ce328e0d6b --> | accepted |
| [`tomcat-encoded-slash-invalid-uri`](docs/java-port/contract-inventory.md?plain=1#L783) | P2-2 | `%2F` in a path gets a 400 `Invalid URI` page instead of a 404. <!-- source-sha256:8c4d27d86f09654e4b49eb1980cffc9db0d7447e4e24929c3a8e1ae9234ec1c4 --> | accepted |
| [`type-binding-coercion`](docs/java-port/contract-inventory.md?plain=1#L784) | P2-11 | Some malformed values in stored or journaled JSON (a blank string in a number field, a null list entry) are coerced or rejected differently; since P3-4 the REST decoding of `device.capabilities` matches Go. <!-- source-sha256:8db70779c18486666abe5b6aff389ed63420dd572dc6a5a8ec14b64269777625 --> | documented |
| [`D-7`](docs/java-port/contract-inventory.md?plain=1#L785) | P2-3 | A uint64 counter above 2^63-1 gets 400 `invalid request`. <!-- source-sha256:7f4bab2a6b3042888c5d8e1635574ea134017128b1cba1979bda0ffa3aee91d6 --> | documented |
| [`D-20`](docs/java-port/contract-inventory.md?plain=1#L786) | P2-3 | Before P3-4 a request body that was not strict UTF-8 got a 400 and nothing was stored; string values and keys now decode as in Go, and the `payload` case remains as `rest-raw-invalid-utf8`. <!-- source-sha256:e0d6c0d91a11c3fe1a913839ccce9ba32520f5a0cb86251e4c34e48faa750475 --> | closed |
| [`D-21`](docs/java-port/contract-inventory.md?plain=1#L787) | P2-3 | Before P3-4 a JSON number over 10,000 digits got a 400; any number within the 1 MiB body is now accepted (see `rest-number-beyond-body-cap`). <!-- source-sha256:c8ed24c0f10a75d2dae8e55e4f1562b332813040dca5d99fe537c6942ccfcf84 --> | closed |
| [`D-21-names`](docs/java-port/contract-inventory.md?plain=1#L788) | P2-3 | Nothing now: long member names are accepted, as in Go. <!-- source-sha256:5fcfa72cf6e8a6d32b7d4199d0181bdd94a4cf26c543c9d6c7ecc0c18c9e1b8c --> | closed |
| [`D-23`](docs/java-port/contract-inventory.md?plain=1#L789) | P2-3 | In memory mode an `expires_at` offset of 24 h or more gives 500 instead of 201; durable mode matches Go. <!-- source-sha256:de354e05bbfe9e310fcade03a8f468170dea62d4f75966ab08002083b88a2371 --> | accepted |
| [`rest-raw-invalid-utf8`](docs/java-port/contract-inventory.md?plain=1#L790) | P3-4 | Java returns 400 if any `payload` contains an invalid UTF-8 string or key. For an otherwise valid request Go returns 201 in memory mode. In durable mode Go returns 500 if the stored payload retains the invalid bytes and 201 if a later clean `payload` replaced it. <!-- source-sha256:cd7747d085e5d261579a7cee50ef6c4095578353d0038b192faec7619ce69255 --> | accepted |
| [`D-4`](docs/java-port/contract-inventory.md?plain=1#L791) | P2-3 | While PostgreSQL is down `/readyz` can take up to 5 s to answer 503 (Go fails in under 2 ms); other routes can wait up to 30 s for a connection. <!-- source-sha256:b474ac0d81608a34865e5a1cab1d021abfa8845acd27a31242f4d96ab735754b --> | accepted |
| [`tomcat-encoded-backslash-invalid-uri`](docs/java-port/contract-inventory.md?plain=1#L792) | P2-2 | `%5C` in a command id path gets a 400 `Invalid URI` page. <!-- source-sha256:5799b9714801e012d93b87931e2fcaf5432527a55f09cedb1d62396feec60c57 --> | accepted |
| [`core-records-negative-uint64`](docs/java-port/contract-inventory.md?plain=1#L793) | P2-7 | A negative `device_sequence` or `lease_epoch` is accepted instead of refused. <!-- source-sha256:9d83424e63f4c6f0c0706055784288c8e07b37381df134c4d685ca9177b92bf6 --> | documented |
| [`core-records-null-elements`](docs/java-port/contract-inventory.md?plain=1#L794) | P2-7 | A `null` device element stays null and a `null` capability fails decoding; Go uses zero values. <!-- source-sha256:540c6a9543e08e38110e27ea75ce38d2b1fea7590cc38ccaadd4ee713cc628eb --> | documented |
| [`core-records-u017f-key-fold`](docs/java-port/contract-inventory.md?plain=1#L795) | P2-7, P3-4 | Before P3-4 a key spelled with U+017F (`ſtatus`) was not matched in control-api bodies; it now folds as in Go. <!-- source-sha256:696b343d620944082ea46ee0054df660057dbd5bc82149f495d7d77f78fca257 --> | closed |
| [`core-records-unknown-enum`](docs/java-port/contract-inventory.md?plain=1#L796) | P2-7 | An unknown `delivery_policy` or `status` value fails decoding; Go keeps the string. <!-- source-sha256:b8c9fe2a33055b8b97d2379967f8c422ea9f75fd8968c4ea03c22eb8b7b039d0 --> | documented |
| [`model-types-uint64-range`](docs/java-port/contract-inventory.md?plain=1#L797) | P2-7 | A `device_sequence` or `lease_epoch` above 2^63-1 fails to decode. <!-- source-sha256:86b2583df57b838be56a7aad78f9582b54bbb1b6b12c35844ecd3aa1d2752fb5 --> | documented |
| [`R0-1`](docs/java-port/contract-inventory.md?plain=1#L798) | P2-11 | Go decodes a raw JSON payload with ill-formed UTF-8 into `json.RawMessage` and re-encodes the original bytes. Java rejects the payload during decoding. <!-- source-sha256:701498396d70b856fd459a334b608a6622d73c6df12717f06abf3c8b7030b8a8 --> | accepted |
| [`no-ws-route-in-p2-6`](docs/java-port/contract-inventory.md?plain=1#L799) | P2-6 | Nothing now: `GET /ws` is served. <!-- source-sha256:605eee9f596742bb6055537d3e4995aa4e9ba1e38be968aba463273e50d0a933 --> | closed |
| [`readyz-503-until-grpc-serving`](docs/java-port/contract-inventory.md?plain=1#L800) | P2-6 | The gateway's `/readyz` stays 503 until its gRPC server is serving; `/healthz` is 200 meanwhile. <!-- source-sha256:3746f7a075ba67116d51e2016940f7f899fd867a6238b3f0a0778ff2dfaeff98 --> | documented |
| [`readyz-background-ctx`](docs/java-port/contract-inventory.md?plain=1#L801) | P2-6 | Before P3-5 the gateway's `/readyz` checks of Redis and control-api were not cancelled when the HTTP client gave up; they are now bound to the request as in Go. <!-- source-sha256:fd67e097cf32fe0cdbf75c3a4cb5b47528aff0267544cca12a9a2c5875ce98af --> | closed |
| [`readyz-trailing-data`](docs/java-port/contract-inventory.md?plain=1#L802) | P2-11 | The gateway's readiness check refuses a control-api `/readyz` reply with data after the JSON object; Go accepts it. <!-- source-sha256:b5aa900c80ebe4e131f7ea214a1480ccc9769600c55cc131fed4f81e275cb240 --> | documented |
| [`sniff-first-write-vs-first-flush`](docs/java-port/contract-inventory.md?plain=1#L803) | P2-2 | A sniffed `Content-Type` can differ for a handler that writes a short prefix before the rest of the body. <!-- source-sha256:eb8874cc7e1e6dfcd2bc5692f4bb825b8008907919086d87c79410675c4cc40e --> | documented |
| [`http-503-closes-keepalive-dispatcher-gateway`](docs/java-port/contract-inventory.md?plain=1#L804) | P3-10 | A 503 from the dispatcher or the gateway closes the keep-alive connection; status, length and body equal Go's. <!-- source-sha256:cb1465c7f8d4af1adb5a8d68fd7e91d8c24a18c362d35e321ba68d90d85174c4 --> | accepted |
| [`http-head-above-64kib-gateway`](docs/java-port/contract-inventory.md?plain=1#L805) | P3-10 | A gateway request head over 64 KiB, WebSocket upgrades included, gets a 400 page and a close; Go serves heads up to 1 MiB + 4 KiB, then answers 431. <!-- source-sha256:e7a7c9f1c0692f1ef0cd338f2281a6c42f2a02b621b016ecf8f169b8eac3117d --> | accepted |
| [`1007-invalid-utf8-text`](docs/java-port/contract-inventory.md?plain=1#L806) | P2-7 | A WebSocket text frame with invalid UTF-8 is closed with 1007 before the handler sees it. <!-- source-sha256:a381e358c014a3e6625d782526e8833e20a718da38efb5c8df4bf4d381fbe00b --> | documented |
| [`absolute-form-case-only-mismatch`](docs/java-port/contract-inventory.md?plain=1#L807) | P2-7 | When the request-line host differs from `Host` only in letter case, the request is served and a 403 body quotes the `Host` header. <!-- source-sha256:e47f72a63c925d596a267b2ecfe0f696527d6f129f324d35d43299c9fb652ba1 --> | documented |
| [`absolute-form-host-mismatch`](docs/java-port/contract-inventory.md?plain=1#L808) | P2-7 | A WebSocket request whose absolute-form host differs from `Host` gets a 400; Go serves it. <!-- source-sha256:5847f18f6e6b8d73c957c3acd49b77e99e7f77a4d7778ab2369aea00e666e5e6 --> | documented |
| [`client-violation-1byte-close-reserved-opcode`](docs/java-port/contract-inventory.md?plain=1#L809) | P2-7 | A 1-byte close payload or a reserved opcode closes with 1002, but with Tomcat's reason text. <!-- source-sha256:66f726000e719641b60fa757e24534a5732af82b9c157c1e280cdce079b09d6b --> | documented |
| [`client-violation-close-1005`](docs/java-port/contract-inventory.md?plain=1#L810) | P2-7 | A client close with code 1005 gets 1002 with an empty reason. <!-- source-sha256:81426d138e53014ce2765beaec7b5c91df1a9695e0c695e7cefdf7ffa3343d60 --> | documented |
| [`client-violation-empty-close`](docs/java-port/contract-inventory.md?plain=1#L811) | P2-7 | An empty client close is echoed as 1000 instead of an empty payload. <!-- source-sha256:7f4273708d345f326dbb8841b377cfe9c8824c668f034b5010c1739649ed9185 --> | documented |
| [`client-violation-invalid-utf8-close-reason`](docs/java-port/contract-inventory.md?plain=1#L812) | P2-7 | A close reason with invalid UTF-8 gets 1002 instead of an echo. <!-- source-sha256:10a2343b0f6be8631490b751abf03e75d70ba747050118c8bdd61203b88f669b --> | documented |
| [`client-violation-unmasked-frame`](docs/java-port/contract-inventory.md?plain=1#L813) | P2-7 | An unmasked client frame ends with a 1002 close instead of EOF. <!-- source-sha256:7235c340262f3dbd01448de512590879d3d616098abe97f766d55f9db6274750 --> | documented |
| [`close-ordering`](docs/java-port/contract-inventory.md?plain=1#L814) | P2-7 | Once the server starts closing, queued data frames are dropped; the close frame follows the frame in flight. <!-- source-sha256:8541bf6a676c82c7e7c8368746ea2147fc70fd71f248e2dbe36cf0084f0e3cbe --> | accepted |
| [`fragmentation`](docs/java-port/contract-inventory.md?plain=1#L815) | P2-7 | Text messages over 8,192 bytes arrive as continuation frames. <!-- source-sha256:c71d5a72ed99b5c57aee00742318535c2759aa7f557c6d50a5cdddc8b3ad1bc5 --> | documented |
| [`guarded-callbacks`](docs/java-port/contract-inventory.md?plain=1#L816) | P2-7 | Nothing: an unexpected server fault ends the connection with EOF, as in Go, never with a 1011 close. <!-- source-sha256:25ea02744c7f03fff23f3d2914cfc994b3cdf317eb8ccc4c1b6eaf7b0f689f4d --> | accepted |
| [`host-header-validation`](docs/java-port/contract-inventory.md?plain=1#L817) | P2-7 | Some `Host` values Go accepts, such as `stream_gateway:8081`, get a 400 page on the WebSocket endpoint. <!-- source-sha256:676ff7625dbd786d78bac5ae5a840f240819f53c5a27a9db445b8a23f0b5e1e7 --> | documented |
| [`lifecycle`](docs/java-port/contract-inventory.md?plain=1#L818) | P2-7 | When a WebSocket connection ends, its in-flight control-api calls are cancelled and its watchers stop within 1 s. <!-- source-sha256:a4bb8e1c2b5314a877154a1af0ec1d57ce2a1a50edad30c63291aad03e164cfa --> | accepted |
| [`no-interrupts`](docs/java-port/contract-inventory.md?plain=1#L819) | P2-7 | Nothing: an internal rule that keeps an interrupt from becoming a 1001 close. <!-- source-sha256:cb99393e3009a51b96fc4e2706fadce1bf920851416ad556cd7f362d7fbdcbc8 --> | accepted |
| [`reliable-high-water`](docs/java-port/contract-inventory.md?plain=1#L820) | P2-5 | Nothing: an internal queue measurement that only tests read; P5-5 removed it. <!-- source-sha256:310878843aa59449b2383138d610e8149d3d9f7a9bc7ca786aefcb1b70508708 --> | closed |
| [`RSV1-reason`](docs/java-port/contract-inventory.md?plain=1#L821) | P2-7 | An RSV1 frame closes with 1002, as in Go, but with Tomcat's reason text. <!-- source-sha256:1faa7bbc56bca9378691f64ef0559cdef069db8acb3f10abf909d18527417617 --> | accepted |
| [`session-close-timeout-tick`](docs/java-port/contract-inventory.md?plain=1#L822) | P2-7 | The wait for the client's close reply can run a little past 5 s. <!-- source-sha256:1455da561c70a204037f62f85e6b625be84731846ffc949f6df26a245b79e87d --> | documented |
| [`W5-a`](docs/java-port/contract-inventory.md?plain=1#L823) | P2-7 | The six 400 handshake rejections add `Connection: close`. <!-- source-sha256:0fa0d71f8a36318800cd0f8b1a116a1e18f3ffcc493ebd14a0ce776fcbb24445 --> | accepted |
| [`W5-b`](docs/java-port/contract-inventory.md?plain=1#L824) | P2-7 | An HTTP/1.0 handshake reply adds `Connection: close` and says `HTTP/1.1`. <!-- source-sha256:22c6041a01f6b1334842ccb7bc95892bb526d7761acbe9d0c07996e8f33c850a --> | accepted |
| [`W5-c`](docs/java-port/contract-inventory.md?plain=1#L825) | P2-7 | Handshake status lines carry no reason phrase, the 101 included. <!-- source-sha256:b406f192be95cdc4dc1b78d5d1e4e9f38e953e06ab67828e5f7659ce863a7477 --> | accepted |
| [`W5-header-name-case`](docs/java-port/contract-inventory.md?plain=1#L826) | P2-7 | The header is spelled `Sec-WebSocket-Accept` (header names are case-insensitive). <!-- source-sha256:c87e2789b0434cc3325d73da0b8d935e8f3eccb2ae595f8d10110002e61e65ea --> | accepted |
| [`writer-and-close-budget`](docs/java-port/contract-inventory.md?plain=1#L827) | P2-7 | After a 1013 or 1009 the close frame is sent within 5 s; other server-side aborts end without a close frame. <!-- source-sha256:721492d16793bbee204a2502c990007289265064c6c030d3d794cb09769b249d --> | accepted |
| [`ws-origins-invalid-utf8`](docs/java-port/contract-inventory.md?plain=1#L828) | P2-7 | A `WS_ORIGINS` pattern with invalid UTF-8 can match differently; valid patterns match Go. <!-- source-sha256:d55ca5cc9e3b7c8d07e480b2e1eb679ce939d515f8118f72092cd8f1b09718fb --> | documented |
| [`gojson-lone-surrogate`](docs/java-port/contract-inventory.md?plain=1#L829) | P2-7 | A lone surrogate in an outbound frame is written as `?` instead of U+FFFD. <!-- source-sha256:a0bc7287540a98c34b97ab10452822289145a09e7d89d371d0049b22b12a8d8e --> | documented |
| [`controlclient-4096-cut`](docs/java-port/contract-inventory.md?plain=1#L830) | P2-7 | A multi-byte character cut at the 4,096-byte error-body limit gives one U+FFFD instead of one per byte. <!-- source-sha256:aa52779e18f94943ebf30b6d2d7ebc791c10429324893bafeae4a045f16637b5 --> | documented |
| [`controlclient-connection-close`](docs/java-port/contract-inventory.md?plain=1#L831) | P2-7 | The gateway's calls to control-api send `Connection: close`. <!-- source-sha256:1c4525341638a58130cdc5f8434fc3e979617f9e6ff3cae58488bbb9dc3bf838 --> | documented |
| [`controlclient-error-text`](docs/java-port/contract-inventory.md?plain=1#L832) | P2-7, P3-13 | Error texts from the gateway's control-api client (console calls and, since P3-13, command lookups) are worded differently; whether a command is retired does not change. <!-- source-sha256:b4b763d14f806a3f30094a77bb1df161d8206dcfab1842afa045f11a5b9dd581 --> | documented |
| [`controlclient-get-resend`](docs/java-port/contract-inventory.md?plain=1#L833) | P2-7 | A GET whose fresh connection closes before the status line is sent once more; Go reports `EOF`. <!-- source-sha256:a9f587fa921cac6af1424f75ee687ebbba887214577326e5266941822d1dae1a --> | documented |
| [`controlclient-invalid-utf8-body`](docs/java-port/contract-inventory.md?plain=1#L834) | P2-7, P3-13 | Invalid UTF-8 in a control-api body relayed to the console, or in a command lookup reply, becomes U+FFFD, `payload` included. <!-- source-sha256:a2a758d532ed8ee38bdba3478103018ba2b8369927facd2facc996be946f6a83 --> | documented |
| [`controlclient-no-redirects`](docs/java-port/contract-inventory.md?plain=1#L835) | P2-7 | The gateway's control-api client does not follow 3xx redirects. <!-- source-sha256:cf8ce51d8dc3afbef0a397435fc27d60ceadf0e697f7064b8dfeb1bb8335614d --> | documented |
| [`controlclient-syntax-error-timing`](docs/java-port/contract-inventory.md?plain=1#L836) | P2-7, P3-13 | A syntax error in a control-api reply on a held connection (console bodies and command lookups) is reported at EOF, not at once. <!-- source-sha256:513b11633470aab25f818454031c8647ef89568d224dbb30e5accb1ff64f7b17 --> | documented |
| [`controlclient-trimspace`](docs/java-port/contract-inventory.md?plain=1#L837) | P2-7 | Error bodies have fewer kinds of whitespace trimmed. <!-- source-sha256:70cd420ef3c02af9e4ef27bbf147a1676c4cd2129f1845b53dea89e95cd4cc45 --> | documented |
| [`gojson-mapper-limits`](docs/java-port/contract-inventory.md?plain=1#L838) | P2-7 | Before P3-4 a console payload with a number over 10,000 digits got an error frame (the long-key and surrogate parts were fixed in phase 2); numbers up to the body cap now decode. <!-- source-sha256:65b42f06c6d0530a754bdadc4c9f350396ce0cb580a35cb240b2e77f1de3f3a2 --> | closed |
| [`undecoded-device-ids`](docs/java-port/contract-inventory.md?plain=1#L839) | P2-7 | Nothing: the input that differs cannot reach this code in the gateway. <!-- source-sha256:60acae4ba88d367b1b4c05fe300530bb5354c2021e30b4c16526e4c821671399 --> | documented |
| [`W1-watch-narrowing`](docs/java-port/contract-inventory.md?plain=1#L840) | P2-7 | Nothing at run time: intermediate `command.status` frames are compared by lifecycle order, not timing. <!-- source-sha256:9bc5caba65dca52f21e0a16eaa02b0d8e077a284b8c3332aeb3d755544e6c5b7 --> | accepted |
| [`dispatcher-store-bounds`](docs/java-port/contract-inventory.md?plain=1#L841) | P3-3 | The dispatcher's `/readyz` answers 503 after at most 35 s on a hung store, and startup against a silent PostgreSQL exits after about 10 s instead of about 121 s. <!-- source-sha256:6470b5ccda9df2e1eafcbeeb1c6cfed68507bf2c8428c54d1c7eaa4337093587 --> | documented |
| [`http-head-above-64kib-dispatcher`](docs/java-port/contract-inventory.md?plain=1#L842) | P3-10 | A dispatcher request head over 64 KiB gets a 400 page and a close; Go serves heads up to 1 MiB + 4 KiB, then answers 431. <!-- source-sha256:dce7622417fbd2281e5076be0cf0dbc65d67af3338d7c24567ebbc60edf7c953 --> | accepted |
| [`liveness-delete`](docs/java-port/contract-inventory.md?plain=1#L843) | P2-6 | Nothing: the gateway's alive key is still removed with compare-and-delete on stop. <!-- source-sha256:fbbb88eb9f80e834436a4a3e4c1a02fe8396aa1fcd5c94892184c8a8dd65df3f --> | accepted |
| [`mapper-repeated-object-keys`](docs/java-port/contract-inventory.md?plain=1#L844) | P3-4 | Nothing from FleetRelay's own writers: a repeated key in a stream or outbox payload replaces the earlier value where Go decodes into it. <!-- source-sha256:38b5b0ffc0be4c9bba6fc7c8a25a9c59ca30cc7b70bc3ecb344ceaf2944a9c09 --> | documented |
| [`redis-keys-gatewayalive-javadoc`](docs/java-port/contract-inventory.md?plain=1#L845) | P2-6 | Nothing: the Redis command matches Go; only a code comment differs. <!-- source-sha256:e1175f4a5396074f1ac39fb63b5732a6abd29e4764ca033a7fec93408d71bb31 --> | accepted |
| [`consumer-read-backoff`](docs/java-port/contract-inventory.md?plain=1#L846) | P2-6 | Only a non-timeout Redis stream read error triggers Java’s backoff, starting at 100 ms and doubling to 1 s. A timeout resets the delay without sleeping. Go continues without sleeping after either error. <!-- source-sha256:87d619a0aa78bfe28e9b80081f70718f48c1c95673e5b825553c590cca2a30e8 --> | accepted |
| [`getcommand-body-limit`](docs/java-port/contract-inventory.md?plain=1#L847) | P3-13 | Before P3-13 a terminal command whose control-api reply exceeded 1 MiB stayed pending in the gateway's stream; it is now retired as in Go. <!-- source-sha256:78161c7ef69a850797870ffba3ecc49b464f59515301ff9bce12a2e280678b60 --> | closed |
| [`no-lettuce-command-retry`](docs/java-port/contract-inventory.md?plain=1#L848) | P2-6 | A Redis command cut off by a dropped connection fails instead of being retried up to 3 times. <!-- source-sha256:363c64cfb8517c7a38e9a776e80f2a8588d247bbf3c83c4c71374b25ae9865bb --> | accepted |
| [`null-command-delivery-entry`](docs/java-port/contract-inventory.md?plain=1#L849) | P2-6 | Before P3-5 a `null` command entry written by a foreign writer could stall routing of the entries behind it; it is now handled as in Go. <!-- source-sha256:1541ae0cc58f07d094015a89f5a9df623acdcf34ded5ffe6de0c320061f056d8 --> | closed |
| [`redis-retry-backoff-midpoint`](docs/java-port/contract-inventory.md?plain=1#L850) | P2-3 | With Redis unreachable a 503 takes a median of about 101 ms instead of about 150 ms. <!-- source-sha256:a1cb50e62d410d78d0daf4e8ad4045356a8eedf0b682ee24382144f51df3ae0c --> | documented |
| [`shared-redis-connection`](docs/java-port/contract-inventory.md?plain=1#L851) | P2-4 | A dispatcher Redis call made while the connection is being dialled fails at once instead of using another connection. <!-- source-sha256:f3bf8ba84887aa93b7605c4574fdf38b115ba8b329e5916fea9766b0eeea203b --> | accepted |
| [`xgroup-case-in-diff`](docs/java-port/contract-inventory.md?plain=1#L852) | P2-6 | Nothing: Redis receives the same command, with the command words in upper case. <!-- source-sha256:37c56b09cd1c14e3ca9485c025e052bcdd240792d36eee25063b7739bee641d4 --> | accepted |
| [`xreadgroup-xautoclaim-activate-ping`](docs/java-port/contract-inventory.md?plain=1#L853) | P2-6 | Redis sees the same reads with options in another order and without one activation `PING`. <!-- source-sha256:87c06d23e9f9da1d6bb12d570d201f862255610ba2979c040284d2d10beef4cc --> | accepted |
| [`generation-java-long`](docs/java-port/contract-inventory.md?plain=1#L854) | P2-5 | Nothing: every session generation the schema allows fits a Java `long`. <!-- source-sha256:bd34cf97f3edfa99a0671997a565c9fe8e8e00e4bc70a9a3d05dc7f31102d61c --> | documented |
| [`store-pool-internals`](docs/java-port/contract-inventory.md?plain=1#L855) | P3-3 | Nothing: connection-pool validation, socket-factory wrapping, and a 4 s instead of 2 s bound on the dispatcher's leadership statements over a frozen TLS connection. <!-- source-sha256:7644355708e4270178d639c728f5e51adf27a5763ddc4622e984cb61b8a6cb45 --> | documented |
| [`cold-jvm-latency`](docs/java-port/contract-inventory.md?plain=1#L856) | P2-8 | A device simulator's first gateway contact comes 2.4 to 5.4 s after start instead of about 1 s, and its first ACK is slower. <!-- source-sha256:c8ce574ee01563f217c64a1bbc1dd225b794cee5ce4aa8b3614dbab4b9f9d099 --> | documented |
| [`D-3`](docs/java-port/contract-inventory.md?plain=1#L857) | P2-3 | A client disconnect does not cancel a create: it commits, and a retry with the same key replays with 200. <!-- source-sha256:c23a99db4b02d473a0ef8e2ee532ba06fa3de3b9701c9c42507323184c062e3a --> | accepted |
| [`D-30`](docs/java-port/contract-inventory.md?plain=1#L858) | P2-3, P3-3 | Store-backed requests give up after 35 s (500, or 503 during a presence lookup) where Go waits for the client: counted from the handler start on the two routes that also look up presence, and from each store call's start on the other store routes since P4-6. Startup against a silent PostgreSQL exits after about 10 s instead of about 121 s. P4-7 found the bound's throughput cost on the routes P4-6 unwrapped within its measurement noise on 1 and 2 CPUs. <!-- source-sha256:d399de775cb562529a780fc249cba50faef58d28ad502d36dc84c78a4dd839b5 --> | accepted |
| [`D-22`](docs/java-port/contract-inventory.md?plain=1#L859) | P2-3 | Before P3-2 a keyword/value `DATABASE_URL`, a password from `PG*` variables and `postgres:///db` with `PGHOST` were not supported; they now open the database pgx would open. <!-- source-sha256:e1ebfd8d39043e14408c293fa0430966994172169b9e13b5078689a822335006 --> | closed |
| [`P3-2-D1`](docs/java-port/contract-inventory.md?plain=1#L860) | P3-2 | A `DATABASE_URL` whose host is a Unix socket directory stops startup with an error naming `host`; Go connects over the socket. <!-- source-sha256:15822e01936e239fabeb6c01a88bb62b4225d8e7ab00e5c37f909e9f330a7cea --> | accepted |
| [`P3-2-D2`](docs/java-port/contract-inventory.md?plain=1#L861) | P3-2 | An explicit `passfile` or `PGPASSFILE` stops startup with an error naming `passfile`; Go reads the password from it. <!-- source-sha256:9b480ae150e763830a959f6fca6bdc4d663aa3ac374d1718230d986db48e2e95 --> | accepted |
| [`P3-2-D3`](docs/java-port/contract-inventory.md?plain=1#L862) | P3-2 | An empty password with an existing default passfile stops startup with an error naming `passfile`; Go reads the password from the file. <!-- source-sha256:4395673221ae82dbc90a06015e9843065d6a1bf5c89b4321950fc306160159a5 --> | accepted |
| [`P3-2-D4`](docs/java-port/contract-inventory.md?plain=1#L863) | P3-2 | A `service` or `PGSERVICE` setting stops startup with an error naming `service`; Go merges the service file. <!-- source-sha256:ee9020e7b32c15d9be341d76d5ffe4dd127d19887124ba27d0756ee4e8b63020 --> | accepted |
| [`P3-2-D5`](docs/java-port/contract-inventory.md?plain=1#L864) | P3-2 | A `servicefile` or `PGSERVICEFILE` setting stops startup with an error naming `servicefile`; Go accepts it when no service name is set. <!-- source-sha256:533ca9616a97c6ad3fd3b17ce88f305d025d62993b2d09c5267ef29fa39aa6bb --> | accepted |
| [`P3-2-D6`](docs/java-port/contract-inventory.md?plain=1#L865) | P3-2 | An `sslsni` setting stops startup with an error naming `sslsni`; Go applies it. <!-- source-sha256:c58a6aaa0b34b4e76e6726724fc4b821695fe39aa6f3a74a9b19048c97797bfa --> | accepted |
| [`P3-2-D7`](docs/java-port/contract-inventory.md?plain=1#L866) | P3-2 | A `krbspn` setting stops startup with an error naming `krbspn`; Go uses it for GSSAPI. <!-- source-sha256:cb345c527213f5e6bd7130429546b70f5a986575c9de40f9166cb530ce6877f5 --> | accepted |
| [`P3-2-D8`](docs/java-port/contract-inventory.md?plain=1#L867) | P3-2 | A `krbsrvname` setting stops startup with an error naming `krbsrvname`; Go uses it for GSSAPI. <!-- source-sha256:763dab40973ecb51a4e743781f3b7eba46cd4018960f3b0aa471b6a86e829954 --> | accepted |
| [`P3-2-D9`](docs/java-port/contract-inventory.md?plain=1#L868) | P3-2 | A `statement_cache_capacity` setting stops startup with an error naming it; Go applies it. <!-- source-sha256:5b48521a97dc10001490a90ceeb54101df7db9623da6b4da410270f1c3a5f02c --> | accepted |
| [`P3-2-D10`](docs/java-port/contract-inventory.md?plain=1#L869) | P3-2 | A `description_cache_capacity` setting stops startup with an error naming it; Go applies it. <!-- source-sha256:56efd0292ba53c3e2396853ffc0b8abf3d64ce4c98f736ddb5f5f9d3e402ef40 --> | accepted |
| [`P3-2-D11`](docs/java-port/contract-inventory.md?plain=1#L870) | P3-2 | A `default_query_exec_mode` setting stops startup with an error naming it; Go applies it. <!-- source-sha256:12652122b313cdbb924364930558b14fe6012c8c07f9a648146037b5622fe478 --> | accepted |
| [`P3-2-D12`](docs/java-port/contract-inventory.md?plain=1#L871) | P3-2 | A `DATABASE_URL` with several hosts stops startup with an error naming `host`; Go tries the hosts in order. <!-- source-sha256:25c2c9556d0b63d977b78fb61194e8a42852b7b2cb98aa1abd8d236c69504ef9 --> | accepted |
| [`P3-2-D13`](docs/java-port/contract-inventory.md?plain=1#L872) | P3-2 | `sslrootcert=system` stops startup with an error naming `sslrootcert`; Go verifies against the system certificate pool. <!-- source-sha256:35e4b26ee35dccde8d527fa129afcfe628df8196c6864b337fc5f24bba721e0f --> | accepted |
| [`P3-2-D14`](docs/java-port/contract-inventory.md?plain=1#L873) | P3-2 | A client certificate and key (`sslcert` and `sslkey`, or the default pair in the home directory) with TLS on stop startup with an error naming them; Go presents the certificate. <!-- source-sha256:c4c03f6937b88dab711380f3f93b9306e13278607a029c396a6590e9916399a2 --> | accepted |
| [`P3-2-D15`](docs/java-port/contract-inventory.md?plain=1#L874) | P3-2 | `target_session_attrs` `primary`, `standby` or `prefer-standby` stops startup with an error naming it; Go picks the server by its recovery state. <!-- source-sha256:8dd5c9ccff229034f83f859ed7bcdbe532e78fcc9491e12970edff792e31fb97 --> | accepted |
| [`P3-2-D16`](docs/java-port/contract-inventory.md?plain=1#L875) | P3-2 | An empty user stops startup with an error naming `user`; Go does not connect either, because the server refuses the startup. <!-- source-sha256:bc86ef8abf7500371f890cf8147605e2b9c88989d7637a3ee7a16af969fb01d2 --> | accepted |
| [`P3-2-D17`](docs/java-port/contract-inventory.md?plain=1#L876) | P3-2 | A `timezone`, `client_encoding` or `DateStyle` runtime parameter (also from `PGTZ` or inside `options`), or an `application_name` set only inside `options`, stops startup with an error naming it; Go sends it to the server. <!-- source-sha256:e7723722f98bb3f6d54f085570964d6fcc3a490b1be7a33e8587d9e900cec812 --> | accepted |
| [`P3-2-D18`](docs/java-port/contract-inventory.md?plain=1#L877) | P3-2 | A runtime parameter name that is empty or contains `-`, `=`, a backslash or white space stops startup with an error naming it; Go sends it as it is. <!-- source-sha256:3d59d2174402d778111e4baa940a7ea1ba39f49866dee0cd74269b76ab87196b --> | accepted |
| [`P3-2-D19`](docs/java-port/contract-inventory.md?plain=1#L878) | P3-2 | Go preserves the supplied host and database when parsing the connection string. If JDBC cannot reproduce either value (for example, host `a/b`), Java fails at startup and names the affected setting. <!-- source-sha256:150f1ce393c4dcc6788f834a4258c2fe3b02d64bdc65f8f50ea1d0208afb0ce5 --> | accepted |
| [`P3-2-D20`](docs/java-port/contract-inventory.md?plain=1#L879) | P3-2 | Percent-escapes in `DATABASE_URL` that decode to bytes that are not UTF-8 stop startup; Go keeps the bytes. <!-- source-sha256:07434996c56c1d910ca7cc5976be3f0144ecbfefc070e52a14b181349915337d --> | accepted |
| [`P3-2-D21`](docs/java-port/contract-inventory.md?plain=1#L880) | P3-2 | A `jdbc:postgresql:` `DATABASE_URL` is passed to the driver, with Go's subject-alternative-name check when it resolves to `verify-full`; Go rejects it. No deployment uses this form. <!-- source-sha256:0b1b8d334b5a3cf7e9297d0b7f75ff2ca87b94c2b065f3f5564d717d6da7dad9 --> | documented |
| [`P3-2-D22`](docs/java-port/contract-inventory.md?plain=1#L881) | P3-2 | `sslmode` `verify-ca` or `verify-full` with no `sslrootcert` and no `root.crt` in the home directory stops startup with an error naming `sslrootcert`; Go verifies against the system certificate pool. <!-- source-sha256:862dabbec63d99821578ec2c8a7089d3a210c7043184f9e7ce5c8bdf3c9550c9 --> | accepted |
| [`P3-2-D23`](docs/java-port/contract-inventory.md?plain=1#L882) | P3-2 | The driver's default client pair (`postgresql.crt` with `postgresql.pk8`) with TLS on stops startup with an error naming `sslcert`; Go presents no client certificate then. <!-- source-sha256:c116f9fabe1cf4ba6185c09ada2a9d9c38db34070d7a8b2e1052926a1734d7f8 --> | accepted |
| [`P3-2-D24`](docs/java-port/contract-inventory.md?plain=1#L883) | P3-2 | A `connect_timeout` above 2,147,483 seconds stops startup with an error naming `connect_timeout`; Go accepts it. <!-- source-sha256:27e0141a8a6f6ff59b6d1f560348c6604d4dcf217a849d889c39b5af9e483dd3 --> | accepted |
| [`verify-full-common-name`](docs/java-port/contract-inventory.md?plain=1#L884) | P3-2, P4-12 | Before P4-12, in `verify-full`, Java connected to a PostgreSQL server whose certificate names the host only in its common name; it now checks the subject alternative names only and refuses such a server, as Go does. <!-- source-sha256:07de1c5fb6cf01e8dc24f6517ba97202542c6f266e8848def77b26539d4d1905 --> | closed |
| [`env-bytes-fail-closed`](docs/java-port/contract-inventory.md?plain=1#L885) | P2-8 | device-sim exits 1 at start when `DEVICE_JOURNAL_PATH` or `DEVICE_ID` is not valid UTF-8. <!-- source-sha256:aa949d5e41a69146f1bd8281291d03b4b5cb004ce1b0e5dedd61b4ca8edd76a5 --> | accepted |
| [`environ-fallback-fail-closed`](docs/java-port/contract-inventory.md?plain=1#L886) | P2-8 | Without a readable `/proc/self/environ`, device-sim refuses a journal path or a non-ASCII `DEVICE_ID`. <!-- source-sha256:8039ad94f26a1e06e03fee39507a46b0f5b151be69ba66d79027f633413099db --> | documented |
| [`fat-jar-listen-addresses`](docs/java-port/contract-inventory.md?plain=1#L887) | P2-6 | Nothing: `HTTP_ADDR` and `GRPC_ADDR` are read the same way through another Spring hook. <!-- source-sha256:b3b33f45b5445645d2db55b76d1d0526d559544f44a6596d39d4da8193242fd0 --> | documented |
| [`launcher-repeated-env`](docs/java-port/contract-inventory.md?plain=1#L888) | P2-3 | The local launcher script keeps the last copy of a repeated variable; the image keeps the first, as Go does. <!-- source-sha256:915021d2920f7394f529aa2337ad70b30ef7ceb38a9a23efd6cdd60073fce2e8 --> | documented |
| [`eintr-not-retried`](docs/java-port/contract-inventory.md?plain=1#L889) | P2-8 | An interrupted system call while the journal is saved fails closed instead of being retried. <!-- source-sha256:0245ae4b2140782823f12f9790981236d0d992b34c504e903c0e5b82513836c2 --> | accepted |
| [`executed-key-name-length`](docs/java-port/contract-inventory.md?plain=1#L890) | P2-8 | A journal `executed` key over 50,000 bytes is refused. <!-- source-sha256:e6e728e57e5a6b0870e86014fa2895b5c39be914ab187bf3b57b350c9300d5d8 --> | accepted |
| [`ill-formed-utf8-rejected`](docs/java-port/contract-inventory.md?plain=1#L891) | P2-8 | A journal file with ill-formed UTF-8 is refused; Go substitutes U+FFFD. <!-- source-sha256:6ecf6644380f14eac7140ffc9acda077672a86e600eaac8530276aa7785a2b20 --> | accepted |
| [`jackson-error-text`](docs/java-port/contract-inventory.md?plain=1#L892) | P2-8 | Type-mismatch errors for a bad journal are worded differently; accept versus reject matches. <!-- source-sha256:800c1547900c19d28a12bab42c282d25cf6c7f79c0574f739ecfbec2c49564ef --> | accepted |
| [`journal-syntax-error-text`](docs/java-port/contract-inventory.md?plain=1#L893) | P2-11 | Nothing now for syntax errors; type-mismatch texts still differ (jackson-error-text). <!-- source-sha256:fe2af26ea8546692a9d6265d2d2192b3cdb9658b2597df23fe669e400b745f07 --> | closed |
| [`non-amd64-fails-closed`](docs/java-port/contract-inventory.md?plain=1#L894) | P2-8 | device-sim with a journal path exits 1 on a non-amd64 JVM; memory-only mode runs anywhere. <!-- source-sha256:3897b517716867a865635dff39d80f9b3839d8662a4d8aabd5c8010107d21e38 --> | accepted |
| [`oneof-message-remerge`](docs/java-port/contract-inventory.md?plain=1#L895) | P2-8 | A payload that repeats a oneof message member after another member can parse, fingerprint and acknowledge differently. <!-- source-sha256:decfdfa658275119934cc14bce68104f561c7aac6d152dc71993696d25b8f236 --> | accepted |
| [`A6`](docs/java-port/contract-inventory.md?plain=1#L896) | P2-8 | Nothing now: journals with lone-surrogate escapes are accepted, as in Go. <!-- source-sha256:c17df43845a5f7e0400375412da05665cfc15c449c8a3a7e2a513b24ac92a644 --> | closed |
| [`persist-error-path-text`](docs/java-port/contract-inventory.md?plain=1#L897) | P2-8 | Journal save errors spell an unclean `DEVICE_JOURNAL_PATH` (a doubled `/`, a `/./`) differently. <!-- source-sha256:9cdafe8723bdc3317e84d8fc938a26a363a394d91f786057b832d408a6a1b042 --> | documented |
| [`quote-unicode-version`](docs/java-port/contract-inventory.md?plain=1#L898) | P2-8 | `unknown field` errors write code points added in Unicode 15.1 and 16.0 raw instead of escaped. <!-- source-sha256:d376a3e092bef2b950e58282d481db043b78adca094e5e0782719ca6fc993424 --> | documented |
| [`unknown-proto-fields-reencoded`](docs/java-port/contract-inventory.md?plain=1#L899) | P2-8 | A command carrying unknown protobuf fields gets a different fingerprint. <!-- source-sha256:2960c8fbee4b4adfa9c03ce015c764dfa122204b87ee0efffc4e5a4d55639f16 --> | accepted |
| [`close-1005-empty-close`](docs/java-port/contract-inventory.md?plain=1#L900) | P2-9 | On an empty server close the probe would send no echo; no scenario sends one. <!-- source-sha256:d59cff22fde6b3b5a48b371c0d5c4abb6abb446270d18ddad0a89410f39bdea2 --> | documented |
| [`live-second-device-sim`](docs/java-port/contract-inventory.md?plain=1#L901) | P2-9 | Nothing in the probe: the comparison harness starts a second simulator for the device the probe uses. <!-- source-sha256:58dd950d5f51d69cd7a4bb1a2db5b0a030848c7dd43759b10a416b11469c0349 --> | accepted |
| [`read-limit-fragment-count`](docs/java-port/contract-inventory.md?plain=1#L902) | P2-9 | Nothing for one oversized frame; a message split into fragments that each stay under the limit is not exercised. <!-- source-sha256:4509597d801c0f82354262f765b432a31e716439ad4efafde81473bd5dd95b96 --> | documented |
| [`inbound-queue-full-latency`](docs/java-port/contract-inventory.md?plain=1#L903) | P2-9 | The probe can report `inbound queue full` after 256 queued messages; Go has no such queue. <!-- source-sha256:282b884623f36a23bb72cbe63f3653b4212ca50e52d489f25505fb59cfaa60b5 --> | documented |
| [`stderr-dial-403-text`](docs/java-port/contract-inventory.md?plain=1#L904) | P2-9 | On a refused handshake the probe's stderr text differs; both contain `failed to WebSocket dial` and exit 2. <!-- source-sha256:686786ac5cee28bbb8d8669d431c3b37f8f69f71aee5243457fa2c3f50781cb3 --> | accepted |
| [`stderr-one-line`](docs/java-port/contract-inventory.md?plain=1#L905) | P2-9 | Probe failures print one stderr line without a panic stack; exit code 2 matches. <!-- source-sha256:455849300d323959927e2a08538670b1a417723e553fdf85a0308a6e5c7d74e1 --> | accepted |
| [`stderr-server-close-text`](docs/java-port/contract-inventory.md?plain=1#L906) | P2-9 | On a server close the probe's stderr lacks Go's panic prefix; the close payload matches. <!-- source-sha256:54957fb0d8a7c69ae320f6644bbdb11f776e7aee7015e588ec1f506009ee04cd --> | accepted |
| [`stderr-timeout-text`](docs/java-port/contract-inventory.md?plain=1#L907) | P2-9 | On a timeout the probe's stderr lacks Go's panic prefix; exit code 2 matches. <!-- source-sha256:789ff3b7ebd700179d13a4db380a2900a562f22113ac1baee78ec12f2c660782 --> | accepted |
| [`stderr-too-big-text`](docs/java-port/contract-inventory.md?plain=1#L908) | P2-9 | On an oversized message the probe prints one line; both contain `message too big` and exit 2. <!-- source-sha256:dac7cdbb66f83dcc0fe026931c98bd8c116a1eea5ab3580d71cfad9d218f4133 --> | accepted |
| [`too-big-no-close-1009`](docs/java-port/contract-inventory.md?plain=1#L909) | P2-9 | On an oversized message the probe writes no 1009 close frame. <!-- source-sha256:53ed8a718051f864e459d509858ac73dbc84d89ac64739ef989261c91078d0d7 --> | accepted |
| [`WSPROBE_URL`](docs/java-port/contract-inventory.md?plain=1#L910) | P2-9 | The probe accepts `WSPROBE_URL` to change the dial URL; unset or empty keeps Go's default. <!-- source-sha256:e6b90aebc086ce1746472d88c80eefd6ffe2775a81f7b23118aaca2b1a00f0d3 --> | accepted |
| [`D-6`](docs/java-port/contract-inventory.md?plain=1#L911) | P2-3 | Startup failure log texts are Java's; exit code 1 matches. <!-- source-sha256:834c8b486309de81324bb1f21113591f33918b415f6ad3955179edd73c0ca575 --> | documented |
| [`exit-latency`](docs/java-port/contract-inventory.md?plain=1#L912) | P2-8 | SIGTERM or SIGINT to exit takes about 364 ms instead of a few milliseconds; exit code and journal match. <!-- source-sha256:8c583513ec646d786a0a3a7d24135ba45afa6e171d1ccd1e8de10c385f95d7e2 --> | documented |
| [`go-panic-exit-status`](docs/java-port/contract-inventory.md?plain=1#L913) | P2-2 | Where Go exits 2 on a panic, the shared runtime exits 1; the dispatcher and gateway keep exit 2 where Go has it. <!-- source-sha256:c62e253903863f8a1c47eb858a9c62d06aa9d19ddd2615a40e22cb3a3644ba51 --> | documented |
| [`goroot-zoneinfo-fallback`](docs/java-port/contract-inventory.md?plain=1#L914) | P2-8 | When the host lacks a time zone's file, logs are in UTC. <!-- source-sha256:c2671c89678839a19c8d181057fac392aaa48f69f4279b20bbb9ac1fd2274231 --> | documented |
| [`grpc-error-text`](docs/java-port/contract-inventory.md?plain=1#L915) | P2-8 | device-sim's `device disconnected` error text is grpc-java's, and an empty gateway address fails when the channel is built. <!-- source-sha256:865b4e0c18762098aeebc64ebad262d72e706c002636730e3d204e3dc4953204 --> | documented |
| [`pre-main-signal-window`](docs/java-port/contract-inventory.md?plain=1#L916) | P2-8 | A signal in the first moments after start, before `main` runs, exits 129, 130 or 143. <!-- source-sha256:4f925f1d70b7b365b987b73a3c83fe18e41c578a0e4d7b111634637eed60eb2b --> | documented |
| [`signal-inherited-sig-ign`](docs/java-port/contract-inventory.md?plain=1#L917) | P2-2 | A Java service started with SIGINT or SIGTERM ignored does not react to them (it prints a warning). <!-- source-sha256:55ba4c63f59f48f4dbf8158660402282335af05a5ffbd2072bae2e5923c93579 --> | accepted |
| [`signal-one-handle-per-process`](docs/java-port/contract-inventory.md?plain=1#L918) | P2-2 | Nothing: an internal rule of one signal handle per process. <!-- source-sha256:f4e868d731806dc7a3705d4908bd298df04d359e243b18d61031796428f2e66c --> | accepted |
| [`sigquit-thread-dump`](docs/java-port/contract-inventory.md?plain=1#L919) | P2-3 | SIGQUIT prints a thread dump to stdout and the process keeps running; Go dumps and exits 2. <!-- source-sha256:9af23aace36a8c25d6b8f08463e9b0f9a6e4696bcef636cb2237a1c53f3cb53a --> | documented |
| [`sigterm-exits-0`](docs/java-port/contract-inventory.md?plain=1#L920) | P2-6 | Nothing: the gateway exits 0 on SIGTERM and SIGINT, as Go does. <!-- source-sha256:cc641526bd9f1a6cf36872b6489f63deee056c181a52e015fc0d50d9f4085c32 --> | accepted |
| [`slog-badkey-null-message`](docs/java-port/contract-inventory.md?plain=1#L921) | P2-8 | Nothing today: a dangling log key would be dropped instead of written as `!BADKEY`; no call site has one. <!-- source-sha256:9a92b415b8ce46c8973ac4847b9642a03b657fe9e1953ae7827c66c9b0761f30 --> | documented |
| [`worker-throwable-exit-2`](docs/java-port/contract-inventory.md?plain=1#L922) | P2-4 | Any failure that escapes a dispatcher worker exits 2, after the workers stop and the leadership connection closes. <!-- source-sha256:b297084f134e878f419956a0b0415f16dae1e30dd50e6f1ae45f5ebe2da44ae8 --> | accepted |
| [`device-sim-image-healthcheck`](docs/java-port/contract-inventory.md?plain=1#L923) | P3-19 | The Java device-sim image has a Docker healthcheck that passes after the first accepted session; the Go image has none. No service contract changes. <!-- source-sha256:f195ac4975a2e76b59ee671d7ce301ef28668b19ecb3d5dad5a1799870bda9be --> | accepted |
| [`occupied-http-addr-exits-1`](docs/java-port/contract-inventory.md?plain=1#L924) | P2-6 | If its HTTP address is taken the gateway exits 1; Go keeps serving gRPC without HTTP. <!-- source-sha256:656b87b5800d1989015d534f29ec059aef8a3a827c1b214d7f30054f4a577ecf --> | accepted |
| [`F28`](docs/java-port/contract-inventory.md?plain=1#L925) | P2-7 | `"payload":null` on `lease.acquire` or `command.request` gets a `device_id is required` error frame and the connection stays open; Go drops it (1006). <!-- source-sha256:692a350888d02345b7f1b16a3eda45e44ce9f18d62c38576298da3fdc1048ee7 --> | accepted |
| [`alert-client-classpath`](docs/java-port/contract-inventory.md?plain=1#L926) | P2-6 | Nothing: a test-harness build detail. <!-- source-sha256:59cac5ca849cf4c7dc1e5cea0a3d94594a9fdcf1e66783f53e5a234f29a44b1d --> | accepted |
| [`d6-two-fresh-databases`](docs/java-port/contract-inventory.md?plain=1#L927) | P2-4 | Nothing: a test-harness detail. <!-- source-sha256:4bff8be606af90538fde4128a312fc2911216dd74397ed1643f0fc2ae62e003f --> | accepted |
| [`g1-transport`](docs/java-port/contract-inventory.md?plain=1#L928) | P2-6 | Nothing: a test-plan detail. <!-- source-sha256:e4265fd039b0325021297c4b5d17ddd09f63815ce237ecaf958df5d8f0cff24d --> | documented |
| [`go-helper-build-dir`](docs/java-port/contract-inventory.md?plain=1#L929) | P2-8 | Nothing: a test-tooling detail. <!-- source-sha256:cf5232d9ea3e513fb00a10d8a3f4ce8d042c33cef5dc7acee71ecb5599b05719 --> | accepted |
| [`grpc-netty-compile-scope`](docs/java-port/contract-inventory.md?plain=1#L930) | P2-6 | Nothing: a build-dependency detail. <!-- source-sha256:cfb78771b2a7076757d3032f4e2e308d6a0965705ef66186220d01dcc92dfdbc --> | documented |
| [`step-boundary-command-status`](docs/java-port/contract-inventory.md?plain=1#L931) | P2-6 | Nothing: comparison-harness ordering. <!-- source-sha256:c40bdd15178e520f2bb054185aab835c1f362d09f132202080a1ac60fce84ce9 --> | accepted |
| [`step-boundary-reconnect`](docs/java-port/contract-inventory.md?plain=1#L932) | P2-6 | Nothing: comparison-harness ordering. <!-- source-sha256:2b400ada78e3899a0e5497944463b744f3a74a2831aae345f2552206797eacf2 --> | accepted |
| [`three-routes-one-actor`](docs/java-port/contract-inventory.md?plain=1#L933) | P2-5 | Nothing: the layout of a concurrency test. <!-- source-sha256:37e29c7e02675a90023891294d282aea4e7cc8fecbcd4ee6337da6fd1e768067 --> | documented |
| [`FU-3`](docs/java-port/contract-inventory.md?plain=1#L934) | P2-3 (follow-up 3) | Before P3-5 a Unix-socket `REDIS_ADDR` (starting with `/`) worked in control-api but failed in the gateway and the dispatcher; all three now use the socket. <!-- source-sha256:22219580f00320b7d5896970a4d62c12952a93d034ff514327c70930e58b0cf0 --> | closed |
| [`tomcat-defaults-gateway`](docs/java-port/contract-inventory.md?plain=1#L935) | P2-3 (open question 2) | Before P3-10 gateway HTTP replies kept several Tomcat defaults that differ from Go (HEAD length, close rules, an early `100`, limits); they now match, except `http-head-above-64kib-gateway`, `http-503-closes-keepalive-dispatcher-gateway` and D-10. <!-- source-sha256:a25372fa70a4d41207fd09b493283a07cd43e9a5bd13e88b8ab29e4124c2db1e --> | closed |
| [`tomcat-defaults-dispatcher`](docs/java-port/contract-inventory.md?plain=1#L936) | P2-3 (open question 2) | Before P3-10 dispatcher HTTP replies kept Tomcat defaults that differ from Go (HEAD length, close rules, keep-alive and header limits); they now match, except `http-head-above-64kib-dispatcher`, `http-503-closes-keepalive-dispatcher-gateway` and D-10. <!-- source-sha256:5c27c18f29f7635df9bb58da1d7c15bac69836f8afdd8cece171c5c105d1dce8 --> | closed |
| [`it-no-jvm-race-detector`](docs/java-port/contract-inventory.md?plain=1#L937) | P2-10 | Nothing: the JVM has no race detector, so the integration test's race check can fire only on the Go run. <!-- source-sha256:e114c3a1f9ebc83f8c1a6e56700f0286003d2e69568ed2e1792ac00c370769ff --> | documented |

### Results

The performance phases fill this table; every cell stays pending until its phase's report is committed. The Go results earlier in this README stay where they are and are not repeated here.

| measurement | result |
|---|---|
| Closed-loop submission-to-acknowledgement p95 (4 devices x 25 commands, AB/BA pairs), Go and Java | pending (phase 4) |
| Closed-loop submission-to-acknowledgement p99, Go and Java | pending (phase 4) |
| Open-loop p99 at 100 device sessions, Go and Java | pending (phase 4) |
| Open-loop p99.9 at 100 device sessions, Go and Java | pending (phase 4) |
| Open-loop p99 at 1,000 device sessions, Go and Java | pending (phase 4) |
| Open-loop p99.9 at 1,000 device sessions, Go and Java | pending (phase 4) |
| Open-loop p99 at 5,000 device sessions, Go and Java | pending (phase 4) |
| Open-loop p99.9 at 5,000 device sessions, Go and Java | pending (phase 4) |
| Memory per device session, Go and Java | pending (phase 4) |
| CPU seconds per 1,000 commands, Go and Java | pending (phase 4) |
| Start to `/readyz`, Go and Java | pending (phase 4) |
| Garbage collector: G1 against generational ZGC (p99/p99.9, pauses) | pending (phase 5) |
| Threads: virtual against platform threads (memory per session, sessions before the p99 limit) | pending (phase 5) |
| Virtual-thread pinning: Java 21 against Java 25 | pending (phase 5) |
| Container memory: smallest configuration that passes the lab in 256 MiB | pending (phase 5) |
| Startup: plain JVM, CDS and AOT cache (start to `/readyz`, first command) | pending (phase 5) |
| JMH micro-benchmarks: Struct/JSON conversion, command fingerprint, outbound queue under contention | pending (phase 5) |
| Per-hop latency breakdown, accept to acknowledgement commit | pending (phase 6) |
| Candidate A: PostgreSQL LISTEN/NOTIFY wakes the dispatcher | pending (phase 6) |
| Candidate B: acknowledgement callbacks over pooled HTTP/1.1 keep-alive against HTTP/2 | pending (phase 6) |
| Candidate C: XREADGROUP block time, batch size and one reader per stream | pending (phase 6) |
| Terminal-command cache in control-api (hit rate, database queries per second, read p99) | pending (phase 7) |
| Gateway status polling with 1,000 observers, before and after the cache | pending (phase 7) |
| Status push over Redis pub/sub instead of polling (a design change, recorded separately) | pending (phase 7) |
| Short-TTL cache for `GET /v1/devices` | pending (phase 7) |

## Java service image

`deploy/docker/java-service.Dockerfile` builds one service module. The parent build names each jar `target/<artifactId>.jar`, and the image copies that file by its exact name (`java/<service>/target/<service>.jar`). The Docker lab builds the same images with `python3 scripts/build-docker-lab.py --image-set java`, tagged `fleetrelay-java-<service>:candidate`. The default image set remains Go.

`JAVA_TOOL_OPTIONS` in the image sets the memory caps for a 256 MiB / 1 CPU container and does not select a garbage collector. At one CPU the JVM's ergonomics select Serial. `JDK_JAVA_OPTIONS` supplies the only selector (for example `-XX:+UseG1GC`). A selector in both `JAVA_TOOL_OPTIONS` and `JDK_JAVA_OPTIONS` aborts the process with "Multiple garbage collectors selected". The `java` launcher does not expand `@argfiles` in `JDK_JAVA_OPTIONS`. Replacing `JAVA_TOOL_OPTIONS` drops the memory caps.

## Security boundary

Compose is a development environment. The browser sends a static development token in an `Authorization: Bearer ...` header for HTTP reads and in the WebSocket `authenticate` message. This Bearer syntax does not make the value a JWT: the Control API and Gateway compare it with configured static development tokens; internal identity headers require the shared internal token. These checks implement only the local development identity model. Internal callbacks use another static shared token. All of these flows use plaintext local HTTP/gRPC, and device identity is self-declared without mTLS. These controls are suitable only for an isolated workstation, not an untrusted network or production. A production deployment must add managed secrets, verified external identity and authorization, service authentication, TLS/mTLS certificates, strict origin controls, network policy, encrypted storage, and tested backup/restore.

## Evidence policy

The [2026-09-07 update](docs/market-review-2026-09-07.md), [retry ADR](docs/adr/018-outbox-retry-isolation.md), and [new verification report](docs/evidence/2026-09-07/report.md) extend the current scope. Existing volumes must run `migrations/apply.sql` through the Compose migrate service before starting the updated services; see the [runbook](docs/runbook.md#outbox-retry-isolation-2026-09-07).

The [2026-09-06 update](docs/market-review-2026-09-06.md), [delivery ADR](docs/adr/017-prototype-delivery-intents.md), and [executed evidence](docs/evidence/2026-09-06/report.md) document the current scope. The new Dispatcher is required to handle `command.delivery` rows; follow the ADR before rollback.

The performance numbers in the design are acceptance targets, not measured results. Benchmark reports must record the Git SHA, machine, OS, Go and container versions, full workload parameters, sample size, and raw output. Simulator and real-hardware results must remain clearly separated.

The [Docker lab report](docs/evidence/2026-09-07-docker/report.md) provides a separate
measured baseline/candidate comparison for the bounded follow-up pass, using four
simulated devices and resource-limited containers on one workstation. See
[ADR-019](docs/adr/019-local-docker-recovery-and-bounded-dispatch.md) and the
[reproduction guide](docs/runbook.md#isolated-docker-recovery-and-latency-lab).
