# Phase-2 verify (P2-10)

The full Maven build, six Go/Java combinations and four Java image checks ran on 2026-11-30 with the P2-13 fixture changes. Both implementations delivered the command and returned the original command ID on replay.

Four earlier attempts on the previous base stopped in dispatcher integration tests. Three encountered a Ryuk port bind failure and one missed the second Redis connection. The attempt log preserves those outcomes and the separate matrix setup failures. The [fixture study](../../java-port/phase2/P2-13.md) records the changes to the HTTP load generator and the Redis restart test.

## Tree and machine

- To reproduce the build on base `36b0ac854d74031803fc882df9183a0f5b15df9a`, apply the P2-10 test module, its Maven registration and the version of `docs/java-port/test-mapping.md` used by both mapping tests. From the repository root, run `sha256sum -c docs/evidence/2026-11-28-phase2-verify/tested-sources.sha256` to verify these inputs.
- The original image inspection records, reader probes and race-control captures were collected on `23b157b4b4832a8b024847a05cfc0b4a76bf477b` with the source revisions described below. The race-control file also includes the three cases repeated on the integrated base. The change between the two base commits covers test fixtures and documentation. The image IDs and runtime service sources match across the two runs.
- 13th Gen Intel Core i9-13900K, 32 logical CPUs, 123 GiB RAM, Ubuntu 26.04.1 LTS, kernel 7.0.0-42-generic.
- go1.26.8 linux/amd64; OpenJDK 25.0.5.1 (through `java/scripts/mvn`); Maven 3.9.16 (wrapper); Python 3.14.4; Docker 29.10.1; `postgres:17.6-alpine`, `redis:8.2-alpine`.
- `environment.txt` lists the image ids and creation times. The four `fleetrelay-java-<service>:candidate` images were built from these service sources on 2026-11-29 with `scripts/build-docker-lab.py --only <service> --image-set java`. The Go `fleetrelay-lab-<service>:candidate` images are the 2026-11-25 builds; the Go code has not changed since. `build/go-race-bin` holds the four Go services built with `go build -race` (one `-race=true` build line each).

## Results

| Command | Exit | Result | File |
|---|---|---|---|
| `java/scripts/mvn -B clean verify` | 0 | 14:08 min, finished 2026-11-30T10:25:16-08:00. 112 classes, 980 tests, 0 failures, 0 errors, 0 skipped. The real-services IT passed for Java and Go. | `verify-summary.txt` |
| Historical verification attempts on the first repair | 1, then 0 | Three dispatcher Ryuk bind failures, one PostgreSQL bind failure, one Redis negative-control timing failure. The sixth run passed all 959 tests. | `verify-attempts.txt`, `timewait-samples.tsv` |
| `java/scripts/require-tests` for all five fleetrelay-it test classes | 0 | Each class ran with zero failures, errors or skips. | `require-tests.txt` |
| `java/scripts/check-go-goldens` | 0 | 14 manifest fixtures match, including `fleetrelay-it` `itgen` (now with `decode-bytes.tsv`) | `check-go-goldens.txt` |
| `java/scripts/runtime-matrix --java none --label p2-10-go` | 0 | PASS | `runtime-matrix/p2-10-go/` |
| `java/scripts/runtime-matrix --java all --label p2-10-all` | 0 | PASS | `runtime-matrix/p2-10-all/` |
| `java/scripts/runtime-matrix --java control-api --label p2-10-ca` | 0 | PASS | `runtime-matrix/p2-10-ca/` |
| `java/scripts/runtime-matrix --java dispatcher --label p2-10-di` | 0 | PASS | `runtime-matrix/p2-10-di/` |
| `java/scripts/runtime-matrix --java stream-gateway --label p2-10-gw` | 0 | PASS | `runtime-matrix/p2-10-gw/` |
| `java/scripts/runtime-matrix --java device-sim --label p2-10-ds` | 0 | PASS | `runtime-matrix/p2-10-ds/` |
| `java/scripts/service-image-check control-api` | 0 | all checks PASS | `service-image-check/acceptance.txt` |
| `java/scripts/service-image-check dispatcher` | 0 | all checks PASS | `service-image-check/acceptance.txt` |
| `java/scripts/service-image-check stream-gateway` | 0 | all checks PASS | `service-image-check/acceptance.txt` |
| `java/scripts/service-image-check device-sim` | 0 | all checks PASS | `service-image-check/acceptance.txt` |
| `java/scripts/service-image-check <svc> --go --label p2-10-goimg-<svc>` for control-api, dispatcher and stream-gateway | 0 | earlier Go image captures used for the byte comparison below | `service-image-check/go-*.txt` |
| `java/fleetrelay-it/check-race-control` | 0 | An ordinary control-api binary failed the race-build check. Invalid gateway log bytes alone passed. A dispatcher log containing both invalid bytes and a race warning produced the expected dispatcher failure. All three runs used a private Maven build. | `negative-control/race-and-ill-formed-log.txt` |

The matrix ran on the jars from this successful verify. The four image checks on the integrated base are recorded in `service-image-check/acceptance.txt`. They reused the candidate images with the recorded service sources (`service-image-check/summary.txt` names the image id each check ran).

## What each check shows

- **RealServicesDeliverCommandToSimulatorIT** (port of `tests/integration/runtime_test.go`). `[java]` starts the four boot jars. `[go]` starts the four Go services built with `go build -race`, as `scripts/test-integration.sh` builds them (`race.<svc> true` in `it-evidence/`). Both invocations run the same steps and assertions: device ONLINE, lease, command created, duplicate returns the same id, `SUCCEEDED` through the real gRPC simulator, no unpublished delivery row, `attempts=1 intents=1 unpublished=0` (one uuid-typed parameter, as in Go), and `fleetrelay_outbox_pending 0` plus a newline in the dispatcher's `/metrics`. Readiness uses the status as soon as headers arrive. The REST assertions decode the first JSON value, and the metrics assertion reads the full body. GoWireTest checks those rules against 88 text bodies and 19 byte-level bodies (BOM, UTF-16, UTF-32, ill-formed UTF-8) decoded by Go. A `WARNING: DATA RACE` log line fails the test. That check is live for `[go]` and cannot fire for `[java]` (inventory §16 `it-no-jvm-race-detector`). The per-invocation evidence records each service’s exit code after shutdown.
- **Runtime matrix.** Run `python3 runtime-matrix/summarize.py` from this evidence directory to reproduce `runtime-matrix/summary.txt` from the archived logs and manifests. The unchanged Go test runs against all Go, all Java, and each single Java service with the other three in Go. `result.json` has `exit_code` 0 and `go_exit` 0 for all six. `binaries.json` names what each service ran: a Go binary, or a Java launcher and its boot jar.
- **Images.** `service-image-check/<svc>.container.txt` is `docker inspect` of the running service container: `NanoCpus=1000000000` (1 CPU), `Memory=268435456` (256 MiB), `PidsLimit=128`, `ReadonlyRootfs=true`, tmpfs `/tmp`, `CapDrop=["ALL"]`, `no-new-privileges`, user `fleetrelay`. For each Java image: `Config.User` and `id -un` are `fleetrelay` (uid 100); only `/tmp` is writable; `/readyz` and the compose `wget` healthcheck pass; device-sim is still running and not OOM-killed after 15 s, with its journal lock under `/tmp`; Netty epoll is mapped executable from `/app/native`; no collector is baked in, and ergonomics pick Serial. `/metrics` equals `java/scripts/goldens/metrics-<svc>.txt`, and the bodies observed from the Java and the Go images are byte-identical: control-api 83 bytes, dispatcher 652, stream-gateway 16 (`service-image-check/summary.txt`, `metrics-<svc>.{java,go}.txt`).
- **Test mapping (I4).** `TestMappingTest` writes `test-mapping-check.tsv`. 33 table rows cover all 29 Go test functions found by `go test`'s naming and directory rules. Every Go subtest a row names is a `t.Run` name of the mapped parent function, and every Java method is a JUnit test method of its class. The 89 classes named under `Java-only tests` exist in the modules they are listed under. The `Not yet ported` section of `docs/java-port/test-mapping.md` names no Go test. `TestMappingReportsIT` writes `test-mapping-reports.tsv`, with all 33 rows checked against results of the same Maven session: each method outside `fleetrelay-it` has passing report cases, with all four delivery scenarios checked against the method’s actual `@ValueSource` and XML case count, and both `fleetrelay-it` rows have passing per-invocation evidence. A report older than the session start is rejected.

## The failed verify attempts

`verify-attempts.txt` lists the first repair’s six runs and the subsequent acceptance attempts. With the earlier control-api fixture, the host accumulated about 38,500 TCP connections in TIME_WAIT, which lasts 60 s (`timewait-samples.tsv`, sampled every 2 s during the third attempt). The ephemeral range has 28,232 ports. The dispatcher module started seconds later. Three attempts failed while binding the dispatcher Ryuk container. On the third attempt Ryuk started successfully, then four PostgreSQL fixture containers failed to bind ports 43773, 43783, 43793 and 43803. The Redis negative control failed in one attempt, passed in two and was skipped in the three Ryuk failures. The PostgreSQL bind failure is a separate event in the attempt log. The samples establish timing and load; the per-port owners were not measured.

## Residual risks

- The Go subtest mapper covers the name forms used by this reference revision. A new computed name may need a mapping change. Unknown expressions report the source location.
- On Linux, a terminated compiler worker may remain visible until its external parent reaps it. The lifecycle checks cover timeout and interrupt. The parent's reaping delay depends on the host.
- A truncated HTTP error response can supply only the body prefix received. The harness preserves that prefix and the status code. Complete metrics bodies are required on successful responses.

## Not covered here

- The Docker lab (`scripts/verify-docker-lab.py`) with Java images, and performance runs (phases 4 and 5).
- `runtime-matrix` (shared harness) uses `java/scripts/go-bin`, which builds without `-race`; only the JUnit IT runs the Go services with the race detector.
