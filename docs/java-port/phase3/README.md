# Phase 3: Go and Java driven by the same external tests

Phase 3 checks the Java port against the Go reference with the repository's external tests: the integration test, the
Docker lab reliability run with Java images, the Go/Java cross matrix, mixed Go and Java gateways with failover, and the
React console e2e. Each package writes `docs/java-port/phase3/<id>.md` (what was done, results with links to committed
evidence, each behaviour difference with symptom, cause and fix, the deviation changes merged into inventory §16, and
residual risks).

## Report

[`verification-report.md`](verification-report.md): every phase-3 item with its result, tree and evidence; the fingerprint
the counted runs carry; every Go/Java behaviour difference found or closed in phase 3; the deviations shared by every
Tomcat-based Java service; what phase 3 does not prove; the residual risks and follow-ups. Its evidence directory is
[`2026-12-03-phase3-verify/`](../../evidence/2026-12-03-phase3-verify/README.md) (the clean verify of the final tree,
the test-mapping pin, and the `check.py` that checks the report against the package checks).

## Package docs

| Package | Document | What it covers | Evidence |
|---|---|---|---|
| P3-1 | [P3-1.md](P3-1.md) | The harness: Docker lab runner, mixed-gateway failover check, console e2e runner, evidence completeness; Go reference runs | [`2026-12-02-phase3-harness/`](../../evidence/2026-12-02-phase3-harness/README.md) |
| P3-2 | [P3-2.md](P3-2.md) | pgx connection-string parity in `PgUrl` (FU-1, D-22) | in the package doc (golden `pgurl.txt`) |
| P3-3 | [P3-3.md](P3-3.md) | PostgreSQL half-open and login bounds in the store (FU-4) | [`2026-12-02-phase3-pg-half-open/`](../../evidence/2026-12-02-phase3-pg-half-open/README.md) |
| P3-4 | [P3-4.md](P3-4.md) | REST JSON decoding parity in `GoJson` (FU-2, D-20, D-21) | in the package doc (differential goldens) |
| P3-5 | [P3-5.md](P3-5.md) | Gateway and dispatcher parity follow-ups: unix-socket Redis, null delivery entries, payload Struct conversion, `/readyz` cancellation, the Redis test observer | in the package doc (golden `payloadgen.txt`) |
| P3-6 | [P3-6.md](P3-6.md) | Lab reliability with Java images and the Go/Java cross matrix: four lab cells, six race-built runtime-matrix combinations, seven image checks | [`2026-12-03-phase3-lab-matrix/`](../../evidence/2026-12-03-phase3-lab-matrix/README.md) |
| P3-7 | [P3-7.md](P3-7.md) | Mixed Go and Java gateways: two lab cells and four SIGKILL failover runs with the exactly-once check | [`2026-12-03-phase3-mixed-gateways/`](../../evidence/2026-12-03-phase3-mixed-gateways/README.md) |
| P3-8 | [P3-8.md](P3-8.md) | React console e2e against the Go and the Java services, with the Go and the Java WebSocket probe | [`2026-12-03-phase3-console-e2e/`](../../evidence/2026-12-03-phase3-console-e2e/README.md) |
| P3-10 | [P3-10.md](P3-10.md) | Go `net/http` defaults on the dispatcher and the stream-gateway | [`2026-12-03-phase3-http-defaults/`](../../evidence/2026-12-03-phase3-http-defaults/README.md) |
| P3-11 | [P3-11.md](P3-11.md) | Local paths in the early public evidence replaced with placeholders | in the package doc |
| P3-12 | [P3-12.md](P3-12.md) | The HTTP exchange of a `GoWire` call is closed when the call is interrupted or times out | [`2026-12-02-phase3-gowire-cancel/`](../../evidence/2026-12-02-phase3-gowire-cancel/README.md) |
| P3-13 | [P3-13.md](P3-13.md) | The gateway's command-status reply is read without a size cut | in the package doc |
| P3-14 | [P3-14.md](P3-14.md) | Tests wait for the gateway's session cleanup after a client cancel | in the package doc |
| P3-15 | [P3-15.md](P3-15.md) | Harness hardening: reverse evidence check, built image ids, exit codes, isolated checks | in the package doc |
| P3-16 | [P3-16.md](P3-16.md) | Two control-api test races under host load (`ReadyTimeoutTest`, `ControlApiProcessIT`) | in the package doc |
| P3-17 | [P3-17.md](P3-17.md) | A reaped child's process group is signalled through a handle | in the package doc |
| P3-18 | [P3-18.md](P3-18.md) | `TomcatCloseProbeIT.g7` made deterministic | in the package doc |
| P3-19 | [P3-19.md](P3-19.md) | Java image build on an empty Maven cache, device-sim readiness, null device lists in the lab | [`2026-12-03-phase3-java-image-readiness/`](../../evidence/2026-12-03-phase3-java-image-readiness/README.md) |
| P3-20 | [P3-20.md](P3-20.md) | The Java control-api answers within the lab's 3 s after a PostgreSQL SIGKILL and restart: no negative name cache, the pool wakes a backing-off connection creator | [`2026-12-03-phase3-pg-restart/`](../../evidence/2026-12-03-phase3-pg-restart/README.md) |
| P3-21 | [P3-21.md](P3-21.md) | A JUnit pin for P3-2-D20: percent-escapes that decode to bytes that are not UTF-8 fail closed | in the package doc |

P3-9 (this index, the report, and the inventory, test-mapping, ADR-020 and README updates) has no package doc of its own;
the report is its document.
