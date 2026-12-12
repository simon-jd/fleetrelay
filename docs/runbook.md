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

The Java services are a Maven multi-module build under `java/`. Build them only through `java/scripts/mvn`, which selects a JDK at specification version 25 or newer (`java/scripts/mvn`, its header comment and `home_ok`). Passing `verify` to that script and leaving out `-DskipTests` runs the unit tests and the integration tests. The integration tests need Docker.

`scripts/build-docker-lab.py` with `--image-set java` builds four images from `deploy/docker/java-service.Dockerfile`: `fleetrelay-java-control-api:candidate`, `fleetrelay-java-stream-gateway:candidate`, `fleetrelay-java-dispatcher:candidate`, and `fleetrelay-java-device-sim:candidate` (`scripts/build-docker-lab.py`, its docstring, `SERVICES` and `IMAGE_SETS`). Those are the image names in `deploy/compose/docker-compose.java.yml`. On a shared host, hold the lab lock `/tmp/frj-docker-lab.lock` while retagging these images. The lab runners require each running `fleetrelay-*` container to use the image id its tag resolved to (`java/scripts/labkit.py`, `provenance_mismatches`; `java/scripts/lab-run`, its docstring and `observe_provenance`). The lock itself is `DEFAULT_LOCK` in `java/scripts/labkit.py`; `--lock` or `FRJ_LAB_LOCK` names another file (`lock_path`).

Environment variables, listen ports, `/healthz`, `/readyz`, and the Prometheus metrics are the Go services'. The names and responses are in `docs/java-port/contract-inventory.md` sections 2, 3, 4, 9, and 10. The Java compose file does not change them: its header says ports, environment, and healthchecks come from `deploy/compose/docker-compose.yml` unchanged (the header comment of `deploy/compose/docker-compose.java.yml`).

```bash
java/scripts/mvn -B -DskipTests package
flock /tmp/frj-docker-lab.lock python3 scripts/build-docker-lab.py --image-set java --output build/docker-lab-java
docker image ls 'fleetrelay-java-*'
```

The compose demo stacks `deploy/compose/docker-compose.java.yml` on `deploy/compose/docker-compose.yml`. It binds fixed host ports, and it was not started on the shared build host. The up and down lines in the next block were checked with `config -q` only. The published host ports are 8080 (control-api), 8081 and 9090 (gateway-a), 8083 and 9091 (gateway-b), 8082 (dispatcher metrics), 3000 (console), 4317 and 4318 (collector), 9092 (Prometheus), and 3001 (Grafana) (the `ports` entries of `deploy/compose/docker-compose.yml`). The Java override does not change them. After a start, the checks are that "Start and verify" section, on the same ports and endpoints. The block copies `deploy/compose/.env.example` to the env file the Go section creates.

```bash
cp deploy/compose/.env.example deploy/compose/.env
docker compose --env-file deploy/compose/.env -f deploy/compose/docker-compose.yml -f deploy/compose/docker-compose.java.yml up --build -d
docker compose --env-file deploy/compose/.env -f deploy/compose/docker-compose.yml -f deploy/compose/docker-compose.java.yml down
```

`java/scripts/lab-run` wraps `scripts/verify-docker-lab.py` at `--phase reliability` and passes `--image-set` plus repeatable `--service` (`java/scripts/lab-run`, its docstring and `lab_command`). Each service is control-api, gateway-a, gateway-b, dispatcher, or device-sim, and each value is go or java.

The compose project is `frj-<label>`. The default output directory is build/<runner>/<label>, and build/perf/<label> for a label that starts with `p5-`, `p6-` or `p7-`, whichever runner makes it (`java/scripts/labkit.py`, `default_out`): build/lab-run/<label> (`java/scripts/lab-run`, its docstring), build/lab-failover/<label> and build/console-e2e/<label> (`run` in `java/scripts/lab-failover` and in `java/scripts/console-e2e`). The attempt record is `run.json` (`java/scripts/lab-run`, its docstring; `java/scripts/labkit.py`, `RESULT_FILE`). The host lock is `/tmp/frj-docker-lab.lock` (`java/scripts/labkit.py`, its docstring and `DEFAULT_LOCK`). Cleanup runs on every exit path (the docstrings of `java/scripts/lab-run`, `java/scripts/lab-failover` and `java/scripts/console-e2e`). Exit 0 is pass, 1 is a failed check, and 2 is a harness or setup error (`java/scripts/labkit.py`, its docstring).

The attempt ledger defaults to `.local/state/frj-docker-lab/attempts.jsonl` in the account home directory recorded by the password database. A changed HOME environment variable does not move it (`java/scripts/labkit.py`, its docstring and `default_ledger`). `--ledger` or `FRJ_LAB_LEDGER` selects another file. A label that starts with `p3-`, `p4-`, `p5-`, `p6-` or `p7-` is reserved (`RESERVED`): it uses only that default ledger, it must be unique there, and its output stays under build/<runner>/ for `p3-` and under build/perf/ for `p4-` to `p7-`; a `p4-` label runs only through the perf runner (`java/scripts/labkit.py`, its docstring, `resolve_ledger`, `ledger_start` and `check_out_dir`). Operators must not use a label that starts with `p3-` to `p7-`.

`java/scripts/lab-failover` passes only when every submission was accepted, every accepted command succeeded, at least one command crossed the failover, every device's newest session is on the surviving gateway, every command id is a key of that device's journal executed map, each device's simulated effect count grew by exactly the number of this run's command ids on that device, and the image provenance check passed (`java/scripts/lab-failover`, its docstring and `decide`).

`java/scripts/console-e2e` runs the demo topology with the override in `tests/e2e/docker-compose.override.yml`. That file publishes host ports 13000, 13001, 18080-18083, and 19090-19092 (its `ports` entries). The runner refuses to start, exit 2, when one of those host ports is already in use (`java/scripts/console-e2e`, its docstring and `port_free`). Unlike the compose demo, it was run on the shared build host: these fixed high ports are not the services' default ports, and the runner checks that they are free first.

Each runner refuses a label whose output directory already holds `run.json` or `result.json` (`java/scripts/labkit.py`, `check_out_dir`), and a compose project `frj-<label>` that already has a container, network, or volume (`java/scripts/labkit.py`, `refuse_existing_project`; `java/scripts/lab-run`, its docstring). Pick a new label for each attempt. Transcripts of the commands in this section's command blocks are in `docs/evidence/2026-12-03-java-runbook/`.

The next block runs the reliability phase on all Java images, then a mix: the image set is go, with gateway-b and device-sim overridden to java, so control-api, gateway-a, and dispatcher stay on the Go images.

```bash
java/scripts/lab-run --label rb-java --image-set java --build --ledger build/lab-ledger.jsonl
java/scripts/lab-run --label rb-mix --image-set go --service gateway-b=java --service device-sim=java --build --ledger build/lab-ledger.jsonl
```

Gateway failover with a Go gateway-a and a Java gateway-b. `--rest java` puts control-api, dispatcher, and the device simulators on the Java images (`java/scripts/lab-failover`, its docstring).

```bash
java/scripts/lab-failover --label rb-failover --gateway-a go --gateway-b java --rest java --build --ledger build/lab-ledger.jsonl
```

Console end-to-end against the Java images.

```bash
java/scripts/console-e2e --label rb-console --image-set java --build --ledger build/lab-ledger.jsonl
```

An operator sees these differences from the Go services.

JVM and Spring start-up is slower than Go. `docs/java-port/phase2/P2-8.md` ("Residual risks") records, for device-sim on a loaded host, 1.26-3.97 s to the first slog line and a first gateway contact 2.4-5.4 s after spawn against Go's 1.01 s. The Java device simulator reaches its first accepted session later (`docs/java-port/phase3/P3-19.md`, "Defect 2"). The device-sim image is healthy only after that session: the healthcheck tests `/tmp/fleetrelay-device-sim.ready`, with a start period of 120 s (the `final-device-sim` stage of `deploy/docker/java-service.Dockerfile`; `docs/java-port/phase3/P3-19.md`, "Healthcheck").

SIGTERM or SIGINT to process exit takes about 364 ms for device-sim, against 1-17 ms in Go, and the exit code is 0 (`docs/java-port/phase2/P2-8.md`, "Residual risks"). control-api installs no signal handler, so SIGTERM ends it with exit 143 (`docs/adr/020-java-port.md`, the "Shutdown order" paragraph and the "Signals and exit codes" item of the phase 2 decisions). In the JVM start window before main runs, SIGHUP, SIGINT, and SIGTERM exit 129, 130, and 143 (`docs/java-port/phase2/P2-8.md`, "What landed"). The shutdown order is the one in the "Shutdown order" paragraph of `docs/adr/020-java-port.md`.

The dispatcher holds one extra PostgreSQL backend for leadership (`docs/adr/021-dispatcher-leadership-connection.md`).

The images set `JAVA_TOOL_OPTIONS` in the `runtime` stage of `deploy/docker/java-service.Dockerfile`: MaxRAMPercentage=50, InitialRAMPercentage=25, Xss512k, MaxDirectMemorySize=32m, ReservedCodeCacheSize=48m, MaxMetaspaceSize=128m, ExitOnOutOfMemoryError, and -Xmx80m, which wins over the two percentages. The lab limit on each application container is 256 MiB (`mem_limit` in the `x-app` block of `tests/docker/compose.yml`; in `deploy/docker/java-service.Dockerfile`, the runtime contract in the header comment and the comment above `JAVA_TOOL_OPTIONS`). The compose demo sets no memory or CPU limit. `-Xmx80m` still fixes the largest heap there, so each JVM container keeps the heap of the lab sizing. To give a service more heap, set another `-Xmx` in its `JDK_JAVA_OPTIONS`; replacing `JAVA_TOOL_OPTIONS` drops every other cap on that line (the comment above that line). Each image also carries a CDS archive from a training start at build time (`JVM_CACHE=cds`, the default), which shortens the start to `/readyz` by about one second on control-api and gateway-a. Classes first loaded after the training point are not in the archive and load the plain way. Build with `JVM_CACHE=none` for an image without an archive. The same line turns on the two candidates that [P6-2](java-port/phase6/P6-2.md) kept, wake on commit and the terminal-status cache: `-Dfleetrelay.store.notify-on-create=true`, `-Dfleetrelay.dispatcher.listen-notify=true` and `-Dfleetrelay.control-api.terminal-cache=true` ([P6-9](java-port/phase6/P6-9.md)). Each is read only by the service the next subsection names, and replacing `JAVA_TOOL_OPTIONS` drops them too. [ADR-022](adr/022-java-jvm-defaults.md) gives the measurements behind the values. The image variants that `java/scripts/lab-run --build-arg` and `java/perf/images --variant` build can append options instead: the build argument `JVM_EXTRA_OPTS` is appended to `JAVA_TOOL_OPTIONS` after one space, and its default is empty, which leaves the value unchanged, so the default images are not affected (the header comment and the `tuned` stage of the Dockerfile).

Behaviour differences are listed in `docs/java-port/contract-inventory.md` section 16 (`16. Java port: recorded deviations (phases 2 and 3)`). This section does not restate them.

### Optional JVM properties

These properties turn optional behaviour on. In the code all are off by default, and with them off the services run as before. The images turn on the three marked *images: `true`* ([P6-9](java-port/phase6/P6-9.md)). Pass a property as `-D<property>=<value>` in `JDK_JAVA_OPTIONS` of the named service, which keeps the caps in `JAVA_TOOL_OPTIONS` and wins over a value there, and restart the service. `-D<property>=false` turns off one that the images turn on. Each linked document gives the design, the tests and the risks.

| Property | Service | Default | Effect when set |
| --- | --- | --- | --- |
| `fleetrelay.threads=platform` | control-api, dispatcher, gateways | `virtual` | gRPC, HTTP and JDBC work run on platform thread pools. A gateway then needs about four times the memory per session ([P5-7](java-port/phase5/P5-7.md)). |
| `fleetrelay.store.notify-on-create=true` | control-api | `false`; *images: `true`* | The commit of a new command also sends a PostgreSQL notification ([P6-3](java-port/phase6/P6-3.md)). |
| `fleetrelay.dispatcher.listen-notify=true` | dispatcher | `false`; *images: `true`* | The leading dispatcher starts an outbox scan when that notification arrives. Set both properties. The dispatcher needs one more PostgreSQL connection ([P6-3](java-port/phase6/P6-3.md)). |
| `fleetrelay.gateway.callback-keepalive=true` | gateways | `false` | The dispatched and acknowledgement calls to control-api reuse HTTP/1.1 connections ([P6-4](java-port/phase6/P6-4.md)). |
| `fleetrelay.gateway.reclaim-off-read-path=true` | gateways | `false` | A second thread claims pending stream entries once per second. The delivery loop only reads ([P6-5](java-port/phase6/P6-5.md)). |
| `fleetrelay.control-api.terminal-cache=true` | control-api | `false`; *images: `true`* | Finished commands are answered from memory, also while PostgreSQL is down. `fleetrelay.control-api.terminal-cache-max-size` sets the number kept, 1,024 by default ([P7-2](java-port/phase7/P7-2.md)). |
| `fleetrelay.control-api.devices-ttl-ms=<ms>` | control-api | `0` | `GET /v1/devices` reuses a list for that many milliseconds. Read [when it must stay off](java-port/phase7/devices-ttl.md) first. The trial value is 500 ([P7-6](java-port/phase7/P7-6.md)). |

For the switches that take `true`, any other value means off. A wrong value of `fleetrelay.threads` or of a number stops the start. To go back, remove the property and restart.

### Measurement tools

The tools below, added from phase 0 to phase 6, measure the Go and the Java services and check the published evidence. A counted measurement needs the host to itself and follows the preregistration in its phase's package document. This section says how to run each tool. It gives no results; those are in the package documents and the evidence directories linked here.

Run every tool from the repository root. Lab and perf attempts share the rules of `java/scripts/labkit.py` (its docstring):

- Host lock: an exclusive flock on `/tmp/frj-docker-lab.lock`; `--lock PATH` or `FRJ_LAB_LOCK` names another file.
- Attempt ledger: one line when an attempt starts and one when it ends. `--ledger PATH` or `FRJ_LAB_LEDGER` names another file, except for labels that start with `p3-` to `p7-`: those take only the default ledger and must be unique in it.
- Output: `build/<runner>/<label>/`. A `p4-` label runs only through the perf runner and keeps its output under `build/perf/`. A `p5-`, `p6-` or `p7-` label keeps its output under `build/perf/<label>/` whichever runner makes it (`java/scripts/labkit.py`, `default_out`). Each attempt directory holds `run.json` (`result.json` for runtime-matrix and service-image-check), and a runner refuses a directory that already holds one. Operators should use labels outside `p3-` to `p7-`.
- Exit codes: 0 pass, 1 the checked thing failed, 2 harness or setup error, including an interrupted attempt.

Three environment variables matter here:

- `FRJ_PERF_PRIVATE`: path of a private JSON file that holds the local paths the host checks need (`java/perf/privcfg.py`). There is no default for the variable or for any key. `hostyield` and `quietwatch` also accept the path as `--private`. Their raw observations go to a private log, and the public summary holds neutral values (`hostyield`: booleans, a count, a UTC timestamp and the private log's SHA-256).
- `FRJ_PERF_MANIFEST`: the quiet window's manifest. Counted labels need it: `p4-4-`, `p4-5-`, `p4-7-`, and every `p5-`, `p6-` and `p7-` label except `p<n>-<k>-cal-` and `p<n>-<k>-st-` (`java/perf/perfkit.py`, `counted_label`; `java/scripts/labkit.py`, `manifest_required`). The stack runners (`startup`, `closedloop/run`, the load generator, `failover.py`, `headerload.py`) also require `--prereg prereg.json` for these phase-5 to phase-7 labels, and for the phase-4 prefixes each one names. They compare the attempt with it before anything starts. Each tool's docstring gives its exact label rule.
- `FLEETRELAY_HOST_LABEL`: the machine label `host-state` prints instead of the host name (`java/scripts/host-state`, `main`).

`lab-run`, `lab-failover`, `console-e2e` and `java/scripts/mvn` are described earlier in this section. The other entry points follow. Each prints its full option list with `--help`, except three that take no options and do not read it: `java/scripts/host-state` (an optional label), `java/scripts/web-check` (no arguments; it runs its checks whatever it is given) and `java/loadgen/check/checker.py` (one run directory).

| Entry point | Added by | Use | Typical command | Writes | Example run |
| --- | --- | --- | --- | --- | --- |
| `java/scripts/host-state` | phase 0 | Measurement context: UTC time, git SHA, dirty-file count, machine label, kernel, memory, CPU model, tool versions, `docker stats`, CPU topology, SMT, governor, turbo, and FleetRelay container limits. Containers outside FleetRelay are listed as `neighbour-1..N`. Exits 1 when `docker stats` fails. | `java/scripts/host-state [label]` | stdout; the runners save it as `host-state.txt` in each attempt directory | [evidence/2026-12-03-phase3-lab-matrix/](evidence/2026-12-03-phase3-lab-matrix/) |
| `java/scripts/web-check` | phase 0 | Console lint, test and build without rewriting `web/package-lock.json`: installs from `package.json` with `--package-lock=false`. | `java/scripts/web-check` | stdout | [evidence/2026-12-03-phase3-console-e2e/](evidence/2026-12-03-phase3-console-e2e/) (`web-check.log`) |
| `java/scripts/lab-run publish` | [P3-1](java-port/phase3/P3-1.md) | Copies one attempt directory of any runner for committing, without links, executables, jars, local paths or local names. | `java/scripts/lab-run publish --from build/<runner>/<label> --to docs/evidence/<dir>/<runner>/<label>` | the `--to` directory | [evidence/2026-12-03-phase3-mixed-gateways/](evidence/2026-12-03-phase3-mixed-gateways/) |
| `java/scripts/evidence-complete` | [P3-1](java-port/phase3/P3-1.md) | Checks that an evidence directory holds exactly the attempts made on the final code. It reads the ledger and the attempt directories under `build/` whose label starts with the prefix. Attempts made on earlier code belong under `superseded/`. | `java/scripts/evidence-complete PREFIX docs/evidence/<dir> [--ledger PATH]` | stdout: the matches and the current code fingerprint | [evidence/2026-12-03-phase3-console-e2e/](evidence/2026-12-03-phase3-console-e2e/) |
| `java/scripts/lab-run --build-arg` | [P5-1](java-port/phase5/P5-1.md) | Runs the reliability phase on Java image variants. Keys are `MAVEN_ARGS` plus `LAB_BUILD_ARGS` of `java/perf/images` (`RUNTIME_JAVA_VERSION`, `JVM_CACHE`, `JVM_EXTRA_OPTS`). On every exit path the default images are rebuilt; a failed rebuild exits 2. | `java/scripts/lab-run --label L --image-set go --service gateway-a=java --build --build-arg K=V` | `build/lab-run/<label>/run.json` (`build_args`, `image_builds`, `default_rebuilds`) | [evidence/2026-12-08-phase5-image-variants/](evidence/2026-12-08-phase5-image-variants/) |
| `java/scripts/spike-measure` | phase 0 ([ADR-020](adr/020-java-port.md)) | The phase-0 spike: the spike image under the lab container limits, driven by the host-side load client. `java/scripts/build-spike-image TAG` (WP1) builds the image and the client jar. | `java/scripts/spike-measure [--image IMAGE] LABEL ["JAVA_TOOL_OPTIONS value"] [streams] [duration_s]` | `docs/evidence/2026-11-25-java-spike/<LABEL>/` directly; container `frj-spike` | [evidence/2026-11-25-java-spike/](evidence/2026-11-25-java-spike/) |
| `java/perf/images` | [P4-1](java-port/phase4/P4-1.md); variants [P5-2](java-port/phase5/P5-2.md) | Builds the Go and Java perf images from the current tree under the host lock and records them. Tags are `fleetrelay-perf-<service>:<go\|java>-<12 characters>` (the commit on a clean tree, else the code fingerprint). Nothing is tagged `:candidate`. Variants build Java images with Dockerfile build arguments and record the runtime, `/app` digests and the application class index. | `java/perf/images --side both` or `java/perf/images --variant NAME --build-arg K=V --service S --label L [--base images.json]` | `build/perf/images/images.json` and `build-<service>-<side>.log`; variants `build/perf/images/variant-<NAME>/images.json` | [evidence/2026-12-05-phase4-closed-loop/](evidence/2026-12-05-phase4-closed-loop/) (`images.json`), [evidence/2026-12-08-phase5-image-variants/](evidence/2026-12-08-phase5-image-variants/) |
| `java/perf/hostyield` | [P4-1](java-port/phase4/P4-1.md) | Writes or deletes the host marker and runs the host-yield checks before a counted window. | `java/perf/hostyield check --wp <package> --summary <file> [--once]`; `java/perf/hostyield write-marker --wp <package> --until YYYY-MM-DDTHH:MMZ`; `java/perf/hostyield delete-marker --wp <package>` | the public summary (`--summary`); a private log | [evidence/2026-12-03-phase4-instruments/](evidence/2026-12-03-phase4-instruments/) |
| `java/perf/quietwatch` | [P4-1](java-port/phase4/P4-1.md) | Quiet-window monitor. It samples every `--interval` seconds (default 5) until SIGTERM, SIGINT or `--duration`, and pins itself to CPUs 28-31. It re-reads the manifest on every sample. | `java/perf/quietwatch --wp <package> --prefix <label prefix> --manifest <path> --summary <file>` | the public summary, one JSON row per sample; raw names to the private log | [evidence/2026-12-06-phase4-open-loop/](evidence/2026-12-06-phase4-open-loop/) |
| `java/perf/startup` | [P4-1](java-port/phase4/P4-1.md); modes [P5-1](java-port/phase5/P5-1.md); variant mode [P5-15](java-port/phase5/P5-15.md) | Start to `/readyz` and first-command timings through container addresses, never published ports. Repetitions alternate go/java in AB/BA order. Modes: `service`, `first-command` (whole stack, no `--service`), `sigterm`, `silent-pg`. The variant mode takes `--images-a A.json --images-b B.json` instead of `--images`. | `java/perf/startup service --service S --label L --images images.json --reps N --order AB [--prereg P --cell C]` | `build/perf/<label>/`: `run.json`, `startup.json`, `startup-polls.jsonl` | [evidence/2026-12-06-phase4-open-loop/](evidence/2026-12-06-phase4-open-loop/) |
| `java/perf/closedloop/run` | [P4-2](java-port/phase4/P4-2.md) | The 4 x 25 closed-loop workload on whole Go and Java stacks, AB/BA pairs, a fresh stack per run through perfkit. `--aa` runs A/A on the Go image set (`--aa-image-set java` for Java). `--kind java-only` or `java-aa` compares two Java variants, and `--hop-readout` stores the command rows before the stack goes down ([P6-1](java-port/phase6/P6-1.md)). The warm-up defaults to 120 s (minimum 60). | `java/perf/closedloop/run --pairs N --first go --label L --images images.json --out DIR [--prereg P]` | `DIR`: `pair-NN-<side>.run.json` and the gzip CSV each one names | [evidence/2026-12-05-phase4-closed-loop/](evidence/2026-12-05-phase4-closed-loop/) |
| `java/perf/closedloop/checker.py` | [P4-2](java-port/phase4/P4-2.md) | Recomputes a closed-loop attempt from its raw files. Exits 1 and prints each problem. | `python3 java/perf/closedloop/checker.py DIR [--warmup-seconds S]` | stdout | [evidence/2026-12-05-phase4-closed-loop/](evidence/2026-12-05-phase4-closed-loop/) |
| `java/loadgen/selftest/run` | [P4-3](java-port/phase4/P4-3.md); later options [P4-16](java-port/phase4/P4-16.md), [P5-1](java-port/phase5/P5-1.md), [P5-15](java-port/phase5/P5-15.md) | The open-loop load generator through perfkit. `build` packages it first. Subcommands: `open`, `idle`, `rest` (REST throughput), `scrape`, `pairs` (the AB/BA schedule of one prereg cell), `sweep` (P5-1: levels up a session schedule), `plan`. `--per-command-records` writes one row per submission and `--hop-readout` the stored command rows ([P6-1](java-port/phase6/P6-1.md)). | `java/loadgen/selftest/run build`, then `java/loadgen/selftest/run open --side go --label L --sessions N --rate R --warmup S --steady S --images images.json [--prereg P --cell C]` | `build/loadgen-selftest/jar.json`; attempts in `build/perf/<label>/`; a sweep's decision in `build/perf/<prefix>sweep.json` | [evidence/2026-12-06-phase4-open-loop/](evidence/2026-12-06-phase4-open-loop/), [evidence/2026-12-06-phase4-storebound/](evidence/2026-12-06-phase4-storebound/) |
| `java/loadgen/selftest/publish` | [P4-3](java-port/phase4/P4-3.md) | Publishes every attempt of a prefix and writes the evidence README. Attempts on the current code fingerprint go to `runs/`, others to `superseded/`. | `java/loadgen/selftest/publish --prefix P --to docs/evidence/<dir> --images images.json` | the `--to` directory | [evidence/2026-12-05-phase4-open-loop-instrument/](evidence/2026-12-05-phase4-open-loop-instrument/) |
| `java/loadgen/check/checker.py` | [P4-3](java-port/phase4/P4-3.md) | Evidence checks for one load-generator run directory, including the count identity. Exits 1 and prints each problem. | `python3 java/loadgen/check/checker.py RUN_DIR` | stdout | [evidence/2026-12-06-phase4-open-loop/](evidence/2026-12-06-phase4-open-loop/) |
| `java/perf/failover.py` | [P5-1](java-port/phase5/P5-1.md); `pairs` [P5-15](java-port/phase5/P5-15.md) | Failover timer. Under closed load one gateway is SIGKILLed. For each device whose session was on it, the timer gives the time to its next session on another gateway and to its next acknowledged command. | `python3 java/perf/failover.py run --label L --images images.json [--side go\|java] [--gateway gateway-a\|gateway-b] [--warmup 30] [--settle 60] [--prereg P [--cell C] [--variant A\|B]]` | `build/perf/<label>/run.json` | [evidence/2026-12-07-phase5-instruments/](evidence/2026-12-07-phase5-instruments/) |
| `java/perf/headerload.py` | [P5-1](java-port/phase5/P5-1.md); `pairs` [P5-15](java-port/phase5/P5-15.md) | N idle HTTP/1.1 connections to one service, each having sent a request head of a set size (at most 65536 bytes), held while the service's memory is sampled. `--mode partial` leaves the head unfinished; `--mode complete` finishes it. | `python3 java/perf/headerload.py perf --label L --images images.json --service S --connections N --head-bytes SIZE [--mode partial\|complete]` | `build/perf/<label>/run.json`; the standalone form (`--host`, `--port`) prints JSON or writes `--out` | [evidence/2026-12-07-phase5-instruments/](evidence/2026-12-07-phase5-instruments/) |
| `java/perf/jvmrec.py` | [P5-1](java-port/phase5/P5-1.md); `native`, `classload` [P5-15](java-port/phase5/P5-15.md) | JVM records: GC log, JFR recording, native-memory summary, native memory under load, class-load log. The runners take `--jvm-record SERVICE=KINDS` and read the records out of the running containers before teardown. The command line runs the parsers and prints the options. | `python3 java/perf/jvmrec.py gc FILE...`; `python3 java/perf/jvmrec.py nmt FILE`; `python3 java/perf/jvmrec.py jfr FILE.jfr [--settings FILE.jfc]`; `python3 java/perf/jvmrec.py native FILE.jfr`; `python3 java/perf/jvmrec.py options gc,jfr,nmt` | stdout (JSON); in an attempt, the gzip records next to `run.json` | [evidence/2026-12-08-phase5-gc/](evidence/2026-12-08-phase5-gc/) |
| `java/perf/classload.py` | [P5-15](java-port/phase5/P5-15.md) | Parses a JVM class-load log: classes per source kind and the archives the JVM mapped, optionally against an image's application class index. | `python3 java/perf/classload.py summary FILE [--index app-classes-<12>.txt.gz]` | stdout | [evidence/2026-12-07-phase5-instruments-2/](evidence/2026-12-07-phase5-instruments-2/) |
| `java/perf/pincontrol` | [P5-15](java-port/phase5/P5-15.md) | Pinning positive control: runs the committed fixture in `java/perf/pincontrol-fixture/` with an image's own `java`, records it with a committed `.jfc` and a pinned-event threshold, and reports `jdk.VirtualThreadPinned` events per case. | `java/perf/pincontrol --image IMAGE --settings java/perf/jvmrec-default.jfc --threshold 20ms --label L [--out DIR]` | `build/perf/<label>/run.json` | [evidence/2026-12-07-phase5-instruments-2/](evidence/2026-12-07-phase5-instruments-2/) |
| `java/benchmarks/run` | [P5-4](java-port/phase5/P5-4.md) | Runs the JMH jar as a frozen instrument. It builds the jar from recorded commits (`--a`, `--b`), or once from the working tree with `--worktree` (A/A only, refused for counted labels). | `java/benchmarks/run --label L --params PARAMS.json --a REV [--b REV] [--prereg P]` | `build/perf/<label>/`; build work in `build/jmh-work/<label>/` | [evidence/2026-12-08-phase5-jmh/](evidence/2026-12-08-phase5-jmh/) |
| `java/perf/hop_selftest_run.py` | [P6-1](java-port/phase6/P6-1.md) | Self-test of the per-hop latency readout: closed-loop and open-loop runs with the readout on and off. It needs images of the current commit. | `python3 -B java/perf/hop_selftest_run.py --images images.json --suffix SUFFIX --out docs/evidence/<dir>` | the `--out` directory | [evidence/2026-12-12-phase6-hop-instrument/](evidence/2026-12-12-phase6-hop-instrument/) |

The entry points above use these modules, which are not run directly:

- `java/perf/perfkit.py`: the stack runner (cpuset plans, overrides, compose lifecycle). Its command line has two subcommands: `python3 java/perf/perfkit.py check-override FILE` checks an override file, and `pairs --n N --first go|java` prints the AB/BA order.
- `java/perf/compose.perf.yml`: the override applied over `tests/docker/compose.yml`.
- `java/perf/samplers.py`: the cgroup, PostgreSQL-connection and host samplers that perfkit starts.
- Shared perf modules: `quiet.py`, `privcfg.py`, `modecli.py`, `variants.py`, `hops.py`, `hop_selftest.py`, `hop_replay.py` and `methodtrace.py`, plus `hop_rows.sql` and the `.jfc` settings files in `java/perf/`.
- `java/perf/closedloop/`: `closedloop.py`, `frozen.py`, `perfstack.py` and `resources.py`.
- `java/loadgen/selftest/`: `runner.py`, `scrape.py` and `sweep.py`.
- `java/scripts/`: `labkit.py`, `lab_signatures.py`, `dockerstats.py` and `harness.py`.

`java/perf/evidence_check.py`, `java/perf/closedloop/evidence_check.py` and `java/loadgen/selftest/evidence_check.py` are not run from `java/`: publishing a self-test copies each one into its evidence directory as `check.py`, next to copies of the modules and files it reads (for example `checker.py`, and `plan.json` for the load generator).

The tools' own tests:

- Unit tests: `python3 -m unittest discover -s java/perf/tests -t java/perf/tests` and `python3 -m unittest discover -s java/scripts/tests -t java/scripts/tests`. The closed-loop tests are in `java/perf/closedloop/tests/`. [P4-3](java-port/phase4/P4-3.md) gives the commands for the load-generator tests.
- Instrument self-tests: `java/perf/selftest` ([evidence/2026-12-03-phase4-instruments/](evidence/2026-12-03-phase4-instruments/)), `java/perf/closedloop/selftest` ([evidence/2026-12-05-phase4-closed-loop-instrument/](evidence/2026-12-05-phase4-closed-loop-instrument/)), and `java/loadgen/selftest/run plan` with `publish` ([evidence/2026-12-05-phase4-open-loop-instrument/](evidence/2026-12-05-phase4-open-loop-instrument/)).

Build, golden and differential scripts are documented with the packages that added them:

| Script | Added by | Documented in |
| --- | --- | --- |
| `java/scripts/go-bin`, `java-bin`, `runtime-matrix`, `frstack`, `require-tests`, `jcstress-check`, `service-image-check`, `image-check`, `check-go-goldens` (which also runs `check-goldens` and `check-config-goldens`) | [P2-1](java-port/phase2/P2-1.md) (`image-check`: WP1; `check-goldens`: WP3; `check-config-goldens`: WP5) | [Phase 2 harness, Commands](java-port/phase2/README.md) |
| `java/scripts/control-api-probe` | [P2-3](java-port/phase2/P2-3.md) | [P2-3](java-port/phase2/P2-3.md) |
| `java/scripts/gateway-redis-diff` | [P2-6](java-port/phase2/P2-6.md) | [P2-6](java-port/phase2/P2-6.md) |
| `java/scripts/ws-diff` | [P2-7](java-port/phase2/P2-7.md) | [P2-7](java-port/phase2/P2-7.md) |
| `java/scripts/wsprobe-diff` | [P2-9](java-port/phase2/P2-9.md) | [P2-9](java-port/phase2/P2-9.md) |

Production deployment is not covered here. Neither are measurement results: each phase's package documents and reports give them.
<!-- /java-runbook -->

