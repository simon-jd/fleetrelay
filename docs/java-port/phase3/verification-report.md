# Phase-3 verification report

Phase 3 checks that the Java port behaves like the Go reference when both are driven by the same external tests: the
integration test port, the Docker lab reliability run with Java images, the Go/Java cross matrix, mixed Go and Java
gateways with failover, and the React console e2e. Every behaviour difference found in phase 3 is either fixed or
recorded with its symptom, cause and fix. This report collects the results, names the tree each result describes, and
lists the differences and the residual risks. Every claim links to committed evidence; the index of the phase-3
package docs is [`README.md`](README.md).

The evidence directory of this report is
[`docs/evidence/2026-12-03-phase3-verify/`](../../evidence/2026-12-03-phase3-verify/README.md). Its
`check.py` confirms that every evidence path cited here exists and is tracked, that every number quoted from P3-6, P3-7
and P3-8 equals those packages' `check.py --summary-json` output, that every deviation id named in a phase-3 package
doc has a row in [inventory §16](../contract-inventory.md#16-java-port-recorded-deviations-phases-2-and-3), and that
every package doc and evidence path ADR-020 cites exists and is tracked.

## Phase-3 items and where each is proven

| Item | Result | Tree | Evidence |
|---|---|---|---|
| Integration test port (`RealServicesDeliverCommandToSimulatorIT`) | Ported in phase 2; passes for the Java and the Go service set | phase 2: `fb66a3c` (P2-10); phase 3: `9794461` (clean verify) | [`docs/evidence/2026-11-28-phase2-verify/`](../../evidence/2026-11-28-phase2-verify/README.md); the clean verify of the final tree in this report's evidence directory |
| Lab reliability with Java images | Passed: the `java` lab cell (every service from its Java image) passed all 8 scenarios of the unchanged lab script, with every table equal across the logical backup, and the 4 Java image checks passed | java-track `af56093`, fingerprint `4dec8c48…` | [`docs/evidence/2026-12-03-phase3-lab-matrix/`](../../evidence/2026-12-03-phase3-lab-matrix/README.md); [P3-6.md](P3-6.md) |
| Go/Java cross matrix | Passed: the lab cells `cp-go-sim-java` and `cp-java-sim-go` (Go control plane with the Java simulator, and the reverse), the 6 race-built runtime-matrix combinations (no Java service, every service Java, and each Java service alone among Go services), and the 3 Go image checks; every Go and Java `/metrics` body equals the golden file | java-track `af56093`, fingerprint `4dec8c48…` | [`docs/evidence/2026-12-03-phase3-lab-matrix/`](../../evidence/2026-12-03-phase3-lab-matrix/README.md); [P3-6.md](P3-6.md) |
| Mixed gateways with failover | Passed: 2 lab cells with a Go and a Java gateway (the killed gateway Go, then Java) and 4 SIGKILL failover runs under load (both directions, with the Go or the Java control plane); every device moved to the surviving gateway, every command succeeded and took effect exactly once | java-track `af56093`, fingerprint `4dec8c48…` | [`docs/evidence/2026-12-03-phase3-mixed-gateways/`](../../evidence/2026-12-03-phase3-mixed-gateways/README.md); [P3-7.md](P3-7.md) |
| Console e2e | Passed: the console's static files, REST path and WebSocket path through nginx against the Go and the Java services; the Go and the Java WebSocket probe received the same message sequence and payload shapes against both | java-track `af56093`, fingerprint `4dec8c48…` | [`docs/evidence/2026-12-03-phase3-console-e2e/`](../../evidence/2026-12-03-phase3-console-e2e/README.md); [P3-8.md](P3-8.md) |
| Behaviour differences | Every difference found or closed in phase 3 is in the table below and in inventory §16 | this package's tree | this report; [`contract-inventory.md` §16](../contract-inventory.md#16-java-port-recorded-deviations-phases-2-and-3) |

The clean verify of the final code (`java/scripts/mvn -B clean verify` with `FLEETRELAY_REQUIRE_INTEGRATION=1`), on
java-track `9794461` with this package's documentation changes: 1228 tests in 155 test classes, no
failure, error or skip, with `RealServicesDeliverCommandToSimulatorIT`, `TestMappingTest` and `TestMappingReportsIT`
among them ([`docs/evidence/2026-12-03-phase3-verify/`](../../evidence/2026-12-03-phase3-verify/README.md),
`verify-summary.txt`). Its code fingerprint is the one below; commits merged after it change only `docs/`, and the
evidence `check.py` compares the recorded fingerprint with the tree it runs on.

## Results of the verification runs

Each table below is formatted by this report's `check.py` from the package's own `check.py --summary-json`, which
recomputes every value from the raw files; the check fails when a row here differs. "Outcomes" counts the attempts of
a cell by the outcome the package check derives. Every counted attempt of P3-6, P3-7 and P3-8 passed on its first
attempt: no attempt failed, was interrupted, was host interference or was superseded.

### P3-6 results

Lab cells (`go`, `java`, `cp-go-sim-java`, `cp-java-sim-go`), runtime-matrix combinations (`rm-*`) and image checks
(`img-*`; the `-go` ones check a Go image) of
[`docs/evidence/2026-12-03-phase3-lab-matrix/`](../../evidence/2026-12-03-phase3-lab-matrix/README.md). The lab's
recovery times in that directory are single observations on a shared host, not performance results, and are not
quoted here.

| Cell | Attempts | Outcomes | Latest attempt | Latest outcome |
|---|---|---|---|---|
| cp-go-sim-java | 1 | passed 1 | p3-6-cp-go-sim-java-1 | passed |
| cp-java-sim-go | 1 | passed 1 | p3-6-cp-java-sim-go-1 | passed |
| go | 1 | passed 1 | p3-6-go-1 | passed |
| img-control-api | 1 | passed 1 | p3-6-img-control-api-1 | passed |
| img-control-api-go | 1 | passed 1 | p3-6-img-control-api-go-1 | passed |
| img-device-sim | 1 | passed 1 | p3-6-img-device-sim-1 | passed |
| img-dispatcher | 1 | passed 1 | p3-6-img-dispatcher-1 | passed |
| img-dispatcher-go | 1 | passed 1 | p3-6-img-dispatcher-go-1 | passed |
| img-stream-gateway | 1 | passed 1 | p3-6-img-stream-gateway-1 | passed |
| img-stream-gateway-go | 1 | passed 1 | p3-6-img-stream-gateway-go-1 | passed |
| java | 1 | passed 1 | p3-6-java-1 | passed |
| rm-all | 1 | passed 1 | p3-6-rm-all-1 | passed |
| rm-control-api | 1 | passed 1 | p3-6-rm-control-api-1 | passed |
| rm-device-sim | 1 | passed 1 | p3-6-rm-device-sim-1 | passed |
| rm-dispatcher | 1 | passed 1 | p3-6-rm-dispatcher-1 | passed |
| rm-none | 1 | passed 1 | p3-6-rm-none-1 | passed |
| rm-stream-gateway | 1 | passed 1 | p3-6-rm-stream-gateway-1 | passed |

### P3-7 results

Lab cells (`a-go`: gateway-a Go and gateway-b Java; `a-java`: the reverse) and failover runs
(`fo-<gateway-a>-<gateway-b>-rest<control plane>`) of
[`docs/evidence/2026-12-03-phase3-mixed-gateways/`](../../evidence/2026-12-03-phase3-mixed-gateways/README.md). The
second table gives each failover run's submissions (N), the killed and the surviving gateway, the commands that crossed
the failover (kind 1: in flight on the killed gateway; kind 2: accepted during the move and routed again), and the
devices that moved to the surviving gateway.

| Cell | Attempts | Outcomes | Latest attempt | Latest outcome |
|---|---|---|---|---|
| a-go | 1 | passed 1 | p3-7-a-go-1 | passed |
| a-java | 1 | passed 1 | p3-7-a-java-1 | passed |
| fo-go-java-restgo | 1 | passed 1 | p3-7-fo-go-java-restgo-1 | passed |
| fo-go-java-restjava | 1 | passed 1 | p3-7-fo-go-java-restjava-1 | passed |
| fo-java-go-restgo | 1 | passed 1 | p3-7-fo-java-go-restgo-1 | passed |
| fo-java-go-restjava | 1 | passed 1 | p3-7-fo-java-go-restjava-1 | passed |

| Run | Submissions | Gateways | Crossing commands | Devices |
|---|---|---|---|---|
| p3-7-fo-go-java-restgo-1 | N 45 | killed gateway-a, surviving gateway-b | kind 1 0, kind 2 4 | devices moved 4 of 4 |
| p3-7-fo-go-java-restjava-1 | N 45 | killed gateway-a, surviving gateway-b | kind 1 0, kind 2 4 | devices moved 4 of 4 |
| p3-7-fo-java-go-restgo-1 | N 45 | killed gateway-a, surviving gateway-b | kind 1 0, kind 2 4 | devices moved 4 of 4 |
| p3-7-fo-java-go-restjava-1 | N 45 | killed gateway-a, surviving gateway-b | kind 1 1, kind 2 4 | devices moved 4 of 4 |

### P3-8 results

The console e2e against the Go services (`go`) and the Java services (`java`) of
[`docs/evidence/2026-12-03-phase3-console-e2e/`](../../evidence/2026-12-03-phase3-console-e2e/README.md). In both runs
the Go and the Java probe received `authenticated`, `snapshot`, `lease.changed` and then the `command.status` messages,
in the same order, with the same payload shapes ([P3-8.md](P3-8.md)).

| Run | Attempts | Outcomes | Latest attempt | Latest outcome |
|---|---|---|---|---|
| go | 1 | passed 1 | p3-8-go-1 | passed |
| java | 1 | passed 1 | p3-8-java-1 | passed |

## The code the verification runs describe

P3-6, P3-7 and P3-8's counted runs all carry one code fingerprint: the SHA-256 over the sorted
`<path> <SHA-256 of the file>` lines of every file `git ls-files --cached --others --exclude-standard` lists, except
files under `docs/` and the root `README.md`. This package changes only `docs/` and `README.md`, so its tree has the
same fingerprint. Fingerprint: `4dec8c48ea2e976f7bc2af753e143b2638e50415a62e0980851ac09a503b138c`, taken on java-track
`af5609370109f24ced88f4f64bcc78855397e9c7` (P3-21). Every commit merged into java-track after it
changes only `docs/` (P3-6, P3-7, P3-8, the dispatcher leadership ADR and the runbook's Java section), so the
fingerprint is unchanged; this report's `check.py` recomputes it on its own tree. `java/scripts/evidence-complete` on
the three evidence directories (this package's acceptance) checks that every published counted run records it and
that it equals the fingerprint of this tree.

Earlier phase-3 evidence describes the tree its package was built on, not the final tree:

| Package | Evidence | Tree it describes | Later merged packages that touched the same modules |
|---|---|---|---|
| P3-1 (harness; Go reference runs only) | [`2026-12-02-phase3-harness/`](../../evidence/2026-12-02-phase3-harness/README.md) | `3f05601` (P3-13) with P3-1's uncommitted changes, merged as `cd7d082` | `java/scripts`, `java/fleetrelay-test-support`: P3-15 (`61b1123`), P3-17 (`4fa1b5c`), P3-19 (`0d7d85b`). The Go reference runs prove the harness only; they are not part of the Go/Java comparison. |
| P3-3 (store half-open and login bounds) | [`2026-12-02-phase3-pg-half-open/`](../../evidence/2026-12-02-phase3-pg-half-open/README.md) | `61b1123` (P3-15) with P3-3's uncommitted changes, merged as `1d55d53` | `java/fleetrelay-store`, `java/dispatcher`, `java/control-api`: P3-10 (`3304716`, dispatcher HTTP server only); P3-20 (`e8c8c42`: the store's pool wakes a backing-off connection creator; control-api turns off the JDK's negative name cache); P3-21 (`af56093`, a test method in `PgUrlAndSqlTest`) |
| P3-10 (dispatcher and gateway HTTP defaults) | [`2026-12-03-phase3-http-defaults/`](../../evidence/2026-12-03-phase3-http-defaults/README.md) | `4fa1b5c` (P3-17) with P3-10's uncommitted changes, merged as `3304716` | `java/fleetrelay-runtime`, `java/dispatcher`, `java/stream-gateway`: P3-18 (`489f533`, a test class only); P3-20 (`e8c8c42`, a new runtime class `GoDns`, called by control-api only) |
| P3-12 (GoWire cancel in the test harness) | [`2026-12-02-phase3-gowire-cancel/`](../../evidence/2026-12-02-phase3-gowire-cancel/README.md) | P3-12's package tree over `afb5619` (the base copy and the probe name it), merged as `0c5a5a3` | `java/fleetrelay-it`: none |
| P3-19 (Java image build and device-sim readiness) | [`2026-12-03-phase3-java-image-readiness/`](../../evidence/2026-12-03-phase3-java-image-readiness/README.md) | `1d55d53` (P3-3) with P3-19's uncommitted changes (fingerprint `e366e03a…`), merged as `0d7d85b` | the lab runs build every Java image: P3-10 (`3304716`, dispatcher, stream-gateway and runtime HTTP server settings) merged before P3-19 and after its runs; P3-18 (`489f533`, a test class); P3-20 (`e8c8c42`, store and control-api). These runs are readiness proofs, not counted phase-3 results. |
| P3-20 (PostgreSQL restart under full-lab load) | [`2026-12-03-phase3-pg-restart/`](../../evidence/2026-12-03-phase3-pg-restart/README.md) | `489f533` (P3-18) with P3-20's uncommitted changes (fingerprint `eabafe8f…`), merged as `e8c8c42` | P3-21 (`af56093`, a store test method). Its lab runs are proofs of the fix, not counted phase-3 results. |

## Behaviour differences

Every Go/Java behaviour difference found or closed in phase 3, and the phase-2 deviations phase 3 closed. Each row names
its inventory §16 row by id (a follow-up or finding closed with a row is named in that row's status, as FU-4 and F05 in
D-30's), and §16 carries the Go and Java behaviour in full. Three differences have no §16 row: the Jackson merge
difference P3-4 fixed before it merged and the control-api difference P3-20 closed, both listed under "Other findings of
phase 3" because the fix brought Java to Go's behaviour and recorded no deviation change, and the open negative name
cache of the other three services, listed after the tables. "Fix" names the change that closed it; an open row names
the accepted deviation and its approval basis.

### Closed in phase 3

| id | Package | Symptom | Cause | Fix | Pinned by |
|---|---|---|---|---|---|
| D-22 (FU-1) | P3-2 | A keyword/value `DATABASE_URL`, a URL completed by `PGPASSWORD` or another `PG*` variable, or `postgres:///db` with `PGHOST`/`PGPORT` made Java exit 1 (or dial `localhost:5432`) where pgx opens the database. | `PgUrl` accepted only URLs and did not merge the `PG*` variables. | `PgUrl` resolves the string as pgx does; settings JDBC cannot express fail closed (P3-2-D1 to P3-2-D24 below). | `PgUrlDifferentialTest` (212 golden rows); `keywordValueDsnWithPgPassword` on control-api and the dispatcher |
| FU-4, F05 (in the status of §16 D-30) | P3-3 | A half-open PostgreSQL path or a login that never completes hung a dispatcher store call, and on control-api only the per-request bound ended it. | JDBC has no context deadline; Go's pgconn sets the connection deadline when the context ends. | The store bounds every call (watchdog at 35 s closes the TCP socket and aborts the connection) and every login (min(10 s, connect_timeout)) for both services; AM17's local login executor is retired. D-30 stays for `STORE_BOUND`. | `StoreHalfOpenIT`, `StoreDeadlineTest`, `StoreLoginBoundTest`, `HungStoreReplyIT`, `DispatcherPostgresHalfOpenIT`, `LeadershipHalfOpenIT` and the others listed in the D-30 row |
| D-20 (FU-2) | P3-4 | A body whose JSON was not strict UTF-8 got 400 and nothing was stored; Go stores U+FFFD (201) or reports an unknown key (400). | control-api rejected ill-formed UTF-8 up front (`GoDecode.requireUtf8`). | The core readers decode as Go: one U+FFFD per ill-formed byte in strings, an unknown name for a key. The `payload` case stays open as `rest-raw-invalid-utf8`. | `ControlHttpContractTest.invalidUtf8BecomesReplacementCharacters`; `RestDecodeDifferentialTest` |
| D-21 (FU-2) | P3-4 | A number over 10 000 digits got 400; Go accepts any length within the 1 MiB body. | Jackson's `maxNumberLength` of 10 000. | `GoJson.MAX_NUMBER_LENGTH` = 1 048 576 (the body cap) on the mapper and the REST reader, so every reader of the command payload agrees. | `RestDecodeDifferentialTest`; `CommandPathNumberLimitTest`; `DeliveryNumberLimitTest` |
| case-insensitive-name-fold, core-records-u017f-key-fold | P3-4 | U+017F did not match `s`, and under a `tr` locale `DEVICE_ID` missed `device_id`. | Jackson's case-insensitive matching lower-cases with the JVM locale and does not know Go's `foldName`. | `GoNames` maps each member name to the canonical property name (exact, then Go's fold), locale-free, in all three readers and for records. | `GoNamesTest`; `RestDecodeDifferentialTest` |
| gojson-mapper-limits (number part), jackson-limits (number part) | P3-4 | Numbers over 10 000 digits failed on the mapper (console, delivery and outbox paths). | Same Jackson limit. | Same limit change. Strings, names and the journal keep their recorded limits. | `RestDecodeDifferentialTest`; `DeliveryNumberLimitTest` |
| type-binding-coercion (REST part) | P3-4 | `[["a"]]` in `device.capabilities` was flattened to `["a"]`; null elements were kept as null. | Jackson's coercion for `List<String>`. | `GoStringSlice` with Go's slot reuse; `[["a"]]`, `[{}]`, `[1]`, `[true]`, `"a"`, `{}` are 400; `[null]` is `[""]`. | `RestDecodeDifferentialTest`; `ControlHttpPostgresIT.restDecodeRowsMatchGo` |
| getcommand-body-limit | P3-13 (found by P3-4) | A terminal pending delivery whose `GET /v1/commands/{id}` reply exceeded 1 MiB was never acked and was looked up again on every reclaim pass. | `ControlClient.getCommand` decoded only the first 1 MiB. | `getCommand` reads the first value with no size cap through the console decoder. | `ControlClientReplyTest`; `LargeStatusReplyRetireIT`; `DeliveryNumberLimitTest.commandStatusReplyKeepsEveryPayload` |
| FU-3 | P3-5 | A `REDIS_ADDR` starting with `/` failed in the gateway and the dispatcher. | Both parsed only `host:port`. | `GatewayRedis.uri` and `LettuceRedisOps.uri` dial a unix socket for a leading `/` (epoll added to the gateway). | `GatewayRedisUriTest`, `LettuceRedisUriTest`, `GatewayRedisUnixSocketIT`, `DispatcherRedisUnixSocketIT` |
| null-command-delivery-entry | P3-5 | A JSON `null` command threw `NullPointerException`; the rest of the reply was not routed, and with the entry at the head of the PEL the entries claimed after it never were. Any exception from one entry stopped its reply. | `GoJson.read` returns null, which `route` dereferenced; the loop caught exceptions around the whole reply. | Zero `Command` as `encoding/json` gives; `routeEach` isolates each entry. | `DeliveryNullEntryIT`; `DeliveryBatchIsolationTest` |
| payload-struct-conversion | P3-5 | Out-of-range numbers became Infinity instead of null, `-0` became +0, an integer of about 310 digits emptied the whole Struct, deep nesting overflowed the stack and ended the delivery thread. | The `JsonNode` conversion and its recursion. | `GoPayloadStruct`: `strconv`'s rules and an explicit stack. | `DeliveryStructPayloadDiffTest` (golden `payloadgen.txt`, 1280 rows) |
| readyz-background-ctx | P3-5 | An abandoned gateway `/readyz` kept its control-api GET and its thread until control-api answered. | Both calls ran on `Ctx.background()`. | The request's `CloseWatch` context; the PING wait is cancellable. | `GatewayReadyzCancelIT`, `GatewayReadyzRedisCancelIT` |
| tomcat-defaults-dispatcher, tomcat-defaults-gateway | P3-10 | HEAD replies without the GET length, no close on unread bodies and `Expect`, an early `100`, `Keep-Alive` fields and a 100-request cap, an 8 KiB head limit, a 100-field cap, 60 s timeouts, 400 for relaxed target characters, chunked small replies, framework lines on stdout. | Tomcat's and Boot's defaults on the two services (control-api had its own settings). | `GoTomcatDefaults` and `GoServerRules` give both services control-api's connector values and Go's connection rules; the remainder is the three open rows below. | `DispatcherHttpDefaultsDiffIT`, `GatewayHttpDefaultsDiffIT`, `GoServerRulesTest` ([evidence](../../evidence/2026-12-03-phase3-http-defaults/README.md)) |

The phase-2 text of the two tomcat-defaults rows said a `Connection: close` reply without a length used identity
framing; P3-10's measurement shows those replies were chunked where Go sends `Content-Length` (Go chunks only a body
over 2048 bytes). §16 carries the correction.

### Open in phase 3: recorded or accepted

| id | Package | Symptom | Cause | Accepted deviation and approval basis | Pinned by |
|---|---|---|---|---|---|
| P3-2-D1 to P3-2-D24 | P3-2 | A connection-string setting JDBC cannot express stops startup with a message naming the setting (D21: a `jdbc:` URL is accepted where pgx rejects it). | The JDBC driver cannot reproduce what pgx does with the setting; the cause of each row is in the table below. | Fail closed, never connect where pgx would not (P3-2 contract scope 1); D21 is a Java-only extension kept from phase 2. | `PgUrlDifferentialTest` (see the table below) |
| verify-full-common-name | P3-2 | In `verify-full`, a PostgreSQL server whose certificate (signed by the configured root) carries the host name only in its subject common name is accepted by Java and refused by Go. | The driver's default host-name verifier falls back to the common name when the certificate has no DNS subject alternative name, as libpq does; Go (1.15 and later) uses only subject alternative names. | None: no approval basis. P3-2 recorded it as a residual risk and P3-3 left it unfixed; it is open here and a follow-up below. The chain check is the same and the common name must equal the host name, so Java does not reach a different server. | Not pinned (no test uses a certificate with only a common name) |
| D-30 | P2-3, P3-3 | A hung store-backed control-api request gets 500 after 35 s; Go waits for the client. | `STORE_BOUND`, kept as the outer bound. | AM16; removing it and measuring the cost is a phase-4 follow-up. | `StoreBoundTest`, `ControlApiProcessIT`, `HungStoreReplyIT` |
| dispatcher-store-bounds | P3-3 | The dispatcher's `/readyz` answers 503 after at most 35 s on a hung store; startup against a silent PostgreSQL exits 1 after about 10 s (Go about 121 s). | The store's call and login bounds. | Recorded (FU-4); a bounded failure where Go waits. | `DispatcherPostgresHalfOpenIT`, `DispatcherLoginTimeoutIT`, `DispatcherStartupSignalIT` |
| store-pool-internals | P3-3 | Not client-visible: Hikari validation 2 s; a custom socket factory with its own close semantics keeps them; frozen-TLS leadership reads outside `Ctx` end within 4 s. | Pool and driver internals. | Recorded. | `StoreSocketFactoryIT`, `LeadershipHalfOpenIT` |
| rest-raw-invalid-utf8 | P3-4 | A `payload` string or key with ill-formed UTF-8 is 400 in Java; Go stores it in memory mode (201) and fails with 500 in durable mode unless a later clean `payload` replaced it. | `RawJson` holds the payload as a Java `String`. | AM13 c (the remaining part of D-20); P3-4 contract scope: recorded, fail-closed. | `RestDecodeDifferentialTest` (`RAW_ILL_FORMED_REST`), `restDecodeRowsMatchGo` |
| mapper-repeated-object-keys | P3-4 | The mapper and the journal reader replace a repeated struct key. | Records cannot be merged into. | Recorded; only a foreign writer produces the input. | `RestDecodeDifferentialTest` (`MAPPER_RECORDED`) |
| rest-number-beyond-body-cap | P3-4, P3-5 | A number longer than 1 048 576 characters is refused by the core readers; in a stream entry's payload it makes the gateway ack the entry as malformed, where Go delivers the command with null at that key. | The new number limit, applied by the outer `GoJson.read` of the command. | Recorded; no request under control-api's body cap can carry it, so only a writer other than control-api can put such an entry on the stream. | row `number-int-1048577` |
| controlclient-error-text, controlclient-invalid-utf8-body, controlclient-syntax-error-timing (widened by P3-13) | P2-7, P3-13 | Since `getCommand` shares the console decoder, its reply behaves like a console body: an empty body reads `Get "<url>": EOF` where Go's text is `EOF`; invalid UTF-8 inside `Command.payload` becomes U+FFFD where Go keeps the raw bytes; a syntax error on a held connection is reported at EOF. The retire outcome does not change: `retireIfTerminal` reads only the status and treats every error as not terminal, as Go does. | The console decoder (P2-7), now also on the `getCommand` reply. | Recorded (P2-7's documented rows, widened by P3-13). | `ConsoleProtocolIT.controlApiBodiesAreDecodedLikeGosDecoder` covers the matched part; otherwise none |
| http-head-above-64kib-dispatcher, http-head-above-64kib-gateway | P3-10 | A request head over 65536 bytes gets 400 and a close; Go serves up to 1 MiB + 4 KiB. | Tomcat allocates the head buffer per processor. | AM11 (the bound of D-12). | `PIN_HEAD_65537`, `PIN_HEAD_1048576` |
| http-503-closes-keepalive-dispatcher-gateway | P3-10 | A 503 on a keep-alive connection closes it; Go keeps it. | Tomcat's `statusDropsConnection`, no setting. | AM5 (as D-HTTP-2); P2-3 AM8 rejected a forked `Http11Processor`. | `PIN_READYZ_503` |
| D-10 on the dispatcher and the gateway | P3-10 | (1) A 1-digit chunk-size line of exactly 4094 bytes gets Tomcat's 400 page and a close where Go serves the route's reply and keeps the connection. (2) From 4095 bytes both reject the line, but Go sends the route's own reply and Java Tomcat's 400 page. (3) A chunked body that ends inside the chunk-size line gets the 400 page and a close instead of the route's 404 with `Connection: close`. | (1) and (2): Tomcat counts the 4092-byte extension limit from the `;`, while Go's chunked reader takes up to 4094 bytes before the CRLF. (3): while `GoServerRules` drains the unread body, Tomcat's chunked reader reaches the end of the stream inside the line and answers its own 400; the extension limit plays no part. | AM8, extended by P3-10 (the narrower of the two possible differences). | `PIN_CHUNK_EXT_4094`, `PIN_CHUNK_EXT_4096` |
| D-HTTP-2 (500 after a hung store call) | P3-3 | A 500 on a keep-alive connection closes it. | Tomcat's `statusDropsConnection`. | AM5 (the existing D-HTTP-2 row). | `HungStoreReplyIT.frozenRequestFailsAndTheServiceAnswersAfterTheThaw` |
| device-sim-image-healthcheck | P3-19 | The Java device-sim image has a Docker healthcheck that passes after the first accepted session; the Go image has none. | The frozen lab assumes devices are registered when `compose up --wait` returns, which only the Go simulator's start-up speed made true. | P3-19 contract item 3; not a client contract. | `ReadyFileTest`; `service-image-check` |

P3-2's fail-closed settings (each a §16 row; the cause column of §16 cites pgx's source):

| id | Setting | Symptom | Cause | Pinned by |
|---|---|---|---|---|
| P3-2-D1 | `host` that is an absolute path, including the default socket directory | startup fails, message `host` | JDBC cannot dial a unix socket; `localhost` would be a different server | golden |
| P3-2-D2 | explicit `passfile` or `PGPASSFILE` | startup fails, message `passfile` (no path) | pgconn may fill an empty password from the file; the driver cannot | golden |
| P3-2-D3 | the default passfile exists and the password is empty | startup fails, message `passfile` | the same read as D2, for the default path | `passfileAndHomeTlsDefaultsAreInjectable` |
| P3-2-D4 | `service` or `PGSERVICE` | startup fails, message `service` | pgconn merges the service file (it can set the host and the password); the driver does not read it | golden |
| P3-2-D5 | `servicefile` or `PGSERVICEFILE` | startup fails, message `servicefile` (a rejection Go does not make) | the driver does not read the file | golden |
| P3-2-D6 | `sslsni` | startup fails, message `sslsni` | the driver's `sslsni` is not pgconn's SNI flag | golden |
| P3-2-D7 | `krbspn` | startup fails, message `krbspn` | GSSAPI has no JDBC equivalent | golden |
| P3-2-D8 | `krbsrvname` | startup fails, message `krbsrvname` | the same as D7 | golden |
| P3-2-D9 | `statement_cache_capacity` | startup fails, message names the key | pgx's statement cache has no JDBC equivalent | golden |
| P3-2-D10 | `description_cache_capacity` | startup fails, message names the key | the same as D9 | golden |
| P3-2-D11 | `default_query_exec_mode` | startup fails, message names the key | pgx's query execution mode has no JDBC equivalent | golden |
| P3-2-D12 | several hosts | startup fails, message `host` | pgconn stops at a host that refuses the login; the driver moves on to the next host | golden; `hostRulesMatchPgxAndHostListsFailClosed` |
| P3-2-D13 | `sslrootcert=system` | startup fails, message `sslrootcert` | pgx uses Go's system pool and forces `verify-full`; the driver's trust store holds other roots | golden |
| P3-2-D14 | `sslcert` and `sslkey` outside `disable` | startup fails, class `tls` | pgconn loads and decrypts the PEM pair while parsing; the driver reads its own key formats | golden |
| P3-2-D15 | `target_session_attrs` `primary`, `standby`, `prefer-standby` | startup fails, message `target_session_attrs` | pgx checks `pg_is_in_recovery()`; the driver checks `transaction_read_only` | golden; `driverPropertiesAreNotStartupParameters` |
| P3-2-D16 | an empty user | startup fails, message `user` | pgconn sends no user and the server refuses the startup; the driver would pick a user itself | golden |
| P3-2-D17 | `timezone`, `client_encoding`, `DateStyle` (also in `options`), or `application_name` only in `options` | startup fails, message names the key or `options` | the driver sends its own values of these parameters and sets `application_name` after it connects | golden; `driverPropertiesAreNotStartupParameters` |
| P3-2-D18 | a runtime parameter name that is empty or holds `-`, `=`, a backslash or white space | startup fails, message names the parameter | the server rewrites `-` and splits at `=` in `-c name=value`; pgconn sends the name as it is | golden |
| P3-2-D19 | a host or database the JDBC URL does not reproduce | startup fails, message `host` or `database` | the driver's URL parser would read a different host or database | golden |
| P3-2-D20 | percent-escapes that decode to bytes that are not UTF-8 | startup fails, class `url` | a Java string cannot hold the bytes without a replacement character | `PgUrlAndSqlTest.escapesThatAreNotUtf8FailClosedOutsideTheFragment` (P3-21); the golden is UTF-8 text and has no Go row (P3-2.md) |
| P3-2-D21 | a `jdbc:postgresql:` URL | accepted and passed through; pgx rejects it | a Java-only extension kept from phase 2 | golden (`closed-jdbc-url`); `defaultsAndJdbcPassThrough` |
| P3-2-D22 | `verify-ca`/`verify-full` with no `sslrootcert` and no home `root.crt` | startup fails, class `sslrootcert` | pgx verifies against Go's system pool; the driver reads only the home `root.crt` | golden; `trustAnchorsAndTheDriverDefaultPairFailClosed` |
| P3-2-D23 | the driver's default `postgresql.crt` with `postgresql.pk8` | startup fails, class `tls` | the driver presents that pair; pgconn's default key is `postgresql.key` | `trustAnchorsAndTheDriverDefaultPairFailClosed` |
| P3-2-D24 | `connect_timeout` above 2147483 seconds | startup fails, class `connect-timeout` | the driver multiplies the value by 1000 in a 32-bit `int` | golden |

"golden" is `PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection`.

Open difference without a §16 row: the negative name cache of the dispatcher, the stream-gateway and the device
simulator (P3-20). These services keep the JDK's 10 s cache of a failed name lookup, where Go caches no failed lookup,
so after a peer's name fails to resolve they can keep failing to reach it for up to 10 s after it resolves again. Cause:
P3-20 turned the cache off in control-api only (`GoDns.noNegativeCache()`), the service whose lab read failed. P3-20
records no deviation change and no phase-3 run failed on it, so it is not a recorded deviation; it is not pinned, and
the fix is a follow-up below.

### Other findings of phase 3 (no §16 row)

- P3-4: Jackson's global merge setting dropped Go's null no-op for repeated scalar keys; found by the differential rows
  and fixed inside P3-4 before it merged (merge only struct and `[]string` members). The pgx helper's local time zone
  was the helper's environment, not a service difference.
- P3-5: the `PresenceGenerationIT` race (test only: `awaitStatus` after a client cancel is not a barrier, so the IT
  could pass with an unconditional presence delete); fixed in P3-5 by waiting for the gateway's cleanup.
- P3-12, P3-14, P3-16, P3-18: test-only races and harness defects (the GoWire exchange on interrupt, waits for the
  gateway's session cleanup, two control-api fixture races, `TomcatCloseProbeIT` `g7`). No deviation (each package doc,
  "Deviation changes for P3-9" or "Semantics").
- P3-19: the Java image build failed its Maven distribution check on a clean cache (build only), and the lab's
  `online()` raised on `{"devices":null}`, which Go and Java both return for an empty device table (a lab harness
  defect). The device-sim readiness race is the `device-sim-image-healthcheck` row.
- P3-1, P3-11, P3-15, P3-17: harness and evidence changes, no service behaviour.
- P3-6, P3-7, P3-8: no client-observable difference, and no deviation change (each package doc). P3-6 compared one
  timing: in `postgres_sigkill_committed_command_recovery` both dispatchers stop when the connection that holds their
  leadership breaks and are restarted by the container runtime, as Go's dispatcher does; the Java dispatcher's restart
  includes the JVM and Tomcat start, and the extra time lies in the interval that holds the restart. Every value is
  inside the lab's pass conditions and is a single observation; start-up time is a phase-4 question. P3-7 compared the
  Go and the Java gateway's failover behaviour (session generations, presence, re-routing of a command sent to the
  killed gateway, open sessions of the killed gateway, reconnects) and found them the same; the retirement of the killed
  gateway's pending entries is not exercised by either runner (see the residual risks). P3-8 found the console image is
  not byte-reproducible between two builds of the same `web/` files, which is not a Go/Java difference.
- P3-21: a JUnit pin for P3-2-D20 (70 escapes that are not UTF-8, in every decoded URL component, fail with class
  `url`; valid escapes reach the settings; ordinary bad escapes in the query drop the pair; the fragment is not
  decoded strictly). No behaviour change and no new deviation (P3-21.md, "Deviation change for P3-9").
- P3-20 (a Go/Java difference closed in phase 3): in the all-Java lab, found by P3-19's runs, the Java control-api did
  not answer the lab's 3 s command read after the PostgreSQL SIGKILL and restart. Cause: the JDK keeps a failed name
  lookup for 10 s, and Hikari's connection creator sleeps up to 5 s between failed dials. Fix: control-api turns the
  negative cache off before its first lookup (`GoDns`), and a borrow that finds no idle connection wakes a sleeping
  creator (`PostgresStore.WakingPool`). Pinned by `GoDnsTest`, `PoolCreatorWakeTest`, `PoolCreatorWakeIT` and
  `PgRestartUnderLoadIT`. Both changes bring Java to Go's behaviour on the lab's path, so no §16 row is added or removed
  (P3-20.md, "Deviation changes for P3-9").

## Deviations that apply to every Tomcat-based Java service

control-api, the dispatcher and the stream-gateway all run on embedded Tomcat 11.0.27. Since P3-10 the dispatcher and
the gateway use control-api's connector values, so these rows apply to all three (listed once here; the per-service
rows above are the measured instances):

| id | Difference | Services |
|---|---|---|
| D-24 | A `Host` header with a `_` (for example `control_api`) gets Tomcat's 400 page and a close before any route runs; Java services are addressed by RFC 1123 host names (AM14 d). The other request heads D-24 lists (a port that is not a number, `/%2e%2e/` paths, `http:/` and `httpx://` targets, white space after a chunk size) were measured on control-api only. | `_` Host: control-api, dispatcher, stream-gateway (AM14 d); the other heads: control-api measured, dispatcher and gateway share the parser (not measured) |
| D-HTTP-1 | No reason phrase in the status line. | control-api measured; dispatcher and gateway share the setting (not measured) |
| D-HTTP-2, http-503-closes-keepalive-dispatcher-gateway | 400, 500 and 503 replies carry `Connection: close` and close the connection. | control-api (D-HTTP-2); dispatcher and gateway (measured on `/readyz` 503) |
| D-12, http-head-above-64kib-* | A request head over 64 KiB gets 400 (Go: 1 MiB + 4 KiB, then 431). | all three |
| D-10 | Chunk extensions are limited to 4092 bytes counted from the `;`. | all three |
| D-11 | HTTP/1.0 requests get an `HTTP/1.1` status line. | control-api measured; dispatcher and gateway share the setting (not measured) |
| D-27 | `maxTrailerSize` 8192 counts the whole trailer section. | control-api measured; dispatcher and gateway share the setting (not measured) |

What P3-10 keeps of `tomcat-defaults-gateway` and `tomcat-defaults-dispatcher` is exactly the head limit, the 503
close and D-10; the rest of those rows is closed.

## What phase 3 does not prove

- No physical devices: the devices are the device simulator, in containers on one host.
- No browser rendering: the console e2e drives the console's protocol and checks its messages, not what a browser draws.
- No performance claims: phase 3 quotes no throughput or latency as a result; single observations in package docs are
  labelled as such. Performance is phase 4.
- A single host: every run is on one shared machine, with Docker networking between containers.
- The Go reference runs of P3-1 prove the harness only.

## Residual risks carried from the package docs

Each package doc's "Residual risks" section has the full text; the risks still open on the final tree are:

- P3-1 (harness): evidence completeness rests on the runners' own ledger records; the host-name search does not look
  inside compressed content; the provenance check reads image tags when the first container appears.
- P3-2: an unset `pool_max_conns` counts CPUs differently from `runtime.NumCPU` under an affinity mask; `0` lifetimes
  are left at Hikari's default; unset `connect_timeout` gives up after 10 s where pgx waits; the driver sends the JVM's
  time zone; `pool_min_conns` maps to Hikari's minimum idle; `verify-full` falls back to the certificate's common name
  where Go uses only subject alternative names (`verify-full-common-name`, open; see the follow-ups); `Sources.system()`
  is now covered by `PgUrlSystemSourcesTest` (P3-3); P3-2-D20, which P3-2 left without a test pin, is pinned by P3-21.
- P3-3: control-api keeps two 35 s layers on store routes (the cost of `STORE_BOUND` is phase 2's single
  observations); no cancel request is sent when a bound fires; outside store calls a read on a frozen TLS path can take
  up to 70 s; the process tests run plain connections only.
- P3-4: `GoNames` sits on Jackson internals; the fold-tie order uses `getDeclaredFields()`; the request field table is
  written by hand; `ControlHttpPostgresIT` needs the Go toolchain. (The empty-Struct risk it lists ended with P3-5.)
- P3-5: `CloseWatch` does not fire for a client that resets the connection; protobuf's serialization of a Struct
  nested near Go's limit can overflow the stack on the sending thread; the 1280 golden rows are the only literals
  compared one by one; the gateway's epoll transport is first used in images by P3-6 to P3-8.
- P3-10: the pins are Tomcat 11.0.27's bytes; the connection cap and the dispatcher's `/metrics` 503 are not measured;
  replies over 2048 bytes are covered only by `GoServerRulesTest`; a handler that flushes and then writes loses the
  later bytes.
- P3-12: the base copy follows JDK 25.0.5's `HttpClientImpl.send`; the holds do not drive every interleaving.
- P3-13: the whole reply is held in memory while it is decoded, as in Go; `openSession` and `/readyz` keep their 1 MiB
  cap. (The 10 000-digit number limit it lists ended with P3-4.)
- P3-14, P3-16, P3-18: the tests keep fixed waits (2 s for cleanup and readiness, 8 s for the idle writer), and
  `TomcatCloseProbeIT` `g9` and `g10` read the private Tomcat field `stateMachine`; `GatewayLab` binds the ports
  `FreePort` picked later, so on a busy host another socket can take one first (P3-14).
- P3-15, P3-17: process-group signalling falls back to `os.killpg` on kernels without pidfd group signals; a shell's
  137 stays a failed step.
- P3-19: a short window after commit before the device-sim container is healthy; the start period is sized for a cold
  JVM on 1 CPU; a failed marker write is logged at WARN.
- P3-21: the escapes are a sample; four of the ten URLs have their valid-escape control through a neighbouring URL;
  no Go run (the pin covers the Java side only).
- P3-20: only control-api turns the negative name cache off (the dispatcher, the stream-gateway and the device
  simulator keep the JDK's 10 s); the positive cache stays at 30 s; the creator wake depends on HikariCP 7.0.2
  internals (pinned by `PoolCreatorWakeIT`); a borrow already waiting does not wake the creator again, so in three
  listed cases a request can still wait one backoff step (at most 5 s) after PostgreSQL is back; Hikari serves waiting
  borrows one at a time.
- P3-6: one attempt per cell on one host, so a cell that passed once can still fail on a later run; the lab script
  is the unchanged Go one, adds no scenario and stops at its first failing scenario; recovery times are single
  observations.
- P3-7: the dispatcher overlap window recorded in P2-4 (D2) is not exercised (one dispatcher, no leadership change); a
  kill during a physical execution is not modelled (the simulator persists effect and result in one snapshot); the
  lab's payloads do not exercise the Struct rows P3-5 aligned (P3-5's golden comparison covers them); few commands
  cross the failover in each run, and kind 1 happens only by chance at the lab's pace; pending-entry retirement after
  a failover is not exercised (no runner starts the killed gateway again; on the Java side `ConsumerGroupReclaimIT`
  and `LargeStatusReplyRetireIT` cover it against a stub control-api, and no run compares it with the Go gateway);
  Redis presence keys and pending entries are not read directly.
- P3-8: no browser renders the console; each probe makes one pass on one device (reconnects, lease conflicts, failed
  commands and failover are left to P3-6 and P3-7); nginx sends `/ws` to gateway-a only; the checks use the e2e
  override's fixed host port.

## Follow-ups carried out of phase 3

- `verify-full-common-name` (P3-2). In `verify-full` the JDBC driver accepts a server certificate that carries the host
  name only in its subject common name, which Go refuses. It has no approval basis and is recorded in §16 as open. The
  fix P3-2 and P3-3 name: a `sslhostnameverifier` class that refuses a certificate without a matching subject
  alternative name, set by `PgUrl` for `verify-full`, pinned by an integration test on a TLS PostgreSQL whose
  certificate has only a common name (`TlsPostgres` can issue one).
- Negative name cache on the other Java services. P3-20 turned the JDK's negative name cache off in control-api only
  (`GoDns.noNegativeCache()`), because the lab's 3 s command read after a PostgreSQL restart failed there. The
  dispatcher, the stream-gateway and the device simulator keep the JDK's default of 10 s for a failed lookup, where Go
  caches no failed lookup: after a peer's name fails to resolve (for example while its container restarts), these
  services can keep failing to reach it for up to 10 s after the name resolves again. No phase-3 run failed on it
  (P3-6 and P3-7 passed with every Java service), so it is not a recorded deviation; a follow-up package that calls
  `GoDns.noNegativeCache()` at the start of each of the three services, with a test like `GoDnsTest` for each, closes
  it.
- D-30 (`STORE_BOUND`). Phase 3 keeps D-30 as §16 records it (the outer 35 s bound on control-api's store-backed
  routes, AM16). Phase 4 revisits the bound and its cost; the package that changes the bound updates its §16 row.
