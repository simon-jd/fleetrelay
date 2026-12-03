# FleetRelay Local Operations Runbook

This runbook covers the partial Docker Compose prototype. It documents local measurements and fault exercises; it does not describe a production deployment or certify reliability, security, capacity, or complete observability. Failure behavior below is explicitly labeled either current behavior or a design acceptance target.

Current limitations: durable browser replay, production-grade command scheduling and UNKNOWN-outcome reconciliation, JWT verification, production authorization, service authentication, TLS/device mTLS, and Go OpenTelemetry instrumentation are not implemented. WebSocket reconnect, a fresh snapshot, live status updates, and any current-state polling are recovery aids, not an ordered or lossless event replay. Dispatcher outbox gauges, Prometheus scrapes/down alerts and Grafana provisioning have local execution evidence. Remaining dashboard series and the OTLP collector path are scaffolding.

## Service topology and health

| Service | Internal ports | Healthy when | Dependency failure behavior |
|---|---:|---|---|
| `control-api` | HTTP `8080` | `/healthz` reports liveness; `/readyz` checks PostgreSQL and configured Redis | PostgreSQL-backed mutations return errors when the database is unavailable |
| `gateway-a`, `gateway-b` | HTTP/WS `8081`, device gRPC `9090` | readiness reaches Redis and the Control API readiness endpoint | Connected streams end; the simulator rotates through its configured Gateway addresses and obtains a new session generation |
| `dispatcher` | configured metrics `8082` | `/healthz` reports liveness; `/readyz` checks PostgreSQL and Redis | Commands already committed with outbox rows remain in PostgreSQL |
| `device-sim` | none | configured device sessions are visible | rotates configured Gateways with bounded exponential reconnect delay; optional journal retains simulator results across restart |
| `postgres` | `5432` | `pg_isready` succeeds | no authoritative mutations are accepted |
| `redis` | `6379` | `PING` returns `PONG` | realtime transport pauses; durable state is unchanged |
| `otel-collector` | OTLP `4317`, `4318` | collector configuration loads and its endpoints listen | Go services do not currently emit OTLP application telemetry |
| `prometheus` | host `9092` | targets page reports configured scrapes | most application-specific metrics are not instrumented yet |
| `grafana` | host `3001` | UI loads provisioned dashboards | application correctness is unaffected |

Liveness means the process can answer. Production readiness must prove that the service can safely perform its authoritative role. The local Control API readiness check returns 503 on PostgreSQL failure; it does not certify managed failover or production routing safety.

## Start and verify

```bash
cp deploy/compose/.env.example deploy/compose/.env
docker compose --env-file deploy/compose/.env -f deploy/compose/docker-compose.yml up --build -d
docker compose -f deploy/compose/docker-compose.yml ps
curl --fail http://localhost:8080/readyz
curl --fail http://localhost:8081/readyz
curl --fail http://localhost:8083/readyz
curl --fail http://localhost:9092/-/ready
```

Prototype startup checks (not reliability evidence):

- Three devices are visible and converge to `ONLINE`.
- Both Gateways are healthy; each device is owned by exactly one current session generation.
- The Dispatcher process remains running while it polls the outbox.
- Prometheus reports the endpoints that expose placeholder process metrics as reachable.
- The Fleet Overview, Command Delivery, Connection Health, and Failure Injection dashboards are provisioned.

Inspect structured logs without following indefinitely:

```bash
docker compose -f deploy/compose/docker-compose.yml logs --since=10m control-api gateway-a gateway-b dispatcher device-sim
```

## Normal control acceptance walkthrough

This is the intended end-to-end demonstration, not a claim that every console, audit, status, and dashboard step currently works. Use it as an acceptance checklist while the prototype gaps listed above remain open.

1. Open <http://localhost:3000> and select `vacuum-floor-2`.
2. Acquire its 30-second control lease.
3. Send `PAUSE_TASK` using the console.
4. Verify the durable status sequence: `ACCEPTED`, `PENDING_TRANSPORT`, `DISPATCHED`, and `SUCCEEDED` or `FAILED`.
5. Verify that the Command Delivery dashboard shows the attempt and ACK latency.
6. Confirm the audit view associates the operator, device, lease epoch, command ID, and result without exposing the token.

A WebSocket response is not proof of device execution. Only a valid application ACK can transition a command to `SUCCEEDED` or `FAILED`.

## Failure demonstrations

Run one failure at a time against a healthy stack. The helper always attempts to restart the stopped service, including after interruption.

### Gateway failure and session fencing

```bash
sh scripts/demo-failures.sh gateway
```

The Docker lab verifies accepted-command recovery through a replacement Gateway. The broader design acceptance target remains:

- Connections on `gateway-a` close and affected devices briefly report offline or reconnecting.
- Devices reconnect through `gateway-b`; new sessions have a higher `session_generation`.
- A late send from Gateway A is rejected as a stale session.
- Durable browser events would resume using the last cursor; the current Gateway does not implement this replay path.
- 95% reconnect within 15 seconds is a target that must be measured, not assumed.

### Redis degradation

```bash
sh scripts/demo-failures.sh redis
```

The Docker lab verifies a queued command remains pending through a Redis pause and succeeds after recovery. The broader design acceptance target remains:

- Already accepted commands remain in PostgreSQL and may remain `PENDING_TRANSPORT`.
- New `REQUIRE_ONLINE` commands return `UNAVAILABLE` because presence cannot be trusted.
- No command is reported as dispatched merely because an outbox row exists.
- After Redis recovers, the Dispatcher republishes stable event and command identities; consumers deduplicate them.

### PostgreSQL fail-closed behavior

```bash
sh scripts/demo-failures.sh postgres
```

The Docker lab verifies readiness failure and retained-command recovery after a PostgreSQL SIGKILL. The broader design acceptance target remains:

- New leases, commands, and authoritative status transitions return unavailable.
- Redis data is not promoted to authoritative control state.
- After recovery, clients retry with the same idempotency key and obtain either the existing command or one new command.

Machine-readable results are stored in `docs/evidence/failures`. A `dependency_recovered: true` result verifies only that the stopped dependency became reachable again. The current prototype does not yet emit enough audit, replay, trace, and application-metric evidence to establish all correctness assertions.

## Alert response

### `FleetRelayTargetDown`

1. Identify the target and check its recent logs.
2. Check its direct dependencies before restarting it.
3. For a Gateway, expect clients to reconnect elsewhere. Do not manually rewrite session generations.
4. For Control API or PostgreSQL, preserve fail-closed behavior and avoid replaying operator requests with new idempotency keys.

### `FleetRelayOutboxBacklog`

1. Check Dispatcher health and PostgreSQL connectivity.
2. Check Redis health and `redis_consumer_lag`.
3. Compare oldest outbox age with command expiry times.
4. Restore the dependency; do not delete unpublished rows. Stable event IDs make republishing safe.

### `FleetRelayCommandAckP95High`

1. Compare Gateway queue depth, Redis lag, and device reconnect metrics.
2. Separate dispatch latency from device adapter latency.
3. Check whether a single slow device or client is causing pressure.
4. Preserve backpressure limits; do not make queues unbounded to hide latency.

### `FleetRelayTelemetryDropRateHigh`

Telemetry dropping can be intentional coalescing. Check per-device and per-topic rates against declared capabilities. It is an incident only if durable control traffic or critical alerts are affected.

## Troubleshooting

### Console says realtime connection is not ready

Check Gateway A health and its WebSocket upgrade logs. The Nginx console container proxies the exact `/ws` path to `gateway-a:8081`; clients reconnect and obtain current state, but cursor replay is not implemented server-side. `resume.complete` with zero replayed events is only a protocol acknowledgement. A snapshot or status poll must not be interpreted as proof that no intermediate transition was missed. Confirm `WS_ORIGINS` includes the exact console origin.

### Devices never become online

Check both Gateway readiness endpoints, then inspect simulator logs. The prototype uses insecure gRPC and a self-declared device ID; certificate SAN verification is a future mTLS requirement. Presence TTL does not replace a successfully created device session in PostgreSQL.

### Commands remain `PENDING_TRANSPORT`

Check Redis, Dispatcher, outbox age, current presence, the command's attempt count, lease validity, and latest device session. The retry worker scans once per second and uses a fixed three-second attempt deadline. It creates at most `MAX_DELIVERY_ATTEMPTS` attempts (default 3) for the same command; a command that is still `PENDING_TRANSPORT` at that limit receives no more attempts and remains pending until its command expiry changes it to `EXPIRED`. Do not directly update the command row, and do not infer execution from an attempt record: the attempt and delivery intent commit together, while Redis publication is a separate operation.

### Command reaches `ACK_TIMEOUT`

The worker redelivers a `DISPATCHED` command under the same `command_id` after an attempt deadline, using current Redis presence and a newly validated PostgreSQL attempt. At the configured attempt limit (default 3), or when the command expires after dispatch, it marks the command `ACK_TIMEOUT`. This is a bounded, fixed-interval mechanism: it has no exponential backoff, device execution-state query, or complete late-ACK audit/reconciliation workflow. Attempt and delivery intent creation are atomic in PostgreSQL. Redis publication is separate, so an attempt row alone is not delivery evidence. Execution remains unknown; do not create a new command or infer non-execution from a missing ACK.

### Development token is rejected

The console's token field uses a static development credential. HTTP requests carry it with Bearer syntax and WebSocket authentication carries the raw value, but it is not a signed or verified production JWT. Check the local `DEV_OPERATOR_TOKEN` configuration and avoid copying it into logs. The Gateway maps known development strings to an operator or viewer identity; the Control API and internal services rely on development identity headers/static shared tokens and plaintext transport. Never expose this stack to an untrusted network or treat these checks as a production security boundary.

### Grafana has no data

Open Prometheus targets at <http://localhost:9092/targets>. Verify service `/metrics` endpoints and collector ports. Dispatcher outbox gauges are real PostgreSQL observations; the local lab verifies four application scrape targets and the provisioned outbox panel queries through the Grafana API. ACK-latency and other uninstrumented panels can still be empty. Go processes do not emit OTLP traces.

## Backup, reset, and shutdown

This local topology persists PostgreSQL, Redis AOF, Prometheus, and Grafana in named Docker volumes. Stop without data loss:

```bash
docker compose -f deploy/compose/docker-compose.yml down
```

Before an intentional local reset, record any required evidence. The following command destroys all Compose-managed local state and is not recoverable unless separately backed up:

```bash
docker compose -f deploy/compose/docker-compose.yml down --volumes
```

Never use a reset as an incident recovery procedure. Correct recovery must start from durable PostgreSQL state and the outbox.

## Evidence capture

Every benchmark or failure report should include:

- Git SHA and whether the run used simulator or real hardware.
- CPU, memory, operating system, Go version, Docker version, and Compose version.
- Device, operator, subscription, telemetry, command-rate, duration, and adapter-latency parameters.
- p50, p95, p99, maximum, errors, reconnect distribution, and duplicate side-effect count.
- Raw output and failed acceptance thresholds; never rewrite a design target as a measured result.

## Delivery-intent regression checks (2026-09-06)

`make test-integration` starts dedicated PostgreSQL/Redis containers on loopback
ports 15439/16389, builds race-enabled service binaries, runs the transaction and
publication tests plus a four-process simulator smoke test, and removes only
those disposable test containers/data and temporary binaries. It requires Go
1.26.8+ and Docker Compose. Normal `go test` skips live tests when their explicit
environment variables are absent; CI sets `FLEETRELAY_REQUIRE_INTEGRATION=1` so a
missing dependency setting fails rather than silently skips.

To reproduce the full evidence set (also requires Buf and installed web dependencies):

```sh
docker compose -f tests/integration/compose.yml up -d --wait
export FLEETRELAY_TEST_DATABASE_URL='postgres://fleetrelay:integration-only@127.0.0.1:15439/fleetrelay_test?sslmode=disable'
export FLEETRELAY_TEST_REDIS_ADDR='127.0.0.1:16389'
python3 scripts/verify-delivery.py
docker compose -f tests/integration/compose.yml down --volumes
```

The evidence collector replaces files under `docs/evidence/2026-09-06/`; archive
them first if retaining a previous run. Its baseline negative control checks out
`84206e1` into a temporary directory; it never resets the working repository.

Inspect unresolved publication intents:

```sql
SELECT outbox_id AS delivery_id, aggregate_id AS command_id,
       payload->'attempt'->>'attempt' AS attempt, created_at
FROM outbox WHERE kind='command.delivery' AND published_at IS NULL
ORDER BY created_at;
```

A stable delivery ID can appear under multiple Redis Stream IDs after an ambiguous
XADD. Do not create an extra device attempt manually to clear that backlog.
The worker preflights stale/expired intents, retires them, and retries publication
of current intents. `published_at` is also used for retired intents, so it is not
an audit proof of device receipt. See [ADR-017](adr/017-prototype-delivery-intents.md)
for rollout/rollback compatibility and the remaining scheduler/permit limits.

## Outbox retry isolation (2026-09-07)

Upgrade existing volumes before starting the September 7 store/Dispatcher code:

```sh
docker compose --env-file deploy/compose/.env -f deploy/compose/docker-compose.yml run --rm migrate
```

The guarded `migrations/apply.sql` handles a fresh database and a prior migration-1
volume; rerunning it retains pending retry times. It runs in one transaction with
a migration advisory lock and a five-second lock acquisition limit. A lock timeout
fails the migration rather than starting services with a partial schema. This
procedure is for the local prototype, not a zero-downtime large-table migration.

The Dispatcher still permits one active process. After an XADD or completion
failure, the original row stays pending and receives a database-timed backoff.
Inspect without changing state:

```sql
SELECT outbox_id, kind, aggregate_id, publication_failures,
       created_at, next_publish_at, published_at
FROM outbox
WHERE published_at IS NULL
ORDER BY next_publish_at, created_at, outbox_id
LIMIT 100;
```

`publication_failures` counts transport/completion failures, not device attempts.
For a bad payload, investigate its writer and use logs with the outbox ID; do not
mark it published or delete it merely to silence an alert. For Redis outages,
restore Redis and let the existing UUID/payload retry. A commit-confirmation error
can mean Redis already accepted the message. Duplicate stream entries are allowed.

```sh
curl --fail http://localhost:8082/metrics
make test-integration
# Alert behavior, using the existing Prometheus version:
docker run --rm --network none --entrypoint /bin/promtool \
  -v "$PWD/deploy/observability:/rules:ro" prom/prometheus:v3.6.0 \
  test rules /rules/outbox-alerts.test.yml
```

The three outbox gauges are pending count, delayed-retry count and oldest pending
age. They include delayed rows; an empty due-work batch does not imply a drained
backlog. Metrics query errors return 503, making the Prometheus scrape fail. The
backlog and retry-waiting alerts are validated with promtool. Other dashboard
series such as ACK latency remain planned. `make test-integration` now also needs
`psql`, runs reversible migration checks and uses explicitly disposable services.

For rollback to September 6 code, stop the current Dispatcher and keep migration
2's columns. If reverting the schema, first stop all new-version Go services,
then apply `000002_outbox_retry.down.sql` transactionally; it preserves rows but
loses retry schedules/counts. Earlier rollback must also follow ADR-017. The tests
verify SQL rollback, not a live mixed-version release campaign. See
[ADR-018](adr/018-outbox-retry-isolation.md) and the
[verification report](evidence/2026-09-07/report.md).


## Isolated Docker recovery and latency lab

Use `tests/docker/compose.yml` for the measured follow-up, separate from the
operator-demo topology. It binds service ports to dynamic loopback ports and uses
only the `fleetrelay-evidence-lab` project. Application containers run as non-root
with a read-only root, dropped capabilities, no-new-privileges, a writable `/tmp`,
1 CPU and 256 MiB limits. PostgreSQL/Redis and per-device journals use named volumes.
The lab intentionally uses static local credentials and plaintext networking.

An exact pre-optimization working-tree archive is retained with the report's raw
artifacts; the older Git HEAD alone does not include the September 7 baseline.
Extract that archive to `/tmp/fleetrelay-baseline` and supply its `baseline`
subdirectory. Docker Engine/Compose v2 and Python 3 are required:

```sh
python3 scripts/build-docker-lab.py --baseline /tmp/fleetrelay-baseline/baseline
python3 scripts/verify-docker-lab.py --phase all --output /tmp/fleetrelay-docker-lab
# Inspect only this disposable project:
docker compose -p fleetrelay-evidence-lab -f tests/docker/compose.yml ps
```

The harness submits commands through REST and observes terminal results through
REST polling. For this fixture only it extends acquired lease deadlines to one
hour using SQL; command TTL is two minutes. Normal application lease defaults
remain unchanged. Reliability runs use real container SIGKILL/pause/restart,
real PostgreSQL/Redis and a synthetic device effect. The logical restore compares
row counts and ordered row-JSON hashes across seven core tables in another
local database. It is not PITR or a restore in another region.

Performance runs alternate AB/BA order across five pairs, recreate only the
Dispatcher, exclude four warm-up commands per device, and measure 25 commands
per device per run on four concurrent sequential clients. Baseline and candidate
use the same other services, simulator journals and resource limits. The report
compares the median of five per-run nearest-rank p95 values. This closed-loop
experiment is not a saturation test or production SLO assessment.

Archive output before another run (the harness overwrites same-named result
files). To finish or recover an interrupted experiment, inspect this project's
paused/stopped services and resume/recreate them. Once its evidence is archived,
the following removes **only the disposable lab state**, including journals:

```sh
docker compose -p fleetrelay-evidence-lab -f tests/docker/compose.yml --profile fault down --volumes
```

The [executed report](evidence/2026-09-07-docker/report.md) separates container,
simulator, hardware, cloud and production evidence. No hosting, cloud account,
physical device or production traffic is involved.

<!-- java-runbook -->
## Java implementation

The Java services are a Maven multi-module build under `java/`. Build them only through `java/scripts/mvn`, which selects a JDK at specification version 25 or newer (`java/scripts/mvn` lines 1-3 and 16-24). Passing `verify` to that script and leaving out `-DskipTests` runs the unit tests and the integration tests. The integration tests need Docker.

`scripts/build-docker-lab.py` with `--image-set java` builds four images from `deploy/docker/java-service.Dockerfile`: `fleetrelay-java-control-api:candidate`, `fleetrelay-java-stream-gateway:candidate`, `fleetrelay-java-dispatcher:candidate`, and `fleetrelay-java-device-sim:candidate` (`scripts/build-docker-lab.py` lines 4-6 and 11-14). Those are the image names in `deploy/compose/docker-compose.java.yml`. On a shared host, hold the lab lock `/tmp/frj-docker-lab.lock` while retagging these images. The lab runners require each running `fleetrelay-*` container to use the image id its tag resolved to (`java/scripts/labkit.py` lines 742-759; `java/scripts/lab-run` lines 24-26 and 248-258). The lock itself is `java/scripts/labkit.py` lines 3-4 and 46.

Environment variables, listen ports, `/healthz`, `/readyz`, and the Prometheus metrics are the Go services'. The names and responses are in `docs/java-port/contract-inventory.md` sections 2, 3, 4, 9, and 10. The Java compose file does not change them: its header says ports, environment, and healthchecks come from `deploy/compose/docker-compose.yml` unchanged (`deploy/compose/docker-compose.java.yml` lines 4-5).

```bash
java/scripts/mvn -B -DskipTests package
flock /tmp/frj-docker-lab.lock python3 scripts/build-docker-lab.py --image-set java --output build/docker-lab-java
docker image ls 'fleetrelay-java-*'
```

The compose demo stacks `deploy/compose/docker-compose.java.yml` on `deploy/compose/docker-compose.yml`. It binds fixed host ports, and it was not started on the shared build host. The up and down lines in the next block were checked with `config -q` only. The published host ports are 8080 (control-api), 8081 and 9090 (gateway-a), 8083 and 9091 (gateway-b), 8082 (dispatcher metrics), 3000 (console), 4317 and 4318 (collector), 9092 (Prometheus), and 3001 (Grafana) (`deploy/compose/docker-compose.yml` lines 70, 95, 118, 138, 186, 202, 212, and 226). The Java override does not change them. After a start, the checks are that "Start and verify" section, on the same ports and endpoints. The block copies `deploy/compose/.env.example` to the env file the Go section creates.

```bash
cp deploy/compose/.env.example deploy/compose/.env
docker compose --env-file deploy/compose/.env -f deploy/compose/docker-compose.yml -f deploy/compose/docker-compose.java.yml up --build -d
docker compose --env-file deploy/compose/.env -f deploy/compose/docker-compose.yml -f deploy/compose/docker-compose.java.yml down
```

`java/scripts/lab-run` wraps `scripts/verify-docker-lab.py` at `--phase reliability` and passes `--image-set` plus repeatable `--service` (`java/scripts/lab-run` lines 10-11 and 19-20). Each service is control-api, gateway-a, gateway-b, dispatcher, or device-sim, and each value is go or java.

The compose project is `frj-<label>`. The default output directory is build/<runner>/<label> (`java/scripts/labkit.py` lines 288-289): build/lab-run/<label> (`java/scripts/lab-run` line 18), build/lab-failover/<label> (`java/scripts/lab-failover` line 327), and build/console-e2e/<label> (`java/scripts/console-e2e` line 198). The attempt record is `run.json` (`java/scripts/lab-run` line 27; `java/scripts/labkit.py` lines 49-52). The host lock is `/tmp/frj-docker-lab.lock` (`java/scripts/labkit.py` lines 3-4 and 46). Cleanup runs on every exit path (`java/scripts/lab-run` lines 20-22, `java/scripts/lab-failover` lines 10-11, `java/scripts/console-e2e` line 27). Exit 0 is pass, 1 is a failed check, and 2 is a harness or setup error (`java/scripts/labkit.py` lines 18-19).

The attempt ledger defaults to `.local/state/frj-docker-lab/attempts.jsonl` in the account home directory recorded by the password database. A changed HOME environment variable does not move it (`java/scripts/labkit.py` lines 10-11 and 140-142). `--ledger` selects another file. A label that starts with `p3-` is reserved: it uses only that default ledger, it must be unique there, and its output stays under build/<runner>/ (`java/scripts/labkit.py` lines 11-12 and 145-158). Operators must not use a `p3-` label.

`java/scripts/lab-failover` passes only when every submission was accepted, every accepted command succeeded, at least one command crossed the failover, every device's newest session is on the surviving gateway, every command id is a key of that device's journal executed map, each device's simulated effect count grew by exactly the number of this run's command ids on that device, and the image provenance check passed (`java/scripts/lab-failover` lines 27-34).

`java/scripts/console-e2e` runs the demo topology with the override in `tests/e2e/docker-compose.override.yml`. That file publishes host ports 13000, 13001, 18080-18083, and 19090-19092 (lines 3-28). The runner refuses to start, exit 2, when one of those host ports is already in use (`java/scripts/console-e2e` lines 15-16). Unlike the compose demo, it was run on the shared build host: these fixed high ports are not the services' default ports, and the runner checks that they are free first.

Each runner refuses a label whose output directory already holds `run.json` or `result.json` (`java/scripts/labkit.py` lines 292-302), and a compose project `frj-<label>` that already has a container, network, or volume (`java/scripts/labkit.py` lines 698-701; `java/scripts/lab-run` lines 18-19). Pick a new label for each attempt. Transcripts of the commands in this section are in `docs/evidence/2026-12-03-java-runbook/`.

The next block runs the reliability phase on all Java images, then a mix: the image set is go, with gateway-b and device-sim overridden to java, so control-api, gateway-a, and dispatcher stay on the Go images.

```bash
java/scripts/lab-run --label rb-java --image-set java --build --ledger build/lab-ledger.jsonl
java/scripts/lab-run --label rb-mix --image-set go --service gateway-b=java --service device-sim=java --build --ledger build/lab-ledger.jsonl
```

Gateway failover with a Go gateway-a and a Java gateway-b. `--rest java` puts control-api, dispatcher, and the device simulators on the Java images (`java/scripts/lab-failover` lines 8-9).

```bash
java/scripts/lab-failover --label rb-failover --gateway-a go --gateway-b java --rest java --build --ledger build/lab-ledger.jsonl
```

Console end-to-end against the Java images.

```bash
java/scripts/console-e2e --label rb-console --image-set java --build --ledger build/lab-ledger.jsonl
```

An operator sees these differences from the Go services.

JVM and Spring start-up is slower than Go. `docs/java-port/phase2/P2-8.md` line 179 records, for device-sim on a loaded host, 1.26-3.97 s to the first slog line and a first gateway contact 2.4-5.4 s after spawn against Go's 1.01 s. The Java device simulator reaches its first accepted session later (`docs/java-port/phase3/P3-19.md` line 21). The device-sim image is healthy only after that session: the healthcheck tests `/tmp/fleetrelay-device-sim.ready`, with a start period of 120 s (`deploy/docker/java-service.Dockerfile` lines 94-100; `docs/java-port/phase3/P3-19.md` lines 84-88).

SIGTERM or SIGINT to process exit takes about 364 ms for device-sim, against 1-17 ms in Go, and the exit code is 0 (`docs/java-port/phase2/P2-8.md` line 180). control-api installs no signal handler, so SIGTERM ends it with exit 143 (`docs/adr/020-java-port.md` lines 244 and 329). In the JVM start window before main runs, SIGHUP, SIGINT, and SIGTERM exit 129, 130, and 143 (`docs/java-port/phase2/P2-8.md` line 37). Shutdown order is the order in `docs/adr/020-java-port.md` lines 239-244.

The dispatcher holds one extra PostgreSQL backend for leadership (`docs/adr/021-dispatcher-leadership-connection.md`).

The images set `JAVA_TOOL_OPTIONS` in `deploy/docker/java-service.Dockerfile` line 80: MaxRAMPercentage=50, InitialRAMPercentage=25, Xss512k, MaxDirectMemorySize=32m, ReservedCodeCacheSize=48m, MaxMetaspaceSize=128m, and ExitOnOutOfMemoryError. The lab limit on each application container is 256 MiB (`tests/docker/compose.yml` line 10; `deploy/docker/java-service.Dockerfile` lines 16 and 75). The compose demo sets no memory or CPU limit, so these percentages are of the host's memory: each JVM container starts with a heap of a quarter of host memory and may grow to half. To get close to the lab sizing, give the demo containers a memory limit, or override `JAVA_TOOL_OPTIONS`; replacing it drops every other cap on that line (`deploy/docker/java-service.Dockerfile` line 79).

Behaviour differences are listed in `docs/java-port/contract-inventory.md` section 16 (the heading is at line 730). This section does not restate them.

Production deployment and the phase 4-7 measurements are not covered here.
<!-- /java-runbook -->

