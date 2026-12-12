# FleetRelay external contract inventory (Go reference, for the Java port)

Status: phase 0.4 inventory. Source of truth is the Go code on branch `java-track`; every row cites `file:line`.
Java deviations: §16 (phase 2, 2026-11-28; phase-3 changes merged from `docs/java-port/phase3/P3-*.md`).
The Java services must reproduce each item below unless a later decision record explicitly changes it.
"Byte-for-byte" notes mark places where Go library behaviour (not app code) defines the observable bytes.

Contents: 1 gRPC · 2 control-api REST · 3 stream-gateway HTTP/WebSocket · 4 dispatcher HTTP · 5 Redis · 6 PostgreSQL · 7 Timing constants · 8 State machine · 9 Environment variables · 10 Prometheus metrics, alerts, dashboards · 11 device-sim journal and wsprobe · 12 Logging and exit codes · 13 Containers · 14 Go test inventory · 15 Known non-obvious behaviour

---

## 1. gRPC: `fleetrelay.v1.DeviceRelayService`

Proto: `api/fleetrelay/v1/relay.proto` (package `fleetrelay.v1`, imports `google/protobuf/struct.proto`, `timestamp.proto`). Single RPC `Connect(stream ConnectRequest) returns (stream ConnectResponse)` (relay.proto:10-12). No TLS (device-sim uses `insecure` creds, `cmd/device-sim/main.go:38`; server is `grpc.NewServer()` with no options, `cmd/stream-gateway/main.go:477`). Default message limits, no keepalive config, no interceptors.

### 1.1 Messages and who sets/reads each field

| Message (oneof slot) | Field (#) | Device-sim sets | Gateway reads/uses |
|---|---|---|---|
| `ConnectRequest.hello` (1) `DeviceHello` | `device_id`(1) | `DEVICE_ID` (main.go:62) | required non-empty, else InvalidArgument (gateway main.go:101-104); becomes Device.ID and DisplayName |
| | `adapter`(2) | `"vacuum-sim"` | Device.AdapterType |
| | `capabilities`(3) | `START_TASK, PAUSE_TASK, RESUME_TASK, RETURN_HOME, CANCEL_TASK, QUERY_STATE` | Device.Capabilities (stored as jsonb, used by `capabilities ? command_type`) |
| | `client_version`(4) | `"1.0.0"` | ignored |
| `ConnectRequest.heartbeat` (2) `Heartbeat` | `session_generation`(1) | generation from ServerHello, every 5 s (main.go:82-93) | if equal to current session generation, refresh presence TTL 20 s (gateway main.go:134-137); else ignored silently |
| `ConnectRequest.telemetry` (3) `Telemetry` | `topic`(1), `fields`(2 Struct), `observed_at`(3) | topic `"state"`, fields `{battery_percent: 87 - 0.1*n, state:"IDLE"}`, observed_at = tick time, sent right after each heartbeat (main.go:94-99) | XADD to `relay:telemetry` with `payload = Fields.String()` (protobuf **text format**, not JSON); `observed_at` dropped (gateway main.go:156-157) |
| `ConnectRequest.alert` (4) `DeviceAlert` | `code`, `severity`, `detail` | never sent | XADD to `relay:fleet:events` (`kind=device.alert`, `device_id`, `code`, `detail`; **severity dropped**) (gateway main.go:158-159) |
| `ConnectRequest.command_ack` (5) `CommandAck` | `command_id`(1), `result`(2 AckResult), `detail`(3), `session_generation`(4), `lease_epoch`(5), `device_sequence`(6), `device_id`(7) | all set from the received Command plus own generation (journal.go:144) | `device_id` must equal hello device_id else stream ends; result `SUCCEEDED`→`"SUCCEEDED"`, **every other value (FAILED/REJECTED/UNSUPPORTED/UNSPECIFIED) → `"FAILED"`**; forwarded to control-api `POST /v1/commands/{command_id}/ack` (gateway main.go:138-155) |
| `ConnectResponse.hello` (1) `ServerHello` | `session_id`, `session_generation`, `heartbeat_interval_seconds`, `server_time` | sim reads only `session_generation` (main.go:70-74); missing hello → `missing server hello` error, reconnect | gateway sets session id/generation from control-api session, interval **5**, `timestamppb.Now()` (gateway main.go:122) |
| `ConnectResponse.command` (2) `Command` | `command_id, idempotency_key, command_type, payload(Struct), device_sequence, session_generation, lease_epoch, expires_at` | executes (journal.go:138-203) | built from Redis entry: JSON command + `generation` field (gateway main.go:262-276) |
| `ConnectResponse.lease_update` (3) | `lease_id, lease_epoch, expires_at` | – | **never sent** |
| `ConnectResponse.heartbeat` (4) `ServerHeartbeat` | `server_time` | ignored (sim skips non-command messages, main.go:108-111) | sent every 5 s (gateway main.go:163,187-190) |
| `ConnectResponse.disconnect` (5) `DisconnectNotice` | `reason, reconnect_after_seconds` | – | **never sent** |

`AckResult` enum: `UNSPECIFIED=0, SUCCEEDED=1, FAILED=2, REJECTED=3, UNSUPPORTED=4` (relay.proto:57-63).

Command payload conversion (gateway main.go:273-276): `json.Unmarshal(c.Payload, &map)` into `map[string]any`, error ignored: it keeps every key that decoded; a number that does not fit `float64` is stored as nil and the other keys remain, at any depth; a repeated key keeps the last value; an escaped surrogate that is not half of an escaped pair becomes U+FFFD. Invalid JSON, trailing data and nesting deeper than 10 000 fail `checkValid`, so the map stays empty; a non-object, including JSON `null`, also leaves it empty. `structpb.NewStruct` turns nil into `NullValue`; its error is ignored and cannot occur on `encoding/json` output. Numbers become doubles. `expires_at = timestamppb.New(command.expires_at)`.

### 1.2 Connect handshake and stream semantics (gateway `Connect`, cmd/stream-gateway/main.go:95-193)

| Step | Behaviour | Line |
|---|---|---|
| 1 | `Recv()` first message; transport error is returned as-is | 97-100 |
| 2 | Not `hello` or empty `device_id` → `codes.InvalidArgument`, msg `first message must be DeviceHello` | 101-104 |
| 3 | `POST {CONTROL_API_URL}/v1/sessions` body `{"device":{Device JSON},"gateway_id":GATEWAY_ID}`; any failure → `codes.Unavailable`, msg = error text | 105-109 |
| 4 | `SET relay:presence:{device_id} <presence JSON> EX 20s` (unconditional overwrite); failure → `codes.Unavailable`, `redis presence unavailable` | 110-115 |
| 5 | Register local connection (generation, command buffer 16); registering closes the previous connection's `Replaced` channel for the same device | 116-117, registry.go:29-41 |
| 6 | Send `ServerHello{session_id, session_generation, heartbeat_interval_seconds=5, server_time=now}` | 122 |
| 7 | Receive loop (goroutine): heartbeat/ack/telemetry/alert as in table 1.1; ACK POST timeout 3 s; ACK POST failure ends stream | 125-162 |
| 8 | Main loop selects: ctx done → `ctx.Err()`; replaced → `codes.Aborted` `superseded by newer session generation`; recv error → returned; routed command → `Send`, and **on Send error return immediately** (no `/dispatched` POST, no XACK/XDEL, entry stays in the PEL). On Send success: `POST /v1/commands/{id}/dispatched` (3 s timeout) `{"device_id","gateway_id","session_generation"}`, then XACK+XDEL. `Send` returning nil means grpc-go accepted the message; the device may still never see it, and the command can still be marked DISPATCHED. Recovery of a command the peer did not receive is the ACK deadline plus the dispatcher retry scan, not `XAUTOCLAIM` (`XAUTOCLAIM` only redelivers entries that were not XACK'd). 5 s ticker → ServerHeartbeat | 163-192 |
| 9 | On exit: remove from registry only if same generation; delete presence key only if its value is still byte-equal to what this stream wrote (Lua) | 117-121, 44 |

Errors returned without a gRPC status (ACK device mismatch, `persist ACK: ...`, `persist DISPATCHED: ...`, `ack Redis delivery: ...`) surface to the client as `codes.Unknown` with that message (grpc-go default).

Status codes used explicitly: `InvalidArgument`, `Unavailable`, `Aborted`. Nothing else.

Java deviations (§16): FU-3, proto-recursion-limit, command-buffer-below-1-rejected, dial-error-text, heartbeat-timer, registry-lookup, remove-returns-boolean, replaced-created-in-constructor, second-signal-replaced-counter, send-loop-choice, send-loop-polling, payload-struct-conversion.

---

## 2. control-api REST (`internal/controlhttp/server.go`, `cmd/control-api/main.go`)

Router: Go 1.22 `http.ServeMux` method patterns (server.go:24-37). Listen `HTTP_ADDR` default `:8080` (control-api main.go:80).

### 2.1 Common rules

| Item | Value | Source |
|---|---|---|
| JSON success/error body | `json.NewEncoder(w).Encode(v)` → compact JSON **followed by `\n`**; header `Content-Type: application/json`; status written before body | server.go:133-137 |
| Error body | `{"error":"<message>"}\n` | server.go:154 |
| Request decoding | body limited to 1 MiB (`MaxBytesReader`, 1<<20). `encoding/json` matches field names case-insensitively. `DisallowUnknownFields` (also nested). The decoder reads the first JSON value only (trailing bytes ignored). This REST reader is not the journal reader: the journal rejects trailing data and caps the file at 16 MiB (journal.go:77-85; §11.1). Empty body, bad JSON, wrong type (including a JSON number where a string or int is required, so `ttl_seconds` `30.0` fails), unknown field, bad RFC 3339 time → 400 `invalid request`. Java: `GoJson.restReader()` for this row, `GoJson.strictReader()` for the journal | server.go:123-132 |
| Token comparison | length-equal then `subtle.ConstantTimeCompare` | server.go:45-47, 116 |
| Bearer parsing | header `Authorization` must start with exact `Bearer ` (case-sensitive, one space); rest is the token | server.go:48-54 |
| Unknown path / wrong method | Go mux defaults: `404 page not found\n` (text/plain); method mismatch `405 Method Not Allowed\n` with `Allow` header. `GET` patterns also answer `HEAD`. Paths with `//` (also `/./`, `/../`) get a 307 to the cleaned path, query kept (go1.26.8; `java/fleetrelay-runtime/src/test/resources/go-fixtures/*.tsv`) | Go stdlib |

### 2.2 Error mapping (`writeErr`, server.go:138-155)

| Error (model.go:10-22) | Status | Body `error` text |
|---|---|---|
| `ErrInvalid`, `ErrExpired` (incl. wrapped) | 400 | `err.Error()`: e.g. `invalid request`, `invalid request: payload must be JSON`, `invalid request: device_id and gateway_id are required`, `command has expired` |
| `ErrForbidden` | 403 | `forbidden` |
| `ErrNotFound` | 404 | `not found` |
| `ErrConflict`, `ErrStaleLease`, `ErrStaleSession`, `ErrAckConflict`, `ErrInvalidState` | 409 | `err.Error()`: `control lease is held by another operator`, `stale control lease`, `stale device session`, `ack conflicts with terminal result`, `invalid command state transition` or `invalid command state transition: <FROM> -> <TO>` |
| `ErrOffline` | 422 | `device is offline` |
| `ErrUnavailable` (incl. wrapped `dependency unavailable: presence: ...`) | 503 | `dependency unavailable` |
| anything else (DB errors, pgx encode errors, `postgres: ...`) | 500 | `internal error` |

### 2.3 Auth wrappers

| Wrapper | Accepts | Actor | Source |
|---|---|---|---|
| `query` | Bearer == `DEV_OPERATOR_TOKEN` (checked first) or == `DEV_VIEWER_TOKEN`; empty configured token never matches. Internal token is **not** accepted | `dev-operator`/`operator` or `dev-viewer`/`viewer` | server.go:55-74 |
| `mutation` | (a) valid Bearer: operator passes, viewer → 403; (b) no/unknown Bearer: `X-FleetRelay-Internal-Token` == `INTERNAL_SHARED_TOKEN` (empty config → 403) AND `X-FleetRelay-Actor-ID` non-empty AND `X-FleetRelay-Actor-Role` ∈ {`operator`,`admin`} | from bearer, or (Actor-ID, Actor-Role) headers | server.go:75-97 |
| `internal` | `X-FleetRelay-Internal-Token` == `INTERNAL_SHARED_TOKEN`; empty config → always 403. Auth runs before body decode | none | server.go:113-122 |

Defaults (control-api main.go:82): `INTERNAL_SHARED_TOKEN=dev-internal-only`, `DEV_OPERATOR_TOKEN=dev-operator-token`, `DEV_VIEWER_TOKEN=dev-viewer-token`.

### 2.4 Routes

| Method path | Auth | Request JSON | Success | Errors (in check order) | Source |
|---|---|---|---|---|---|
| `GET /healthz` | none | – | 200 `{"status":"ok"}\n` | – | server.go:26,99 |
| `GET /readyz` | none | – | 200 `{"status":"ok"}\n` | 503 `{"status":"unavailable"}\n` if `store.Ping` fails or (Redis configured) `PING` fails | server.go:27,104-112; main.go:71-79 |
| `GET /metrics` | none | – | 200, `Content-Type: text/plain; version=0.0.4`, body exactly `# HELP fleetrelay_up Process readiness.\n# TYPE fleetrelay_up gauge\nfleetrelay_up 1\n` (static) | – | server.go:28,100-103 |
| `GET /v1/devices` | query | – | 200 `{"devices":[Device...]}`; ordered by `device_id`; `state` = `ONLINE`/`OFFLINE` from presence; **empty table → `{"devices":null}`** (PG store) | 403; 503 presence error (Redis error or unparsable presence JSON); 500 DB | server.go:29,160-167; service.go:31-47; store.go:73-93 |
| `POST /v1/sessions` | internal | `{"device":{Device},"gateway_id":string}` (Device fields below; all optional for decode) | 201 DeviceSession | 403; 400 decode; 400 `invalid request: device_id and gateway_id are required`; 500 DB | server.go:30,168-182; service.go:49-54 |
| `POST /v1/leases/acquire` | mutation | `{"device_id":string,"ttl_seconds":int?}`; ttl_seconds if present must be 1..300 else 400 `invalid request`; **value otherwise ignored** (lease TTL fixed 30 s) | 201 Lease (also 201 when an existing ACTIVE lease of the same operator is returned unchanged) | 403; 400 decode/ttl; 403 role not operator/admin; 400 `invalid request` empty device_id/operator; 404 device missing; 409 `control lease is held by another operator`; 500 | server.go:31,183-202; service.go:56-64; main.go:70; store.go:128-174 |
| `POST /v1/commands` | mutation | `{"device_id","lease_id","idempotency_key","command_type","payload"(any JSON, default `{}`),"delivery_policy"(`REQUIRE_ONLINE` default \| `QUEUE_UNTIL`),"expires_at"(RFC 3339)}` | 201 Command (new); **200 Command (idempotent replay by (operator_id, device_id, idempotency_key); body not compared)** | 403; 400 decode; 403 role; 400 `invalid request` any of device_id/lease_id/idempotency_key/command_type empty; 400 `command has expired` if expires_at zero/≤now; 400 `invalid request: payload must be JSON`; 400 bad policy; REQUIRE_ONLINE only: 503 presence error, 422 offline (checked **before** idempotency replay); 409 `stale control lease` (lease row missing for (lease, device, operator), not ACTIVE, expired, **or any DB error on that query**); 404 device row missing; 400 `invalid request` capability not in device capabilities; 500 (incl. concurrent unique violation) | server.go:32,203-227; service.go:80-113; store.go:193-237 |
| `GET /v1/commands/{id}` | query | – | 200 Command | 403; 404 `not found`; **500 if id is not a valid UUID**. pgx sends the Go string as text and PostgreSQL raises `22P02` (`invalid_text_representation`). That is a server error, not a client-side encode error. Java must not parse the UUID before the query: a client-side reject would answer 400 instead of 500 | server.go:33,228-235; store.go:253-259 |
| `POST /v1/commands/{id}/dispatched` | internal | `{"device_id","gateway_id","session_generation":uint64}` | 200 `{"command":Command,"duplicate":bool}` (`duplicate:true` when status already DISPATCHED/SUCCEEDED/FAILED) | 403; 400 decode; 400 `invalid request` if any field empty/0; 404; 409 `stale device session` (device mismatch, or attempt/session fence fails); 409 `invalid command state transition` (status not PENDING_TRANSPORT and not in duplicate set); 400 `command has expired`; 500 | server.go:34,236-251; service.go:115-120; store.go:292-346 |
| `POST /v1/commands/{id}/ack` | internal | `{"device_id","gateway_id","session_generation","lease_epoch","device_sequence","result"("SUCCEEDED"\|"FAILED"),"detail"}` | 200 `{"command":Command,"duplicate":bool}` (`true` when status already == result) | 403; 400 decode; 400 `invalid request` if any id empty or any number 0, or result not SUCCEEDED/FAILED; 404; 400 `invalid request` device_id/lease_epoch/device_sequence mismatch with command; 409 `stale device session`; 409 `ack conflicts with terminal result`; 400 `command has expired` (PENDING_TRANSPORT and expired); 409 `invalid command state transition: X -> Y`; 500 | server.go:35,252-271; service.go:122-130; store.go:348-404 |

### 2.5 JSON shapes (model.go:73-135; Go field order = output order)

| Type | Fields (JSON name: type) |
|---|---|
| Device | `device_id`, `display_name`, `adapter_type`, `capabilities` ([]string, `null` if stored null), `last_seen_at` (RFC 3339; NULL → `1970-01-01T00:00:00Z` via COALESCE), `state` |
| DeviceSession | `session_id`, `device_id`, `gateway_id`, `session_generation` (number), `started_at` |
| Lease | `lease_id`, `device_id`, `operator_id`, `lease_epoch`, `expires_at`, `status` (`ACTIVE`/`RELEASED`/`EXPIRED`/`REVOKED`) |
| Command | `command_id`, `idempotency_key`, `operator_id`, `device_id`, `device_sequence`, `lease_id`, `lease_epoch`, `command_type`, `payload` (raw JSON, compacted), `delivery_policy`, `expires_at`, `status`, `result_detail` (**omitted when empty**), `created_at`, `updated_at` |
| CommandAttempt (only in outbox payload) | `command_id`, `attempt`, `target_gateway_id`, `target_session_generation`, `routed_at`, `attempt_deadline` |
| Delivery (outbox payload) | `{"command":Command,"attempt":CommandAttempt}` |

Timestamps: Go `time.Time` → RFC 3339 with up to 9 fractional digits, trailing zeros trimmed, `Z` in UTC containers. Values freshly created in-process (e.g. `created_at` in a 201 response) carry nanoseconds; values read back from PostgreSQL carry microseconds. `expires_at` in the create response echoes the parsed request value (original offset preserved). uint64 fields are JSON numbers.

Java deviations (§16): D-5, D-8, D-8-widened, D-10, D-11, D-12, D-13, D-16, D-17, D-18, D-19, D-19-additions, D-24, D-25, D-27, D-28, D-HTTP-1, D-HTTP-2, expect-withheld-body-close, header-buffer-per-connection, content-type-restore-tomcat-only, D-9, D-14, D-15, D-26, jackson-limits, tomcat-dotdot-invalid-uri, tomcat-encoded-slash-invalid-uri, type-binding-coercion, D-7, D-20, D-21, D-21-names, D-23, D-4, tomcat-encoded-backslash-invalid-uri, core-records-negative-uint64, core-records-null-elements, core-records-u017f-key-fold, core-records-unknown-enum, model-types-uint64-range, R0-1, rest-raw-invalid-utf8, rest-number-beyond-body-cap.

---

## 3. stream-gateway HTTP + WebSocket (`cmd/stream-gateway/main.go`)

### 3.1 HTTP endpoints (main.go:480-497, listen `HTTP_ADDR` default `:8081`)

| Path | Response | Notes |
|---|---|---|
| `GET /healthz` | 200 body `{"status":"ok"}` (no newline), Content-Type sniffed `text/plain; charset=utf-8` | 481 |
| `GET /readyz` | 200 `{"status":"ok"}`; 503 `unavailable\n` (`http.Error`, text/plain, `X-Content-Type-Options: nosniff`) when Redis PING fails, or `GET {CONTROL_API_URL}/readyz` is not 2xx, the transport fails, or `json.Decoder.Decode` into `map[string]any` fails. Decode accepts a JSON `null` (the map stays nil) and ignores trailing bytes. An empty body, array, string or number fails and yields 503 | 482-493; the control-api call has no timeout beyond the request context |
| `GET /metrics` | 200 body exactly `fleetrelay_up 1\n` (no HELP/TYPE), Content-Type sniffed `text/plain; charset=utf-8` | 494 |
| `GET /ws` | WebSocket (coder/websocket v1.8.15) | 495 |

HTTP server errors are ignored (`go srv.ListenAndServe()`, 497). gRPC listen failure panics (474-476).

Java (§16 D-24, AM14 d): like control-api, this Tomcat-based Java service rejects a `Host` header with a `_` (for example a compose service name such as `control_api`) with Tomcat's 400 page and a close, before any route runs; Java services are addressed by RFC 1123 host names. The other request heads D-24 lists were measured on control-api only; this service shares the Tomcat request parser, so they are expected to behave the same here (inferred, not measured).

### 3.2 WebSocket accept and transport

| Item | Value | Source |
|---|---|---|
| Origin check | `OriginPatterns = strings.Fields(WS_ORIGINS)`, default `localhost:* 127.0.0.1:*`. coder/websocket rules: no `Origin` header → allowed; Origin host equal (case-insensitive) to request `Host` → allowed; else each pattern is `path.Match`ed against the Origin's `host[:port]` (or full origin if the pattern contains `://`); failure → HTTP 403 and handler returns | 352 |
| Non-upgrade request | coder/websocket writes an HTTP error (426/400) | 352-355 |
| Read limit | 1 MiB (`SetReadLimit(1<<20)`); exceeding → library closes with 1009 | 357 |
| Outbound reliable queue | capacity **64** (`relay.NewOutbound(64)`); non-blocking push; full → `ErrSlowConsumer` | 358; outbound.go:18-32 |
| Writer | one goroutine writes text frames from the queue; write error cancels the connection context | 361-368 |
| Read error / EOF | handler returns; `CloseNow()` (TCP close, no close frame) | 372-375, 356 |
| Frame type | `Read` returns text and binary; the type is discarded, so a binary frame whose payload is the same JSON is handled as a text frame | 372 |
| Slow consumer close | close code **1013** (`StatusTryAgainLater`), reason `resume required`; only evaluated after `lease.acquire`/`command.request` handling (`e` is the push/post error of that branch); a full queue during other frame types just drops the frame | 454-457 |
| Telemetry coalescing | `Outbound.PutTelemetry/DrainTelemetry` keyed `device + "\x00" + topic`, latest value wins. **Implemented and unit-tested but never wired**: the gateway never emits `telemetry.update` or `device.event` frames | outbound.go:34-46 |

### 3.3 Envelope

Inbound (`json.Unmarshal` into the envelope struct, main.go:295-301, 377-380). Unknown fields (`sent_at`, and any other unmatched name) are ignored. Object keys match case-insensitively (`Schema_Version` selects `schema_version`; a key the Go struct does not have is ignored, not an error). Types are strict, with no scalar coercion:

| JSON | Result |
|---|---|
| `schema_version` number `1` | accepted |
| `schema_version` `"1"`, `1.0`, `1e0`, `1.5`, `true` | unmarshal error → `invalid envelope` |
| `schema_version` `null` | int becomes 0, then `schema_version != 1` → `invalid envelope` |
| `type` or `device_id` as a number or bool (`5`, `true`, `7`) | unmarshal error → `invalid envelope` |

Any unmarshal error, or `schema_version != 1`, sends `invalid envelope` and the connection stays open. Shape: `{"schema_version":1,"message_id":string,"type":string,"device_id":string,"payload":<raw JSON>}`.

Outbound (`push`, main.go:303-306): Go map marshal → keys sorted: `{"device_id":"<id or empty string>","payload":<value>,"schema_version":1,"type":"<type>"}`. No `message_id`, `sent_at`, `event_id`, `event_cursor`. `device_id` is always present (empty string when not device-scoped).

### 3.4 Inbound frame handling (main.go:381-453)

| Inbound `type` | Precondition | Action | Outbound frame(s) |
|---|---|---|---|
| `authenticate` payload `{"token":string}` | – | plain equality (not constant-time) vs `DEV_OPERATOR_TOKEN` then `DEV_VIEWER_TOKEN`; re-authentication allowed. A **failed** re-auth does not clear `operator`, token or role: the previous identity stays, and the error frame is sent. `watchCommand` copies the Bearer token when it starts and keeps that copy if the socket later re-authenticates | `authenticated` payload `{"operator_id":"dev-operator"\|"dev-viewer","role":"operator"\|"viewer"}`; else `error` `{"message":"invalid development token"}` |
| `subscribe` (payload ignored, console sends `{"topics":[...]}`) | authenticated, else `error` `authenticate first` | sets subscribed; `GET /v1/devices` with `Authorization: Bearer <auth token>` | `snapshot` payload `{"devices":[...]}` (or `null`); failure → `error` `{"message":"<client error text>"}` |
| `resume` (payload ignored, console sends `{"last_event_cursor":...}`) | subscribed, else `error` `subscribe first` | none | `resume.complete` payload `{"durable_replay":false,"replayed":0}` |
| `lease.acquire` | authenticated, else `error` (device_id echoed) `authenticate first` | payload object merged with `device_id` from envelope (payload must be a JSON object or empty; envelope device_id must be non-empty, else `error` `device_id is required`). **`payload`: JSON `null` panics**: `json.Unmarshal` of `null` into `map[string]any` yields a nil map, and `withDevice` then assigns `device_id` (main.go:307-316). The HTTP stack logs `http: panic serving` on stderr and the socket drops with close **1006**. Missing or empty payload does not panic. A non-object payload returns the `device_id is required` error frame instead. Phase 2 Java: return that error frame for `null` too, and do not panic. `POST /v1/leases/acquire` with `X-FleetRelay-Internal-Token`, `X-FleetRelay-Actor-ID: <operator>`, `X-FleetRelay-Actor-Role: <role>` | `lease.changed` device_id=envelope device, payload `{"lease":Lease}`; failure → `error` |
| `command.request` | same | same merge; `POST /v1/commands` with same headers | `command.status` payload = Command JSON from control-api; if status not UI-terminal start `watchCommand`; failure → `error` |
| anything else | – | – | `error` (device_id echoed) `{"message":"unsupported message type"}` |

`withDevice` (main.go:307-316) re-encodes the merged object with `json.Marshal` of `map[string]any`. Keys come out sorted. Numbers are `float64` and use Go's default formatting, so `30.0` is written as `30`. `<`, `>` and `&` are escaped as `\u003c`, `\u003e` and `\u0026`. control-api decodes `ttl_seconds` into `*int`, so a Java gateway that forwarded `30.0` unchanged would get 400 `invalid request`. Phase 2 forwards through the same round-trip (`GoJson` map round-trip) before the POST. `command.request` uses the same `withDevice` path, including the `null` panic.

Viewer sessions can send `lease.acquire`/`command.request`; control-api rejects (`Actor-Role: viewer` → 403) and the frame is `error` `control-api 403 Forbidden: {"error":"forbidden"}`.

Control-api client error text (main.go:221-235): non-2xx → `control-api <resp.Status>: <trimmed body, max 4096 bytes>`, e.g. `control-api 409 Conflict: {"error":"stale control lease"}`; transport errors → Go `*url.Error` text. Uses `http.DefaultClient` (no client timeout).

`watchCommand` (main.go:320-350): ticker **200 ms**; stops at `expires_at + 10 s`, on ctx done, on push error, or when status is UI-terminal. Each tick `GET /v1/commands/{id}` with the session's Bearer token; errors skipped; pushes `command.status` (device_id = command's device_id, payload = Command) only when status differs from the last pushed one.

UI-terminal set (`terminalForUI`, main.go:317-319): `SUCCEEDED, FAILED, EXPIRED, CANCELLED, ACK_TIMEOUT, REJECTED`.

Console side (web/src): sends envelopes with `schema_version, message_id (UUID), type, device_id (omitted if undefined), sent_at, payload` (api.ts:15-24); on open sends `authenticate`, `subscribe {"topics":["fleet","alerts","commands","leases"]}`, and `resume {"last_event_cursor"}` only if a cursor is stored (useFleetRelay.ts:42-50); consumes `snapshot` (`payload.devices`), merges `device.event`/`telemetry.update`/`lease.changed` payload into device by `device_id`, `command.status` (keeps 20), `error` (`payload.message`); close 1013 shows a fell-behind banner; reconnect delay `min(10000, 500*2^n) + rand*250` ms (useFleetRelay.ts:51-77). Lease request payload `{"ttl_seconds":30}`; command payload `{command_type, idempotency_key: UUID, lease_id, delivery_policy:"REQUIRE_ONLINE", expires_at: now+30 s ISO, payload:{}}` (App.tsx:48-63). HTTP reads go to `/api/v1/devices` with Bearer (api.ts:3-13); nginx maps `/api/` → control-api `/` and `/ws` → `gateway-a:8081/ws` with `Host $host` (port stripped), read timeout 75 s (web/nginx.conf:8-30).

Java deviations (§16): dial-error-text, content-type-restore-tomcat-only, tomcat-dotdot-invalid-uri, tomcat-encoded-slash-invalid-uri, core-records-null-elements, R0-1, no-ws-route-in-p2-6, readyz-503-until-grpc-serving, readyz-background-ctx, readyz-trailing-data, sniff-first-write-vs-first-flush, 1007-invalid-utf8-text, absolute-form-case-only-mismatch, absolute-form-host-mismatch, client-violation-1byte-close-reserved-opcode, client-violation-close-1005, client-violation-empty-close, client-violation-invalid-utf8-close-reason, client-violation-unmasked-frame, close-ordering, fragmentation, guarded-callbacks, host-header-validation, lifecycle, no-interrupts, reliable-high-water, RSV1-reason, session-close-timeout-tick, W5-a, W5-b, W5-c, W5-header-name-case, writer-and-close-budget, ws-origins-invalid-utf8, gojson-lone-surrogate, controlclient-4096-cut, controlclient-connection-close, controlclient-error-text, controlclient-get-resend, controlclient-invalid-utf8-body, controlclient-no-redirects, controlclient-syntax-error-timing, controlclient-trimspace, gojson-mapper-limits, undecoded-device-ids, W1-watch-narrowing, occupied-http-addr-exits-1, F28, tomcat-defaults-gateway, D-10, D-11, D-24, D-27, D-HTTP-1, http-503-closes-keepalive-dispatcher-gateway, http-head-above-64kib-gateway.

---

## 4. dispatcher HTTP (`cmd/dispatcher/main.go:107-119`, `outbox.go:90-107`; listen `METRICS_ADDR` default `:8082`)

| Path | Response |
|---|---|
| `GET /healthz` | 200 `{"status":"ok"}` (no newline, sniffed `text/plain; charset=utf-8`) |
| `GET /readyz` | 200 `{"status":"ok"}` if PG ping and Redis PING succeed; else 503 `unavailable\n` (`http.Error`) |
| `GET /metrics` | 1 s timeout on `OutboxStats`. Success: 200, `Content-Type: text/plain; version=0.0.4; charset=utf-8`, exact body in §10. Failure: 503 `outbox metrics unavailable\n` and **no samples** (fail closed) |

HTTP server failure cancels the dispatcher (main.go:74-79). Shutdown timeout 3 s (81).

Java (§16 D-24, AM14 d): like control-api, this Tomcat-based Java service rejects a `Host` header with a `_` (for example a compose service name such as `control_api`) with Tomcat's 400 page and a close, before any route runs; Java services are addressed by RFC 1123 host names. The other request heads D-24 lists were measured on control-api only; this service shares the Tomcat request parser, so they are expected to behave the same here (inferred, not measured).

Java deviations (§16): content-type-restore-tomcat-only, tomcat-dotdot-invalid-uri, tomcat-encoded-slash-invalid-uri, sniff-first-write-vs-first-flush, tomcat-defaults-dispatcher, D-10, D-11, D-24, D-27, D-HTTP-1, http-503-closes-keepalive-dispatcher-gateway, http-head-above-64kib-dispatcher, dispatcher-store-bounds.

---

## 5. Redis

### 5.1 Keys and streams

| Key / stream | Type | Writer | Reader | Value / fields | TTL / trimming | Source |
|---|---|---|---|---|---|---|
| `relay:gateway:{GATEWAY_ID}:alive` | string | gateway | dispatcher, control-api presence | instance value `"{GATEWAY_ID}:{pid}:{UnixNano}"` | go-redis v9 `SetNX` of `3*time.Second` encodes as `SET <key> <instance> EX 3 NX` (`usePrecise` is false for an exact number of seconds), not `PX 3000`. Failure → exit 1 `gateway id "<id>" is already active`. Refreshed every 1 s by Lua `refreshPresence` (`PEXPIRE` 3000, or `SET … PX 3000 NX` when the key is missing). A refresh **error** is logged (`refresh gateway liveness`) and the loop continues. Lua result `< 0` (another value owns the key) cancels the gateway. On stop, Lua delete-if-equal | gateway main.go:63-93, 467 |
| `relay:presence:{device_id}` | string | gateway | control-api, dispatcher | JSON `{"gateway_id":...,"gateway_instance":...,"session_id":...,"generation":N}` (this key order) | `SET ... EX 20` on Connect (overwrite). A heartbeat whose generation matches runs `refreshPresence` with `20000` ms and **discards the error and the -1 result**: a lost or stolen presence key does not end the stream. Deleted on stream end only if the value is still byte-equal (Lua) | gateway main.go:110-121, 134-137 |
| `relay:gateway:{GATEWAY_ID}:commands` | stream | dispatcher | gateway (group) | XADD `*` fields: `delivery_id`=outbox_id, `attempt`=N (decimal), `command_id`, `command`=Command JSON, `generation`=target session generation (decimal) | **no MAXLEN**; entries XDEL'd after XACK | dispatcher main.go:134-137 |
| `relay:fleet:events` | stream | dispatcher; gateway (alerts) | nobody in repo | dispatcher: `event_id`=outbox_id, `kind`, `payload`=outbox payload JSON; gateway: `kind=device.alert`, `device_id`, `code`, `detail` | `MAXLEN ~ 10000` | dispatcher main.go:140; gateway main.go:159 |
| `relay:telemetry` | stream | gateway | nobody in repo | `device_id`, `topic`, `payload`=Struct text format | `MAXLEN ~ 10000`; XADD errors ignored | gateway main.go:157 |

Lua scripts (gateway main.go:33-44), executed via EVALSHA/EVAL (`redis.NewScript`):
```
refreshPresence: local current = redis.call('GET', KEYS[1])
  if current == ARGV[1] then redis.call('PEXPIRE', KEYS[1], ARGV[2]) return 1 end
  if not current then redis.call('SET', KEYS[1], ARGV[1], 'PX', ARGV[2], 'NX') return 1 end
  return -1
deletePresence: if redis.call('GET',KEYS[1])==ARGV[1] then return redis.call('DEL',KEYS[1]) else return 0 end
```

Presence check (control-api main.go:41-64; dispatcher `requireGatewayAlive` main.go:203-218): GET presence; missing → offline (control-api) / error → outbox retry (dispatcher: `redis.Nil` is an error, deferred with backoff); JSON parse error → error; empty `gateway_id` or `gateway_instance` → offline/`ErrUnavailable`; GET alive key; missing → offline; equal to `gateway_instance` → online.

### 5.2 Consumer group (gateway `consume`, main.go:237-260)

| Item | Value |
|---|---|
| Group | `fleetrelay-delivery` (main.go:31) |
| Create | `XGROUP CREATE relay:gateway:{id}:commands fleetrelay-delivery 0 MKSTREAM`; error containing `BUSYGROUP` ignored; other error → log and consumer goroutine exits (gateway keeps running) |
| Consumer name | `GATEWAY_ID` |
| Read | `XREADGROUP GROUP fleetrelay-delivery {GATEWAY_ID} COUNT 32 BLOCK 2000 STREAMS <stream> >`; errors other than nil-reply logged, loop continues (no sleep) |
| Reclaim | after every read: `XAUTOCLAIM <stream> fleetrelay-delivery {GATEWAY_ID} 3000 0-0 COUNT 32`; always restarts at `0-0` (returned cursor ignored); errors ignored |
| Route | parse `command` JSON (failure → XACK+XDEL, log `discard malformed delivery`); `generation` parsed with `fmt.Sscan`; route to local connection if registry has device with same generation and buffer (16) has space |
| Route failure | entry stays in PEL (redelivered by XAUTOCLAIM after 3 s idle). Then `GET /v1/commands/{id}` with `Authorization: Bearer {DEV_OPERATOR_TOKEN}`; if status UI-terminal → XACK+XDEL (main.go:277-292) |
| XACK timing | only after successful gRPC `Send` **and** successful `POST .../dispatched`: `MULTI; XACK <stream> fleetrelay-delivery <id>; XDEL <stream> <id>; EXEC` (main.go:173-186, 195-202) |

Redis client options: gateway and control-api use go-redis defaults (`Addr` only; retries 3, read/write timeout 3 s). Dispatcher: `MaxRetries:-1` (no retries), `ContextTimeoutEnabled:true`, Dial/Read/Write timeout **2 s** (dispatcher outbox.go:19-24). No pub/sub anywhere.

Java Lettuce topology (ADR-020 decision 3; not how the Go process is written). One shared connection is wrong: `XREADGROUP … BLOCK 2000` held other commands for up to 2028 ms against 0.8 ms when the connection was free, the alive key's remaining TTL can fall to about 990 ms while its refresh waits, and a nested `MULTI` errors. An alive-key expiry does not by itself stop the gateway, because the refresh script `SET`s the key again when it is missing. Phase 2: a dedicated consumer connection whose timeout is longer than the block (`XREADGROUP`, `XAUTOCLAIM`); one shared connection for Lua, `SET`, `XADD` and `PING`; `MULTI`/`EXEC` on a dedicated locked connection or a pool, not on the Lua connection. The bytes on the wire stay the Go commands in the tables above.

Java deviations (§16): FU-3, command-buffer-below-1-rejected, liveness-delete, redis-keys-gatewayalive-javadoc, consumer-read-backoff, no-lettuce-command-retry, null-command-delivery-entry, redis-retry-backoff-midpoint, shared-redis-connection, xgroup-case-in-diff, xreadgroup-xautoclaim-activate-ping, case-insensitive-name-fold, type-binding-coercion, payload-struct-conversion, getcommand-body-limit, mapper-repeated-object-keys.

---

## 6. PostgreSQL

### 6.1 Schema (migrations untouched; applied by `migrate` service: `psql -X --set ON_ERROR_STOP=1 --single-transaction --file /migrations/apply.sql`)

`apply.sql`: `SET LOCAL lock_timeout='5s'`; `pg_advisory_xact_lock(hashtext('fleetrelay-schema-migration'))`; runs 000001 if `to_regclass('devices') IS NULL`; runs 000002 if `outbox.next_publish_at` missing (apply.sql:3-16).

| Table | Columns (type, constraints) | Source |
|---|---|---|
| devices | device_id text PK; display_name text NN default ''; adapter_type text NN; capabilities jsonb NN default '[]'; desired_status text NN default 'ACTIVE'; last_seen_at timestamptz; version bigint NN default 1 | 000001:3-11 |
| device_sessions | session_id uuid PK default gen_random_uuid(); device_id text NN FK devices; gateway_id text NN; session_generation bigint NN CHECK >0; started_at timestamptz NN; ended_at timestamptz; UNIQUE(device_id, session_generation) | 000001:12-20 |
| control_leases | lease_id uuid PK; device_id FK; operator_id text NN; lease_epoch bigint NN CHECK >0; expires_at timestamptz NN; status CHECK IN ('ACTIVE','RELEASED','EXPIRED','REVOKED'); created_at default now(); UNIQUE(device_id, lease_epoch); partial unique index `one_active_lease_per_device ON (device_id) WHERE status='ACTIVE'` | 000001:21-31 |
| device_counters | device_id text PK FK; next_sequence bigint NN default 1; next_lease_epoch bigint NN default 1 | 000001:32-36 |
| commands | command_id uuid PK; operator_id; device_id FK; idempotency_key; device_sequence bigint CHECK >0; lease_id uuid FK control_leases; lease_epoch bigint; command_type; payload jsonb default '{}'; delivery_policy CHECK IN ('REQUIRE_ONLINE','QUEUE_UNTIL'); expires_at; status text (no CHECK); result_detail text NN default ''; created_at, updated_at default now(); UNIQUE(operator_id, device_id, idempotency_key); UNIQUE(device_id, device_sequence) | 000001:37-55 |
| command_attempts | command_id uuid FK; attempt integer CHECK >0; target_gateway_id text; target_session_generation bigint; routed_at; attempt_deadline; PK(command_id, attempt) | 000001:56-64 |
| event_cursor, domain_events | created, seeded (`event_cursor` row offset 1), **unused by code** | 000001:65-74 |
| audit_records | audit_id uuid PK; actor_id; action; target_id; request_id default ''; result; context jsonb default '{}'; occurred_at default now() | 000001:75-84 |
| outbox | outbox_id uuid PK; aggregate_id text; kind text; payload jsonb; business_key text UNIQUE; created_at default now(); published_at; projected_at (unused); + publication_failures integer NN default 0 CHECK >=0; next_publish_at timestamptz NN default now(); indexes `outbox_pending(created_at) WHERE published_at IS NULL`, `outbox_ready(next_publish_at, created_at, outbox_id) WHERE published_at IS NULL` | 000001:85-95; 000002:1-8 |

### 6.2 SQL issued by the Go store (`internal/control/postgres/store.go`, `outbox.go`), grouped by operation

Driver: pgx v5 pool, default settings, DSN from `DATABASE_URL`. String parameters bound to uuid columns are sent as text. Invalid UUID text is rejected by the server with SQLSTATE `22P02`, which becomes HTTP 500. That is not a pgx client-side encode error. Java must not parse the UUID before the query. `$1::text` / `$1::uuid` casts appear where one parameter is used against both types. All transactions READ COMMITTED except **CreateAttempt = SERIALIZABLE** (store.go:410). Per-device serialization: `SELECT pg_advisory_xact_lock(hashtext($1))` with `device_id`. Lock order everywhere: command row `FOR UPDATE` first, then device advisory lock (comment store.go:308-309). No `SKIP LOCKED` anywhere; no SQLSTATE inspection anywhere.

**Leadership** (dispatcher; dedicated pooled connection held for process lifetime, store.go:36-71)
```sql
SELECT pg_try_advisory_lock(hashtext('fleetrelay-dispatcher-v1'))            -- false → exit 1
SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid() AND granted)  -- every 1 s, 2 s timeout; false/error → stop
SELECT pg_advisory_unlock(hashtext('fleetrelay-dispatcher-v1'))              -- on shutdown, 2 s timeout
```

**Ping**: `pool.Ping`.

**ListDevices** (store.go:74): `SELECT device_id,display_name,adapter_type,capabilities,COALESCE(last_seen_at,'epoch'::timestamptz) FROM devices ORDER BY device_id`

**RegisterSession** (tx, store.go:95-126)
```sql
INSERT INTO devices(device_id,display_name,adapter_type,capabilities,last_seen_at) VALUES($1,$2,$3,$4,$5)
  ON CONFLICT(device_id) DO UPDATE SET display_name=excluded.display_name,adapter_type=excluded.adapter_type,capabilities=excluded.capabilities,last_seen_at=excluded.last_seen_at,version=devices.version+1
SELECT pg_advisory_xact_lock(hashtext($1))                                    -- device_id
SELECT COALESCE(MAX(session_generation),0)+1 FROM device_sessions WHERE device_id=$1
INSERT INTO device_sessions(session_id,device_id,gateway_id,session_generation,started_at) VALUES($1,$2,$3,$4,$5)   -- session_id = new UUIDv4 in app
putOutbox('device.session.started', device_id, DeviceSession, 'session:'+session_id)
```
`capabilities` param = `json.Marshal([]string)` → nil slice is the JSON literal `null` (stored as jsonb null).

**AcquireLease** (tx, store.go:128-174)
```sql
SELECT pg_advisory_xact_lock(hashtext($1))
SELECT EXISTS(SELECT 1 FROM devices WHERE device_id=$1)                       -- false → 404
UPDATE control_leases SET status='EXPIRED' WHERE device_id=$1 AND status='ACTIVE' AND expires_at <= $2
SELECT lease_id,device_id,operator_id,lease_epoch,expires_at,status FROM control_leases WHERE device_id=$1 AND status='ACTIVE'
   -- found: same operator → return it (tx rolled back, no outbox, expiry not extended); other operator → 409 ErrConflict
INSERT INTO device_counters(device_id,next_sequence,next_lease_epoch) VALUES($1,1,2) ON CONFLICT(device_id) DO UPDATE SET next_lease_epoch=device_counters.next_lease_epoch+1 RETURNING next_lease_epoch-1
INSERT INTO control_leases(lease_id,device_id,operator_id,lease_epoch,expires_at,status) VALUES($1,$2,$3,$4,$5,'ACTIVE')  -- expires = now+30s
putOutbox('lease.changed', device_id, Lease, 'lease:'+lease_id+':active')
```

**RenewLease / ReleaseLease** (store only; no HTTP route) (store.go:176-191)
```sql
UPDATE control_leases SET expires_at=$3 WHERE lease_id=$1 AND operator_id=$2 AND status='ACTIVE' AND expires_at>$4 RETURNING lease_id,device_id,operator_id,lease_epoch,expires_at,status
UPDATE control_leases SET status='RELEASED',expires_at=$3 WHERE lease_id=$1 AND operator_id=$2 AND status='ACTIVE' RETURNING ...
-- no rows → ErrStaleLease
```

**CreateCommand** (tx, store.go:193-237). `cols` = `command_id,idempotency_key,operator_id,device_id,device_sequence,lease_id,lease_epoch,command_type,payload,delivery_policy,expires_at,status,result_detail,created_at,updated_at` (store.go:245)
```sql
SELECT <cols> FROM commands WHERE operator_id=$1 AND device_id=$2 AND idempotency_key=$3   -- found → replay (200)
SELECT lease_epoch,expires_at,status FROM control_leases WHERE lease_id=$1 AND device_id=$2 AND operator_id=$3 FOR UPDATE  -- any error / not ACTIVE / expires<=now → ErrStaleLease
SELECT capabilities ? $2 FROM devices WHERE device_id=$1                      -- no row → ErrNotFound (mapFK); false → ErrInvalid
UPDATE device_counters SET next_sequence=next_sequence+1 WHERE device_id=$1 RETURNING next_sequence-1
INSERT INTO commands(command_id,operator_id,device_id,idempotency_key,device_sequence,lease_id,lease_epoch,command_type,payload,delivery_policy,expires_at,status,created_at,updated_at) VALUES($1,...,$12,$13,$13)   -- status 'PENDING_TRANSPORT'
putOutbox('command.created', command_id, Command, 'command:'+id+':created')
INSERT INTO audit_records(actor_id,action,target_id,result) VALUES($1,'command.create',$2,'ACCEPTED')
```
Note: status is created directly as `PENDING_TRANSPORT`; `ACCEPTED`/`REJECTED` are never persisted.

**GetCommand** (store.go:253-259): `SELECT <cols> FROM commands WHERE command_id=$1` (no rows → ErrNotFound).

**TransitionCommand** (store only; used by memory store/tests) (store.go:260-291): `SELECT <cols> ... FOR UPDATE`; same status → duplicate; `ValidateTransition`; DISPATCHED requires not expired; `UPDATE commands SET status=$2,result_detail=$3,updated_at=$4 WHERE command_id=$1`; putOutbox `command.status` key `command:<id>:<TO>`.

**MarkDispatched** (tx, store.go:292-346)
```sql
SELECT <cols> FROM commands WHERE command_id=$1 FOR UPDATE                   -- none → 404; device mismatch → stale session
SELECT pg_advisory_xact_lock(hashtext($1))
-- status DISPATCHED|SUCCEEDED|FAILED → duplicate; != PENDING_TRANSPORT → ErrInvalidState; expired → ErrExpired
SELECT EXISTS(SELECT 1 FROM command_attempts a WHERE a.command_id=$1 AND a.target_gateway_id=$2 AND a.target_session_generation=$3
   AND a.attempt=(SELECT MAX(attempt) FROM command_attempts WHERE command_id=$1))
 AND EXISTS(SELECT 1 FROM device_sessions s WHERE s.device_id=$4 AND s.gateway_id=$2 AND s.session_generation=$3
   AND s.session_generation=(SELECT MAX(session_generation) FROM device_sessions WHERE device_id=$4))   -- false → stale session
UPDATE commands SET status=$2,updated_at=$3 WHERE command_id=$1
putOutbox('command.status', id, Command, 'command:'+id+':DISPATCHED')
```

**Acknowledge** (tx, store.go:348-404): `SELECT <cols> ... FOR UPDATE` (none → 404); device_id/lease_epoch/device_sequence mismatch → ErrInvalid; advisory lock; same attempt+session fence query as MarkDispatched (false → stale session); status == result → duplicate; status SUCCEEDED/FAILED → ErrAckConflict; status PENDING_TRANSPORT → allowed directly if not expired (else ErrExpired); otherwise `ValidateTransition`; `UPDATE commands SET status=$2,result_detail=$3,updated_at=$4 WHERE command_id=$1`; putOutbox `command.status` key `command:<id>:<RESULT>`.

**CreateAttempt** (SERIALIZABLE tx, store.go:406-484); precondition deadline > routed else ErrInvalid
```sql
SELECT <cols> FROM commands WHERE command_id=$1 FOR UPDATE                   -- none → 404
SELECT pg_advisory_xact_lock(hashtext($1))
-- status not PENDING_TRANSPORT/DISPATCHED → ErrInvalidState; expires<=routed → ErrExpired
SELECT EXISTS(SELECT 1 FROM control_leases WHERE lease_id=$1 AND device_id=$2 AND lease_epoch=$3 AND status='ACTIVE' AND expires_at>$4)  -- false → ErrStaleLease
SELECT EXISTS(SELECT 1 FROM device_sessions WHERE device_id=$1 AND gateway_id=$2 AND session_generation=$3 AND session_generation=(SELECT MAX(session_generation) FROM device_sessions WHERE device_id=$1))  -- false → ErrStaleSession
SELECT EXISTS(SELECT 1 FROM commands WHERE device_id=$1 AND device_sequence<$2 AND status NOT IN ('SUCCEEDED','FAILED','EXPIRED','CANCELLED'))  -- true → ErrConflict (ordering)
SELECT EXISTS(SELECT 1 FROM outbox WHERE aggregate_id=$1::text AND kind='command.delivery' AND published_at IS NULL)
    OR EXISTS(SELECT 1 FROM command_attempts WHERE command_id=$1::uuid AND attempt_deadline>$2)          -- true → ErrConflict
SELECT COALESCE(MAX(attempt),0)+1 FROM command_attempts WHERE command_id=$1
INSERT INTO command_attempts(command_id,attempt,target_gateway_id,target_session_generation,routed_at,attempt_deadline) VALUES($1,$2,$3,$4,$5,$6)
putOutbox('command.delivery', id, Delivery{command,attempt}, 'delivery:<id>:<n>', created_at=routed)
UPDATE outbox SET published_at=$2 WHERE aggregate_id=$1 AND kind='command.created' AND published_at IS NULL
```

**PrepareOutboxCommand** (tx, store.go:486-536): `SELECT <cols> ... FOR UPDATE` (none → 404); status != PENDING_TRANSPORT → handled; `SELECT EXISTS(SELECT 1 FROM command_attempts WHERE command_id=$1)` true → handled; advisory lock; expired → EXPIRED; else lease check (same SQL as CreateAttempt with `now`) false → CANCELLED; neither → (not handled, proceed to route). On transition: `UPDATE commands SET status=$2,updated_at=$3 WHERE command_id=$1` + putOutbox `command.status`.

**ListRetryCandidates** (store.go:538-558; limit 64)
```sql
SELECT c.<cols>,a.attempt,a.target_gateway_id,a.target_session_generation,a.routed_at,a.attempt_deadline,(SELECT COUNT(*) FROM command_attempts x WHERE x.command_id=c.command_id)
FROM commands c JOIN LATERAL (SELECT * FROM command_attempts WHERE command_id=c.command_id ORDER BY attempt DESC LIMIT 1) a ON true
WHERE c.status IN ('PENDING_TRANSPORT','DISPATCHED') AND a.attempt_deadline<=$1
AND (c.expires_at<=$1 OR NOT EXISTS(SELECT 1 FROM outbox o WHERE o.business_key='delivery:'||c.command_id||':'||a.attempt AND o.published_at IS NULL))
ORDER BY a.attempt_deadline LIMIT $2
```

**ResolveAttemptDeadline** (tx, store.go:560-612): `SELECT <cols> ... FOR UPDATE`; advisory lock; `SELECT COUNT(*) FROM command_attempts WHERE command_id=$1`; if not expired: `SELECT EXISTS(SELECT 1 FROM command_attempts WHERE command_id=$1::uuid AND attempt_deadline>$2) OR EXISTS(SELECT 1 FROM outbox WHERE aggregate_id=$1::text AND kind='command.delivery' AND published_at IS NULL)` true → no change. Then PENDING_TRANSPORT ∧ expired → EXPIRED; DISPATCHED ∧ (expired ∨ attempts ≥ max) → ACK_TIMEOUT; `UPDATE commands SET status=$2,updated_at=$3 WHERE command_id=$1` + putOutbox `command.status`; returns changed=true.

**ClaimOutbox** (plain read, not a lock; store.go:613-631; limit 64)
```sql
SELECT outbox_id,aggregate_id,kind,payload,created_at,publication_failures
FROM outbox WHERE published_at IS NULL AND next_publish_at <= statement_timestamp()
ORDER BY next_publish_at,created_at,outbox_id LIMIT $1
```

**MarkOutboxPublished** (tx, store.go:632-659)
```sql
UPDATE outbox SET published_at=$2 WHERE outbox_id=$1 AND published_at IS NULL RETURNING kind,payload   -- no row → ErrNotFound (caller treats as success)
UPDATE command_attempts SET attempt_deadline=$3 WHERE command_id=$1 AND attempt=$2   -- only kind command.delivery; $3 = now + (deadline - routed_at) from payload, i.e. ACK window restarts at publication
```

**DeliveryCurrent** (preflight before XADD; store.go:663-676)
```sql
SELECT EXISTS(SELECT 1 FROM commands c JOIN command_attempts a ON a.command_id=c.command_id JOIN control_leases l ON l.lease_id=c.lease_id
 WHERE c.command_id=$1 AND a.attempt=$2 AND a.target_gateway_id=$3 AND a.target_session_generation=$4
 AND c.status IN ('PENDING_TRANSPORT','DISPATCHED') AND c.expires_at>$5
 AND l.status='ACTIVE' AND l.expires_at>$5 AND l.lease_epoch=c.lease_epoch
 AND a.attempt=(SELECT MAX(attempt) FROM command_attempts WHERE command_id=c.command_id)
 AND EXISTS(SELECT 1 FROM device_sessions s WHERE s.device_id=c.device_id AND s.gateway_id=$3 AND s.session_generation=$4
 AND s.session_generation=(SELECT MAX(session_generation) FROM device_sessions WHERE device_id=c.device_id)))
```
false → the intent is retired (marked published without XADD).

**putOutbox** (store.go:677-684): `INSERT INTO outbox(aggregate_id,kind,payload,business_key,created_at,next_publish_at) VALUES($1,$2,$3,$4,$5,$5) ON CONFLICT(business_key) DO NOTHING`

**DeferOutbox** (outbox.go:13-23; delay must be 1 ms..30 s and failures ≥ 0, else ErrInvalid)
```sql
UPDATE outbox SET publication_failures=LEAST(publication_failures,2147483646)+1,
    next_publish_at=clock_timestamp()+($3::bigint * interval '1 microsecond')
WHERE outbox_id=$1 AND published_at IS NULL AND publication_failures=$2      -- $3 = delay in microseconds; RowsAffected==1 → changed
```

**OutboxStats** (outbox.go:33-40)
```sql
SELECT count(*), count(*) FILTER (WHERE next_publish_at > statement_timestamp()),
  COALESCE(GREATEST(EXTRACT(EPOCH FROM statement_timestamp()-min(created_at)),0),0)::double precision
FROM outbox WHERE published_at IS NULL
```

Outbox kinds and business keys: `device.session.started`/`session:<session_id>`; `lease.changed`/`lease:<lease_id>:active`; `command.created`/`command:<id>:created`; `command.status`/`command:<id>:<STATUS>`; `command.delivery`/`delivery:<id>:<attempt>`.

Error mapping: `pgx.ErrNoRows` → `ErrNotFound` (GetCommand, MarkDispatched, Acknowledge, CreateAttempt, Prepare, Resolve, MarkOutboxPublished) or `ErrStaleLease` (Renew/Release); `mapFK` (store.go:685-690) = ErrNoRows → ErrNotFound, else wrap `postgres: %w` (→ 500). **There is no unique-violation (23505) handling**: a concurrent duplicate `POST /v1/commands` that loses the race returns 500, not a replay. No serialization-failure (40001) retry in CreateAttempt; failures are deferred by the outbox backoff.

Java deviations (§16): generation-java-long, case-insensitive-name-fold, type-binding-coercion, store-pool-internals, mapper-repeated-object-keys.

---

## 7. Timing and size constants

| Constant | Value | Source |
|---|---|---|
| Outbox poll | ticker 250 ms; each batch ctx 15 s | dispatcher main.go:85, 95 |
| Outbox batch size | 64 rows; one follow-up pass (another 64) if any `command.created` row succeeded in the pass | outbox.go:35-46, 50, 68-70 |
| Per-item publish+confirm timeout | 2 s (`publicationTimeout`) | outbox.go:17, 59 |
| DeferOutbox timeout | 1 s (parent ctx, not item ctx); DeferOutbox error aborts the rest of the pass | outbox.go:76-81 |
| Publish backoff | `ceiling = min(1s << min(max(f,0),5), 30s)`; `delay = ceiling/2 + rand[0, ceiling/2]` (inclusive, ns resolution) with f = persisted `publication_failures` before increment → 0.5–1 s, 1–2, 2–4, 4–8, 8–16, 15–30 s cap | outbox.go:28-32 |
| Retry scan | ticker 1 s, ctx 15 s, limit 64 | main.go:87, 101, 165 |
| ACK deadline (attempt window) | 3 s from routing, reset to 3 s from publication confirm | main.go:161, 194; store.go:654 |
| MAX_DELIVERY_ATTEMPTS | default 3 | main.go:89 |
| Leadership check | every 1 s, 2 s timeout | main.go:48, 55 |
| Lease TTL | 30 s (fixed; `ttl_seconds` validated 1..300 but ignored) | control-api main.go:70; server.go:191 |
| Gateway alive key | TTL 3 s, refresh 1 s | gateway main.go:65, 73, 81 |
| Device presence key | TTL 20 s, refreshed on heartbeat | gateway main.go:113, 136 |
| Server heartbeat / ServerHello interval | 5 s | gateway main.go:122, 163 |
| Gateway → control-api ACK/DISPATCHED POST timeout | 3 s | gateway main.go:149, 178 |
| Per-device command buffer | 16 | gateway main.go:116 |
| XREADGROUP | COUNT 32, BLOCK 2 s | gateway main.go:244 |
| XAUTOCLAIM | min-idle 3 s, start 0-0, COUNT 32 | gateway main.go:253 |
| WS reliable queue | 64 frames | gateway main.go:358 |
| WS read limit | 1 MiB | gateway main.go:357 |
| Command status poll | 200 ms until terminal or expires_at+10 s | gateway main.go:321-323 |
| Gateway shutdown | HTTP 5 s then gRPC GracefulStop | gateway main.go:499-502 |
| Dispatcher HTTP shutdown | 3 s | dispatcher main.go:81 |
| Dispatcher metrics query timeout | 1 s | outbox.go:92 |
| REST body limit | 1 MiB | server.go:124 |
| Stream MAXLEN (fleet events, telemetry) | ~10000 | dispatcher main.go:140; gateway main.go:157,159 |
| Device-sim heartbeat+telemetry | 5 s | device-sim main.go:82 |
| Device-sim reconnect backoff | 1 s, doubles while < 8 s (1,2,4,8,8,...), never reset after a successful session | device-sim main.go:33, 49-51 |
| Device-sim execution delay | `ADAPTER_DELAY_MS` default 25 ms | device-sim main.go:112 |
| Journal | max 10,000 entries; max file read 16 MiB | journal.go:21, 77 |
| wsprobe overall timeout | 30 s | wsprobe main.go:45 |

Java deviations (§16): cold-jvm-latency.

---

## 8. State machine (`internal/control/model.go`)

Statuses (model.go:26-36): `REJECTED, ACCEPTED, PENDING_TRANSPORT, DISPATCHED, SUCCEEDED, FAILED, ACK_TIMEOUT, EXPIRED, CANCELLED`.

`CanTransition` (model.go:42-56):

| From | Allowed to |
|---|---|
| ACCEPTED | PENDING_TRANSPORT, REJECTED |
| PENDING_TRANSPORT | DISPATCHED, EXPIRED, CANCELLED |
| DISPATCHED | SUCCEEDED, FAILED, ACK_TIMEOUT |
| ACK_TIMEOUT | SUCCEEDED, FAILED (late ACK reconciliation) |
| all others (REJECTED, SUCCEEDED, FAILED, EXPIRED, CANCELLED) | none |

`ValidateTransition` error text: `invalid command state transition: <FROM> -> <TO>` (model.go:180-185).
`TerminalForOrdering` = SUCCEEDED, FAILED, EXPIRED, CANCELLED (model.go:38-40; mirrored in SQL `status NOT IN (...)`, store.go:448). ACK_TIMEOUT and REJECTED are not terminal for ordering.
UI-terminal (gateway) adds ACK_TIMEOUT and REJECTED (gateway main.go:317-319).

Transitions actually performed outside `CanTransition`: Acknowledge moves PENDING_TRANSPORT → SUCCEEDED/FAILED directly (fast ACK before DISPATCHED is persisted) (store.go:387-390). Duplicate rules: MarkDispatched treats DISPATCHED/SUCCEEDED/FAILED as duplicate; Acknowledge treats status == result as duplicate.

Delivery policy: `REQUIRE_ONLINE` (default), `QUEUE_UNTIL` (model.go:60-63). Roles: `viewer`, `operator`, `admin` (model.go:67-71). Mutations require operator or admin (service.go:57,82).

Java deviations (§16): core-records-unknown-enum, D-3, D-30.

---

## 9. Environment variables

Parsing: all services use `env(k, default)` = value if non-empty else default (empty string == unset). No trimming or validation unless stated.

| Variable | Service | Default | Parsing / missing / invalid | Source |
|---|---|---|---|---|
| DATABASE_URL | control-api | (none) | pgx `ParseConfig` (via `pgxpool`): a `postgres://` or `postgresql://` URL or a keyword/value string, completed by the `PG*` variables and pgconn's defaults (passfile, service file, a unix-socket default host); `pool_*` and three pgx keys are consumed, other keys are runtime parameters. unset → **in-memory store** (warn `using in-memory store; state is not durable`), presence always true if REDIS_ADDR unset; set but unreachable → exit 1 | control-api main.go:26-37 |
| DATABASE_URL | dispatcher | (none) | parsed as for control-api. unset → `panic("DATABASE_URL is required")` (exit 2, stack trace); unreachable → exit 1 | dispatcher main.go:30-34, 219-225 |
| REDIS_ADDR | control-api | (none) | a value starting with `/` is a unix socket path (go-redis), otherwise `host:port`. unset + DATABASE_URL set → exit 1 (`REDIS_ADDR is required with durable mode to enforce REQUIRE_ONLINE`); unreachable at start is not checked (readyz fails) | main.go:38-68 |
| REDIS_ADDR | gateway, dispatcher | `redis:6379` | a value starting with `/` is a unix socket path (go-redis), otherwise `host:port`. not checked at start for dispatcher; gateway SetNX failure → exit 1 | gateway 465; dispatcher 71 |
| HTTP_ADDR | control-api / gateway | `:8080` / `:8081` | Go listen address syntax | control-api 80; gateway 496 |
| GRPC_ADDR | gateway | `:9090` | listen failure → panic | gateway 473 |
| METRICS_ADDR | dispatcher | `:8082` | listen failure → cancel → exit 0 | dispatcher 73-79 |
| GATEWAY_ID | gateway | `gateway-a` | used in key names, consumer name, sessions | gateway 466 |
| CONTROL_API_URL | gateway | `http://control-api:8080` | base URL, paths appended | gateway 467 |
| INTERNAL_SHARED_TOKEN | control-api, gateway | `dev-internal-only` | empty is impossible via env (falls back to default) | control-api 82; gateway 467 |
| DEV_OPERATOR_TOKEN | control-api, gateway | `dev-operator-token` | gateway also uses it as Bearer for PEL-retirement GET | same |
| DEV_VIEWER_TOKEN | control-api, gateway | `dev-viewer-token` | | same |
| WS_ORIGINS | gateway | `localhost:* 127.0.0.1:*` | whitespace-separated patterns; read on **every** `/ws` request | gateway 352 |
| MAX_DELIVERY_ATTEMPTS | dispatcher | `3` | `uint32(envInt(...))` on a 64-bit Go `int`. `strconv.Atoi` error or a parsed value `< 1` → 3. A value that fits in int64 is then truncated to uint32: `4294967296` (`2^32`) → 0, `4294967297` → 1. A digit string outside int64 is an `Atoi` error, so the fallback stays 3. Java `GoConfig.dispatcherInt` must truncate the same way and must not reject those values | dispatcher 89, 232-238 |
| DEVICE_ID | device-sim | `vacuum-floor-2` | | device-sim 26 |
| GATEWAY_GRPC_ADDR | device-sim | `stream-gateway:9090` | comma-separated, each trimmed, round-robin per connection attempt | device-sim 25, 36 |
| DEVICE_JOURNAL_PATH | device-sim | (empty) | empty → in-memory journal, no lock file, SIM_EXIT_AFTER_PERSIST disabled | device-sim 27; journal.go:56-58 |
| ADAPTER_DELAY_MS | device-sim | `25` | `strconv.Atoi`; invalid → 25; negative accepted (fires immediately); read per command | device-sim 112, 141-147 |
| DROP_FIRST_ACK | device-sim | `false` | exactly `true` enables; read per command | device-sim 121 |
| SIM_EXIT_AFTER_PERSIST | device-sim | `false` | exactly `true` enables; read per command | device-sim 116 |
| FLEETRELAY_TEST_DATABASE_URL, FLEETRELAY_TEST_REDIS_ADDR, FLEETRELAY_TEST_BIN_DIR, FLEETRELAY_REQUIRE_INTEGRATION | Go tests | – | missing → skip, or fail when `FLEETRELAY_REQUIRE_INTEGRATION=1` | internal/testutil/postgres.go:23-33 |

Set in compose but **not read by any Go code**: `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_INSECURE`, `LOG_LEVEL`, `JWT_DEV_SECRET`, `CONTROL_API_ADDR`, `GRPC_ADDR` on control-api (deploy/compose/docker-compose.yml:6-8, 68-69, 137).

Java deviations (§16): FU-3, ws-origins-invalid-utf8, D-22, env-bytes-fail-closed, environ-fallback-fail-closed, fat-jar-listen-addresses, launcher-repeated-env, live-second-device-sim, WSPROBE_URL, dispatcher-store-bounds, P3-2-D1, P3-2-D2, P3-2-D3, P3-2-D4, P3-2-D5, P3-2-D6, P3-2-D7, P3-2-D8, P3-2-D9, P3-2-D10, P3-2-D11, P3-2-D12, P3-2-D13, P3-2-D14, P3-2-D15, P3-2-D16, P3-2-D17, P3-2-D18, P3-2-D19, P3-2-D20, P3-2-D21, P3-2-D22, P3-2-D23, P3-2-D24, verify-full-common-name (closed by P4-12).

---

## 10. Prometheus metrics, alerts, dashboards

### 10.1 Emitted by Go

| Service | Metric | Type | Labels | HELP | Exact exposition |
|---|---|---|---|---|---|
| control-api | `fleetrelay_up` | gauge | none | `Process readiness.` | static, always 1 (server.go:100-103) |
| gateway | `fleetrelay_up` | (no TYPE line) | none | (none) | body `fleetrelay_up 1\n` only (gateway main.go:494) |
| dispatcher | `fleetrelay_up` | gauge | none | `Dispatcher metrics endpoint is responding.` | `fleetrelay_up 1` |
| dispatcher | `fleetrelay_outbox_pending` | gauge | none | `Committed outbox rows not yet handled, including delayed retries.` | `%d` |
| dispatcher | `fleetrelay_outbox_retry_waiting` | gauge | none | `Unhandled outbox rows waiting for their next publication time.` | `%d` |
| dispatcher | `outbox_oldest_unpublished_seconds` | gauge | none | `Age of the oldest unhandled outbox row, including delayed retries.` | `%.6f` (e.g. `0.000000`) |

Dispatcher body (outbox.go:101-105), in this order, each line `\n`-terminated:
```
# HELP fleetrelay_up Dispatcher metrics endpoint is responding.
# TYPE fleetrelay_up gauge
fleetrelay_up 1
# HELP fleetrelay_outbox_pending Committed outbox rows not yet handled, including delayed retries.
# TYPE fleetrelay_outbox_pending gauge
fleetrelay_outbox_pending <int>
# HELP fleetrelay_outbox_retry_waiting Unhandled outbox rows waiting for their next publication time.
# TYPE fleetrelay_outbox_retry_waiting gauge
fleetrelay_outbox_retry_waiting <int>
# HELP outbox_oldest_unpublished_seconds Age of the oldest unhandled outbox row, including delayed retries.
# TYPE outbox_oldest_unpublished_seconds gauge
outbox_oldest_unpublished_seconds <float %.6f>
```
Tests grep the literal substrings `fleetrelay_outbox_pending 0\n`, `fleetrelay_outbox_pending 2\n`, `fleetrelay_outbox_retry_waiting 1\n`, `\noutbox_oldest_unpublished_seconds `, `outbox_oldest_unpublished_seconds 0.000000\n` and the Content-Type prefix `text/plain; version=0.0.4` (cmd/dispatcher/outbox_metrics_integration_test.go:37-55; tests/integration/runtime_test.go:182). A Java Micrometer registry would add `# EOF`/`_total`/label changes or other formatting; the dispatcher endpoint must be hand-written or otherwise byte-compatible.

### 10.2 Consumers

| Consumer | Uses | Source |
|---|---|---|
| Prometheus scrape (compose) | jobs `control-api` (control-api:8080), `stream-gateway` (gateway-a:8081, gateway-b:8081), `dispatcher` (dispatcher:8082), path `/metrics`, 10 s | deploy/observability/prometheus.yml |
| Prometheus scrape (lab) | same jobs, 2 s interval, 1 s timeout | tests/docker/prometheus.yml |
| Alert `FleetRelayTargetDown` | `up{job=~"control-api\|stream-gateway\|dispatcher"} == 0` for 30s, critical | alerts.yml:4-10 |
| Alert `FleetRelayOutboxBacklog` | `outbox_oldest_unpublished_seconds{job="dispatcher"} > 30` for 1m | alerts.yml:11-17 |
| Alert `FleetRelayOutboxRetryWaiting` | `fleetrelay_outbox_retry_waiting{job="dispatcher"} > 0` for 5m | alerts.yml:18-24 |
| Alerts `FleetRelayRedisConsumerLag`, `FleetRelayCommandAckP95High`, `FleetRelayTelemetryDropRateHigh` | `redis_consumer_lag`, `command_end_to_end_seconds_bucket`, `telemetry_dropped_total`, `telemetry_received_total` — **not emitted by any Go service** | alerts.yml:25-45 |
| promtool unit test | backlog/retry alerts with labels `job=dispatcher, instance=dispatcher:8082` | outbox-alerts.test.yml |
| Dashboard `fleetrelay-command-delivery` ("Command Delivery") | `outbox_oldest_unpublished_seconds`, `fleetrelay_outbox_pending`, `fleetrelay_outbox_retry_waiting` (+ not-emitted `command_end_to_end_seconds_bucket`, `command_delivery_attempts_total{result}`, `commands_by_status_total{status}`); lab script asserts a panel expr contains `fleetrelay_outbox_pending` | grafana/dashboards/command-delivery.json; scripts/verify-docker-lab.py:246-251 |
| Dashboards connection-health, failure-injection, fleet-overview | `up`, `ALERTS`, `outbox_oldest_unpublished_seconds`; not-emitted `connected_devices`, `connected_operators`, `device_reconnect_seconds_bucket`, `grpc_stream_duration_seconds_bucket`, `websocket_outbound_queue_depth`, `redis_consumer_lag`, `stale_lease_rejections_total`, `stale_session_rejections_total`, `telemetry_received_total`, `telemetry_dropped_total`, `commands_by_status_total` | grafana/dashboards/*.json |
| Lab script | `up{job=~"control-api\|dispatcher\|stream-gateway"} == 1` count 4; `fleetrelay_outbox_pending{job="dispatcher"}` non-empty | scripts/verify-docker-lab.py:243-245 |

---

## 11. device-sim journal and wsprobe

### 11.1 Journal (`cmd/device-sim/journal.go`)

File at `DEVICE_JOURNAL_PATH`; single JSON object written with `json.Marshal` (compact, no trailing newline), field order:
```json
{"version":1,"device_id":"lab-device-1","last_sequence":7,"lease_epoch":2,"simulated_effects":3,
 "executed":{"<command_id>":{"result":1,"detail":"executed by deterministic simulator","fingerprint":"<64 lowercase hex>","sequence":7,"lease_epoch":2}}}
```
`result` is the numeric AckResult (1 = SUCCEEDED); `executed` keys sorted (Go map marshal). Only successful executions are cached.

| Rule | Detail | Source |
|---|---|---|
| Owner lock | `<path>.lock`, created 0600, `flock(LOCK_EX\|LOCK_NB)`; busy → `journal already owned: ...` → exit 1 | 59-67 |
| Missing file | fresh state (version 1, empty executed) | 68-71 |
| Load | ≤16 MiB, `DisallowUnknownFields`, exactly one JSON value (trailing data → error) | 77-85 |
| Validate | version==1; device_id==DEVICE_ID; executed non-null; ≤10,000 entries; simulated_effects == len(executed); each entry: id non-empty, fingerprint hex of 32 bytes, sequence>0, lease_epoch>0, result==1; last_sequence == max(sequence); lease_epoch == max(lease_epoch). Failure → `invalid journal; refusing execution: ...` → exit 1 | 96-112 |
| Fingerprint | SHA-256 of deterministic proto marshal of the Command with `session_generation` zeroed, lowercase hex | 123-133 |
| Execute order | if state failed → error `journal persistence failed; restart required`; REJECTED `invalid_command` (empty id, seq 0, epoch 0, expires_at nil/invalid); REJECTED `stale_session` (command generation ≠ session generation); cached id: fingerprint mismatch → REJECTED `command_fingerprint_conflict`, else replay cached result/detail (no new effect); REJECTED `stale_lease` (epoch < journal epoch); REJECTED `stale_sequence` (seq ≤ last_sequence); REJECTED `expired`; capacity 10,000 → error `simulator journal capacity reached`; wait delay (ctx cancel → error); SUCCEEDED detail `executed by deterministic simulator` | 138-192 |
| Persist | marshal → `CreateTemp(dir, ".fleetrelay-journal-*")` (0600) → write → fsync → close → rename over path → open dir → fsync dir; temp removed on failure | 205-235 |
| Fail closed | any persist error sets `failed=true`; in-memory snapshot not advanced; every later execute errors until restart | 193-200, 141-143 |
| Error effect | execute error → `run` returns error → disconnect and reconnect loop (process does not exit) | device-sim main.go:113-115 |

Rejections are sent as ACKs with `ACK_RESULT_REJECTED`, which the gateway converts to `FAILED`.

### 11.2 wsprobe (`tests/e2e/wsprobe/main.go`)

No flags/env. Dials `ws://127.0.0.1:13000/ws` (the e2e web/nginx port) with header `Origin: http://localhost:3000`, overall timeout 30 s. Sends envelopes `{"schema_version":1,"message_id":"e2e-<n>","type":...,"device_id":...(omitempty),"payload":...}`:
1. `authenticate {"token":"dev-operator-token"}` → expects next frame `authenticated`.
2. `subscribe {"topics":["fleet","commands","leases"]}` → expects next frame `snapshot`.
3. `lease.acquire` device `vacuum-floor-3` `{"ttl_seconds":30}` → expects next frame `lease.changed` with non-empty `payload.lease.lease_id`.
4. `command.request` device `vacuum-floor-3` `{lease_id, idempotency_key:"ws-e2e-<unixnano>", command_type:"PAUSE_TASK", payload:{"source":"ws-e2e"}, delivery_policy:"REQUIRE_ONLINE", expires_at: now+1 min RFC3339Nano UTC}` → expects next frame `command.status` with non-empty `command_id`.
5. Reads frames, skipping non-`command.status`, until same `command_id` with status in {SUCCEEDED, FAILED, ACK_TIMEOUT, EXPIRED}.

Stdout lines: `ws type=<type> device=<device_id> payload=<raw>` per frame; `command_id=<id> initial_status=<status>`; `ws_terminal_status=<status>`. Exit 0 on success; any mismatch/timeout → panic (exit 2). Requires strict frame ordering for steps 1-4 (each reply is the very next frame).
E2E override sets device-sim `ADAPTER_DELAY_MS=10000` on `vacuum-floor-1` and remaps ports (tests/e2e/docker-compose.override.yml).

Java deviations (§16): proto-recursion-limit, jackson-limits, eintr-not-retried, executed-key-name-length, ill-formed-utf8-rejected, jackson-error-text, journal-syntax-error-text, non-amd64-fails-closed, oneof-message-remerge, A6, persist-error-path-text, quote-unicode-version, unknown-proto-fields-reencoded, close-1005-empty-close, live-second-device-sim, read-limit-fragment-count, stderr-dial-403-text, stderr-one-line, stderr-server-close-text, stderr-timeout-text, stderr-too-big-text, too-big-no-close-1009, WSPROBE_URL, case-insensitive-name-fold, type-binding-coercion, inbound-queue-full-latency, mapper-repeated-object-keys.

---

## 12. Logging and exit codes

All services log JSON lines via `slog.NewJSONHandler(os.Stdout, nil)` (level INFO; keys `time`, `level`, `msg`, plus attrs). No script parses log text except Go test race detection (`WARNING: DATA RACE`, runtime_test.go:60).

| Service | Condition | Log `msg` | Exit |
|---|---|---|---|
| control-api | PG open/ping fails | `postgres unavailable` | 1 |
| control-api | DATABASE_URL without REDIS_ADDR | `REDIS_ADDR is required with durable mode to enforce REQUIRE_ONLINE` | 1 |
| control-api | listen/serve error | `server stopped` | 1 |
| dispatcher | DATABASE_URL unset | panic `DATABASE_URL is required` | 2 |
| dispatcher | PG unavailable | `postgres unavailable` | 1 |
| dispatcher | lock query error / lock held elsewhere | `acquire dispatcher leadership` / `another dispatcher is already active` | 1 |
| dispatcher | leadership lost, HTTP server failure, SIGINT/SIGTERM | `dispatcher leadership lost; stopping` / `dispatcher HTTP stopped` | **0** (main returns) |
| dispatcher | per-item failure | WARN `publish or confirm outbox` (`outbox_id`, `error`); INFO `outbox retry scheduled` (`retry_delay`) | – |
| gateway | alive key held / Redis error at start | `register gateway liveness` | 1 |
| gateway | gRPC listen failure | panic | 2 |
| gateway | liveness ownership lost | `gateway liveness ownership lost; stopping` | **0** |
| device-sim | journal open/validate/lock failure | `open execution journal` | 1 |
| device-sim | `SIM_EXIT_AFTER_PERSIST=true`, journal path set, command newly executed and persisted, before ACK | WARN `injected simulator exit after durable result before ACK` (`command_id`) | **86** |
| device-sim | ACK sent | INFO `command acknowledged` (`command_id`, `result` = enum name e.g. `ACK_RESULT_SUCCEEDED`) | – |
| device-sim | stream ended | WARN `device disconnected` (`error`, `retry`) | – |

`DROP_FIRST_ACK=true`: the first ACK per command_id per process is silently not sent (in-memory set); the redelivered command is answered from the journal cache (device-sim main.go:120-128). The lab `device-crash` service relies on exit 86 plus `restart: unless-stopped` and then expects the same command to succeed with `simulated_effects` incremented exactly once (scripts/verify-docker-lab.py:181-193).

Java deviations (§16): FU-3, env-bytes-fail-closed, environ-fallback-fail-closed, non-amd64-fails-closed, D-6, exit-latency, goroot-zoneinfo-fallback, grpc-error-text, pre-main-signal-window, signal-inherited-sig-ign, signal-one-handle-per-process, sigquit-thread-dump, sigterm-exits-0, slog-badkey-null-message, worker-throwable-exit-2, occupied-http-addr-exits-1.

---

## 13. Containers

| Item | Value | Source |
|---|---|---|
| Image | multi-stage; runtime `alpine:3.22` with `ca-certificates tzdata wget`; user/group `fleetrelay` (system), `USER fleetrelay`; `/var/lib/fleetrelay` owned by fleetrelay; binary `/usr/local/bin/fleetrelay` as ENTRYPOINT; one image per service via `SERVICE` build arg | deploy/docker/go-service.Dockerfile |
| Lab app hardening (`x-app`) | `init: true`, `restart: unless-stopped`, `read_only: true`, `tmpfs: [/tmp]`, `cap_drop: [ALL]`, `no-new-privileges:true`, `cpus: 1`, `mem_limit: 256m`, `pids_limit: 128` | tests/docker/compose.yml:2-11 |
| Lab assertions | `ReadonlyRootfs` true, `Memory == 268435456`, `NanoCpus == 1000000000`, `Config.User == "fleetrelay"` (exact string), `id -u` != 0 via `docker compose exec`; journal read with `cat /var/lib/fleetrelay/device-N.json` inside the device container | scripts/verify-docker-lab.py:174-178, 135-136 |
| Healthchecks | `wget -q -O /dev/null http://127.0.0.1:<port>/readyz` (lab: control-api 8080, gateways 8081, dispatcher 8082; interval 2 s, timeout 2 s, retries 30); dev compose uses `/healthz` | tests/docker/compose.yml:66-106; deploy/compose/docker-compose.yml:75-126 |
| Image selection | `LAB_TAG` (default `candidate`) is substituted only into control-api, gateway-a, gateway-b and device-sim (`${LAB_TAG:-candidate}`). The dispatcher image is `${DISPATCHER_IMAGE:-fleetrelay-lab-dispatcher:candidate}` and does not read `LAB_TAG`, so an A/B run points `DISPATCHER_IMAGE` at the other build. Java images are selected by the `*_IMAGE` variables (`CONTROL_API_IMAGE`, `GATEWAY_A_IMAGE`, `GATEWAY_B_IMAGE`, `DISPATCHER_IMAGE`, `DEVICE_SIM_IMAGE`), not by `LAB_TAG` | tests/docker/compose.yml:58-109 |
| Lab tokens | `INTERNAL_SHARED_TOKEN=lab-internal-only`, `DEV_OPERATOR_TOKEN=lab-operator-only` (viewer token left at default) | tests/docker/compose.yml:12-16 |
| Device volume | `device-state:/var/lib/fleetrelay`, journals `/var/lib/fleetrelay/device-<n>.json` (writable under read-only rootfs; temp files and `.lock` created in the same dir) | tests/docker/compose.yml:107-144 |
| Startup order | migrate (completed) → control-api (healthy) → gateways (healthy) → devices; dispatcher after control-api | tests/docker/compose.yml |

Required tools inside Java images to keep scripts working: `wget`, `cat`, `id` (busybox or equivalent), user named `fleetrelay`, writable `/tmp` only.

Java deviations (§16): device-sim-image-healthcheck.

---

## 14. Go test inventory

Source: `grep '^func Test'` over `*_test.go` (`go test -list` was not run; no Benchmark/Fuzz/Example functions exist). "Needs" = environment required; tests skip without it unless `FLEETRELAY_REQUIRE_INTEGRATION=1`.

| File | Test (subtests) | Needs | Asserts (short) |
|---|---|---|---|
| internal/control/service_test.go | TestLeaseFencingAndIdempotentCommand | – (memory store) | lease conflict, idempotent replay |
| | TestStaleSessionAndLateAckReconciliation | – | stale-session reject only; the body never builds ACK_TIMEOUT and never checks a late ACK |
| | TestConcurrentLeaseHasSingleWinner | – | one lease winner |
| | TestStateMachineProperty | – | CanTransition table |
| | TestFastAckIsAtomicAndBoundToAttempt | – | ACK before DISPATCHED, attempt binding |
| | TestListDevicesReflectsPresence | – | the one fixture device is ONLINE; the presence func is nil; no OFFLINE assertion |
| internal/controlhttp/server_test.go | TestInternalEndpointRequiresSharedToken | – | `POST /v1/sessions` without token → 403 |
| | TestReadinessFailsClosed | – | `/readyz` → 503 |
| internal/relay/outbound_test.go | TestBoundedReliableAndCoalescedTelemetry | – | queue full → ErrSlowConsumer; telemetry latest-wins |
| internal/control/postgres/delivery_integration_test.go | TestAttemptAndDeliveryCommitTogether | PG | attempt + delivery outbox in one commit |
| | TestUnpublishedAttemptSurvivesReopenWithoutBudgetConsumption | PG | reopen keeps intent, no new attempt |
| | TestConcurrentAttemptCreatorsHaveOneDurableIntent | PG | single intent under concurrency |
| | TestDeliveryFencesAndExpiry (`session_replacement`, `lease_release`, `command_expiry`, `terminal_ack`) | PG | DeliveryCurrent false after each fence |
| internal/control/postgres/outbox_integration_test.go | TestOutboxRetrySurvivesReopenAndRejectsStaleFailure | PG | DeferOutbox optimistic on publication_failures |
| | TestOutboxRetryMigrationPreservesExistingRows | PG | 000002 sets next_publish_at=created_at |
| | TestOutboxDeferralCancellationAndBounds | PG | delay bounds 1 ms..30 s, cancellation |
| cmd/dispatcher/outbox_test.go | TestPublicationBackoffBounds | – | windows for f=-1,0,1,4,5,MaxInt32 |
| cmd/dispatcher/delivery_integration_test.go | TestRedisPublicationFailureReusesDurableDelivery (`before_xadd`, `after_xadd_lost_reply`) | PG, Redis | same delivery_id reused, no extra attempt |
| | TestConfirmationFailureDefersSameDelivery | PG, Redis | confirm failure defers same row |
| cmd/dispatcher/outbox_metrics_integration_test.go | TestOutboxMetricsIncludeDelayedRowsAndFailClosed | PG | exposition text, 503 on DB failure |
| | TestOutboxItemTimeoutDoesNotCancelNextRow | PG, Redis | 2 s item timeout isolation |
| cmd/dispatcher/outbox_progress_integration_test.go | TestOutboxBatchPublishesNewCommittedIntentWithoutAnotherTick | PG, Redis | follow-up pass publishes delivery |
| | TestOutboxBatchMakesProgressPastPoisonRows | PG, Redis | bad rows deferred, others proceed |
| cmd/device-sim/journal_test.go | TestJournalReplayAfterReopenAndFingerprintConflict | temp dir | cached replay; fingerprint conflict |
| | TestJournalRejectsCorruptionWrongDeviceAndConcurrentOwner | temp dir | validation and flock |
| | TestJournalPersistenceFailureRequiresRestart | temp dir | fail closed |
| | TestJournalConcurrentDuplicateHasOneSimulatedEffect | temp dir | single effect |
| | TestJournalCancellationAndFences | temp dir | ctx cancel, stale lease/sequence |
| tests/integration/runtime_test.go | TestRealServicesDeliverCommandToSimulator | PG, Redis, built binaries (`FLEETRELAY_TEST_BIN_DIR` with `control-api`, `stream-gateway`, `dispatcher`, `device-sim`) | REST → outbox → Redis → gateway → gRPC sim → SUCCEEDED; duplicate same id; attempts=1; dispatcher `/metrics` contains `fleetrelay_outbox_pending 0\n` |

Totals: 29 top-level tests (10 unit, 5 journal, 14 integration) and 6 subtests. Unit is `service_test.go` (6), `server_test.go` (2), `outbound_test.go` (1) and `TestPublicationBackoffBounds` (1). Journal is the five functions in `journal_test.go`. Integration is the 14 functions under `internal/control/postgres`, `cmd/dispatcher` (excluding `TestPublicationBackoffBounds`) and `tests/integration`. The 6 subtests are `TestDeliveryFencesAndExpiry` (4) and `TestRedisPublicationFailureReusesDurableDelivery` (2). Integration runner: `scripts/test-integration.sh` (PG 127.0.0.1:15439, Redis 127.0.0.1:16389, `go test -race -count=1 -v ./internal/control/postgres ./cmd/dispatcher ./tests/integration`).

All 29 Go test functions now have Java counterparts, listed in `docs/java-port/test-mapping.md` (P2-10 adds `dev.fleetrelay.it.RealServicesDeliverCommandToSimulatorIT` for `TestRealServicesDeliverCommandToSimulator`).

---

Java deviations (§16): it-no-jvm-race-detector.

## 15. Known non-obvious behaviour a Java port must keep (or consciously change)

1. Error bodies end with `\n` (json.Encoder); gateway/dispatcher `/healthz` bodies have no newline and are `text/plain`, not JSON content type.
2. WS outbound frames have keys sorted (`device_id, payload, schema_version, type`), always include `device_id` (empty string), and never include `message_id`/`sent_at`.
3. Slow-consumer 1013 close only happens on `lease.acquire`/`command.request` pushes; other overflowing pushes (including `watchCommand` status pushes) are dropped silently (watcher stops).
4. Idempotent replay of `POST /v1/commands` happens after presence/expiry/payload checks (an offline device gets 422 even for a replay), does not compare the body, and returns 200 instead of 201. Concurrent duplicates get 500 (no 23505 mapping).
5. Any DB error during the lease lookup in CreateCommand is reported as 409 `stale control lease`.
6. Invalid UUIDs in `/v1/commands/{id}` paths produce 500, not 404. pgx sends the text and PostgreSQL raises `22P02`. It is not a client-side encode error. Java must not parse the UUID before the query.
7. `ttl_seconds` is range-checked but ignored; re-acquiring an own active lease returns the same lease with 201 and does not extend it.
8. `GET /v1/devices` returns `{"devices":null}` when the table is empty (PG store); devices registered with no capabilities store jsonb `null`.
9. Gateway maps every non-SUCCEEDED AckResult (including REJECTED/UNSUPPORTED) to `FAILED`; alert `severity` and telemetry `observed_at` are dropped; telemetry payload is protobuf text format.
10. Acknowledge allows PENDING_TRANSPORT → SUCCEEDED/FAILED, bypassing `CanTransition`; ACK_TIMEOUT is not terminal for ordering, so it blocks later commands on that device until a late ACK.
11. CreateAttempt runs SERIALIZABLE; serialization failures are not retried in-process, only via outbox backoff (a Java port that adds retry changes attempt timing).
12. The ACK deadline is reset at publication confirm (`now + (deadline - routed_at)`), not at routing.
13. Dispatcher and gateway exit 0 when they lose leadership/liveness; only startup failures exit 1 (and missing DATABASE_URL / gRPC listen failure panic with exit 2).
14. XAUTOCLAIM always starts at `0-0` and the gateway claims entries to itself after 3 s idle; PEL entries for terminal commands are retired via a GET using the dev operator Bearer token.
15. Device-sim fingerprint is SHA-256 of Go's deterministic proto encoding (generation zeroed); a Java sim reading a Go-written journal must produce identical bytes (map-key ordering in `Struct`) or it will reject replays as `command_fingerprint_conflict`. Journal `result` is numeric (1), not the enum name.
16. `"payload":null` on `lease.acquire` or `command.request` panics the Go gateway (`withDevice` assigns into a nil map). The socket closes with 1006 and stderr shows `http: panic serving`. Phase 2 Java returns `device_id is required` instead of panicking.
17. Binary WebSocket frames are accepted (`Read`'s message type is ignored). A failed re-auth keeps the previous operator, token and role. `watchCommand` keeps the Bearer token it was started with.
18. `withDevice` re-encodes with sorted keys, `float64` number spelling (`30.0` → `30`) and HTML escapes (`<`, `>`, `&`). Forwarding `ttl_seconds` `30.0` verbatim gets 400 from control-api.
19. grpc-java 1.86.0 `onNext` ignores `isReady`, and with an `onCancelHandler` set it returns normally after cancel. The Go gateway skips `/dispatched` and XACK when `Send` errors. Recovery of an unreceived command is the ACK deadline plus the retry scan, not `XAUTOCLAIM`. Go can also mark DISPATCHED a command the device never received, because `Send` only means the transport accepted it. The grpc-java buffer is not unbounded. No service code has this bug yet. See ADR-020 "Porting risks".

Java deviations (§16): sniff-first-write-vs-first-flush, undecoded-device-ids, unknown-proto-fields-reencoded, go-panic-exit-status, sigterm-exits-0, worker-throwable-exit-2, occupied-http-addr-exits-1, F28.

---

## 16. Java port: recorded deviations (phases 2 and 3)

Java behaviour that deliberately differs from the Go reference in §1-§15, accepted or recorded in phases 2 and 3, plus the harness and test-plan differences the packages list with them (inventory row `none`). §1-§15 still describe Go. The evidence (tests, measurements, approvals) is in the package docs `docs/java-port/phase2/P2-*.md` and `docs/java-port/phase3/P3-*.md`; the phase-2 verify run is in `docs/evidence/2026-11-28-phase2-verify/`, and the phase-3 verification report is `docs/java-port/phase3/verification-report.md`.
A deviation is closed when Java now matches Go; closed rows stay listed with the package that closed them. Ids are the package doc's where it has one (D-n, F28, W5, A6, R0-1, P3-2-Dn), otherwise a short name; an id used by two packages carries the package. "(inferred)" marks a § the package doc does not cite. Status: accepted (approval basis), documented (recorded without an approval reference), closed by `P2-n`, `P3-n` or `P4-n`; a row a phase-3 package closed only in part keeps the status of the part that remains and names the closed part. Rows are ordered by § (no inventory section last), then id; the phase-2 rows that were still open at the end of phase 2 (FU-3, tomcat-defaults-gateway, tomcat-defaults-dispatcher) keep their place at the end.

| id | package | inventory row | Go | Java | pinned by | status |
|---|---|---|---|---|---|---|
| proto-recursion-limit | P2-8 | §1.1, §11.1 | Go's protobuf recursion limit is 10,000 messages, so Go parses and executes deeply nested payloads. | protobuf-java's default limit is 100 nested messages (at most 32 nested Structs or 48 nested lists below the payload), and a deeper command ends the call with `CANCELLED: Failed to read message.` and is never executed or acknowledged. | none (measured: 48 lists match Go's fingerprint and ack, 49 fail) | accepted (review R0-FP-2) |
| payload-struct-conversion | P3-5 | §1.1 Command payload conversion; §5.2 Route (inferred) | `json.Unmarshal` into `map[string]any` (error ignored), then `structpb.NewStruct` (error ignored): a number that does not fit `float64` becomes null and the other keys remain, the literal `-0` is -0, any integer length decodes with `strconv`'s rules, and nesting up to 10 000 levels converts. | Before P3-5 the `JsonNode` conversion turned `1e400` and every other out-of-range number into Infinity, the integer literal `-0` into +0, emptied the whole Struct for an integer of about 310 digits or more, and overflowed the stack (ending the delivery thread) for deep nesting. `GoPayloadStruct` now parses with `strconv`'s rules (exact, Eisel-Lemire, then the 800-digit decimal) and an explicit stack. | DeliveryStructPayloadDiffTest (golden `payloadgen.txt`, 1280 rows) | closed by P3-5 |
| command-buffer-below-1-rejected | P2-5 | §1.2 step 5, §5.2 Route (buffer 16) | `DeviceConnection.Commands` is a caller-made channel and may be unbuffered (capacity 0); the gateway makes it with 16. | `new DeviceConnection(generation, commandCapacity)` throws `IllegalArgumentException("command buffer must be at least 1")` below 1; there is no rendezvous queue and the default `COMMAND_BUFFER` is 16. | RegistryTest.commandCapacityBelowOneIsRejected | documented |
| dial-error-text | P2-6 | §1.2 step 3, §3.4 control-api client error text (inferred) | Transport errors carry Go's `*url.Error` text, including the `dial tcp ...` string. | `HttpURLConnection` does not produce Go's dial string, so the dial-error text is best effort. | none | accepted (A4) |
| heartbeat-timer | P2-6 | §1.2 step 8 (inferred) | Go sends `ServerHeartbeat` from a 5 s ticker. | A local one-slot pulse sends it, first fire after 5 s, because the `GoTicker` port needs a `GoClock`. | none | documented |
| registry-lookup | P2-5 | §1.2 step 5 (inferred) | The registry map is private and has no lookup; the gateway keeps the pointer it registered. | `Registry.lookup(deviceId)` returns the current connection under the read lock, or null; only tests and jcstress read it, and the gateway keeps the pointer it registered. | none named | documented |
| remove-returns-boolean | P2-5 | §1.2 step 9 (inferred) | `Remove(id, generation)` returns nothing and deletes only when `c.Generation == generation` (`registry.go:42-48`). | `remove` returns true only when the write lock saw that generation and deleted that entry; it does not signal, and the gateway can ignore the return. | RegistryTest; RegistryGenerationStress | documented |
| replaced-created-in-constructor | P2-5 | §1.2 step 5 | `Register` allocates `c.Replaced` when the caller passed nil (`registry.go:32-34`); the gateway always passes it (`main.go:116`). | `Replaced` is a `CountDownLatch(1)` created in the `DeviceConnection` constructor, so a Java connection never has a nil signal and `register` never allocates one. | none named (RegistryTest.registerSignalsThePreviousConnectionOnce exercises the latch) | documented |
| second-signal-replaced-counter | P2-5 | §1.2 step 5 (inferred) | `Register` runs `close(old.Replaced)`, and a second close of the same channel panics. | `signalReplaced` counts the latch down on the first call and later calls only increment `replacedSignalCount`, so nothing throws and a double close is a failing jcstress outcome. | RegistryGenerationStress (forbidden id 4); RegistryTest.registerSignalsThePreviousConnectionOnce | documented |
| send-loop-choice | P2-6 | §1.2 step 8 (inferred) | Go's `select` picks at random among the ready arms. | `CTX`, `REPLACED` and `RECV` win over a queued command, and a command already inside `send` still finishes. | none | documented |
| send-loop-polling | P2-6 | §1.2 step 8 (inferred) | Go blocks in a `select`. | The send loop polls its signals, parking 5 ms between checks (2 ms before the first message), about 200 wakeups per second per idle connected device. | none | documented (residual risk; deferred to the performance phase) |
| D-5 | P2-3 | §2 | Run-time timestamps (REST bodies and slog `time`) follow the process TZ. | Run-time timestamps are always UTC; every comparison runs with `TZ=UTC` and the images set no TZ. | none in JUnit (the probes and ControlApiProcessIT run both binaries with `TZ=UTC`) | accepted (AM4) |
| D-8 | P2-3 | §2 | Whether Go sends `Connection: close` near 256 KiB unread or the 1 MiB cap depends on how much its decoder buffered (TCP delivery). | `Connection: close` may differ within 8 KiB of 256 KiB unread or the 1 MiB cap. | none (probe steps stay 40 KiB away) | documented (AM15 section 2) |
| D-8-widened | P2-3 | §2 | Go's first decoder read is what its 4096-byte bufio buffer holds after a long request head. | `seeChunkedEnd` reads up to 512 bytes past a chunked value that Go may not read, so the 256 KiB unread rule and the Expect close can differ near those sizes. | none (measured in P2-3 round 3; the raw output is not published) | documented (round-3 verification, recorded, not changed) |
| D-10 | P2-3, P3-10 | §2; §3.1, §4 (P3-10, inferred) | A malformed chunked body gets the handler's response plus close, a chunk-size line of 4095 bytes or more gets the handler's 400 `{"error":"invalid request"}` and a reset, and 346 one-byte chunks with 41-byte extensions get 201. | Tomcat answers its valve 400 page (435 bytes, `text/html;charset=utf-8`, close) and counts the 4092-byte extension limit per request with the `;`, so a 1-digit size line is one byte shorter than Go's and the 346-chunk case gets the 400 page. Since P3-10 the dispatcher and the stream-gateway use the same 4092-byte limit (`GoTomcatDefaults.MAX_EXTENSION_SIZE`): a 1-digit chunk-size line of exactly 4094 bytes gets Tomcat's 435-byte 400 page and a close where Go serves the route's reply and keeps the connection; from 4095 bytes both reject the line but Java sends the 400 page instead of the route's reply; a chunked body that ends inside the chunk-size line gets the 400 page and a close where Go sends the route's 404 with `Connection: close`. | ConnectionRuleTest.malformedChunkIsTomcats400, chunkExtensionLimitIsGos; ControlApiProcessIT.tomcatDifferencesOnTheJar; DispatcherHttpDefaultsDiffIT and GatewayHttpDefaultsDiffIT (`PIN_CHUNK_EXT_4094`, `PIN_CHUNK_EXT_4096`) | accepted (AM8; extended to the dispatcher and the gateway by P3-10) |
| D-11 | P2-3, P3-10 | §2; §3.1, §4 (P3-10, inferred) | HTTP/1.0 gets an `HTTP/1.0` status line and, without keep-alive, no `Connection` field (the connection closes). | Tomcat writes an `HTTP/1.1` status line and, without keep-alive, `Connection: close`; with `Connection: keep-alive` both answer `Connection: keep-alive` and stay open. Since P3-10 the dispatcher and the stream-gateway share this Tomcat setting (not measured there; P3-10.md). | ConnectionRuleTest.http10; ControlApiProcessIT.tomcatDifferencesOnTheJar | accepted (AM8) |
| D-12 | P2-3 | §2 | Go serves request heads up to 1 MiB + 4 KiB, then answers 431. | A request head over 65536 bytes gets Tomcat's 400 with close (measured on the jar: 65536 bytes 200, 65537 bytes 400). | ConnectionRuleTest.headerLimitIs64KiB (63 and 65 KiB); ContainerDefaultsTest; ControlApiProcessIT.headerFlood, headerFloodNegativeControl | accepted (AM11) |
| D-13 | P2-3 | §2 | An `Expect` value without the `100-continue` token gets 417 with an empty body and `Connection: close`, an empty value is served, and `100-continue, foo` gets the interim 100 and then the handler's 201 (kept). | On HTTP/1.1 a value that is not exactly `100-continue` gets Tomcat's 417 page (449 bytes, no `Connection` field, then close); on HTTP/1.0 Java answers Go's 417 itself. | ConnectionRuleTest.otherExpectationsAreTomcats417, http10ExpectationsAreGos417 | accepted (AM13 c) |
| D-16 | P2-3 | §2 | Go merges two equal `Content-Length` fields and serves the request. | Tomcat answers its 400. | ConnectionRuleTest.duplicateContentLengthIsTomcats400 | accepted (AM13 c) |
| D-17 | P2-3 | §2 | With `Transfer-Encoding` plus `Content-Length` Go serves the request and keeps the connection. | Tomcat serves the chunked body and closes (RFC 9112 §6.1). | ConnectionRuleTest.transferEncodingWithContentLengthCloses | accepted (AM13 c) |
| D-18 | P2-3 | §2 | `GET http://y/healthz` with `Host: x` is served for the target's host (200). | Tomcat 11.0.27 answers its 400 page and closes (inconsistent hosts; `allowHostHeaderMismatch` no longer exists). | ConnectionRuleTest.requestHeadRejectionsAreTomcatPages | accepted (AM13 c) |
| D-19 | P2-3 | §2 | Go answers these request heads with its own `text/plain` reply and close (e.g. `400 Bad Request: missing required Host header`, 501 `Unsupported transfer encoding`, 505 `HTTP Version Not Supported: unsupported protocol version`), with 501 for `chunked, chunked`, two chunked fields and an empty `Transfer-Encoding`, 200 for `HTTP/1.2` and `ftp://x/healthz`, and 400 for `PRI * HTTP/2.0`. | Tomcat answers its valve page (`text/html;charset=utf-8`) and closes, with the same status except 400 for the Go-501 cases, 505 for `HTTP/1.2` and 400 for `ftp://`, no byte for the HTTP/2 preface, and only the page (no status line, no fields) from a processor reused after HTTP/0.9. | ConnectionRuleTest.requestHeadRejectionsAreTomcatPages, moreRequestHeadRejections, http09GetsGosMalformedRequestReply, requestHeadsGoAndTomcatBothServe | accepted (AM13 c) |
| D-19-additions | P2-3 | §2 | Go answers `OPTIONS *` on HTTP/1.0 with `Expect: foo` with 417 and a control byte in `Expect`, an invalid percent-escape or `HTTP/1.10` with 400; P2-3.md does not state its reply to other HTTP/0.9 lines. | HTTP/0.9 lines other than `GET <target>` never reach the filter and get Tomcat's page with no status line, `OPTIONS *` on HTTP/1.0 with `Expect: foo` gets Tomcat's 200 with `Allow`, and the other three get the page (`HTTP/1.10`: Tomcat 505). | none (measured in P2-3 round 3; the raw output is not published) | documented (round-3 verification, recorded, not changed) |
| D-24 | P2-3 | §2; §3.1, §4 (AM14 d, inferred) | Go serves `Host: control_api:8080` and `Host: x:abc` (200, kept), `/%2e%2e/healthz` (404, kept), `http:/healthz` and `httpx://x/healthz` (200), and whitespace after a chunk size `2e ` (201, kept). | Tomcat rejects each before any filter with its 400 page and close, the handler never runs and nothing is stored; Java services are addressed by RFC 1123 host names. The `_` case applies to every Tomcat-based Java service (control-api, the dispatcher, the stream-gateway), see §3.1 and §4. | ConnectionRuleTest.requestHeadsGoServesAndTomcatRejects | accepted (AM14 a; AM14 d: the `_` case applies to every Tomcat-based Java service) |
| D-25 | P2-3 | §2 | Go rejects with 400 `text/plain` `400 Bad Request` and close a CRLF before the request line, a CRLF between pipelined requests, `http://u%zz@x/healthz`, and a doubled space or a tab in the request line. | Tomcat serves them (200, kept), so a POST then stores a session on Java only. | ConnectionRuleTest.requestHeadsTomcatServesAndGoRejects | accepted (AM14 a) |
| D-27 | P2-3, P3-10 | §2; §3.1, §4 (P3-10, inferred) | With a trailer value of n = 8183 bytes Go answers 201, then 400 `text/plain` for the trailer bytes and closes; from n = 8184 it runs the handler (201, stored), then sends 400 and closes. | Tomcat's default `maxTrailerSize` of 8192 bytes counts the whole section: n = 8183 is 201 and kept, and from n = 8184 Java answers its 400 page, closes and runs no handler (no session stored). Since P3-10 the dispatcher and the stream-gateway share this Tomcat setting (not measured there; P3-10.md). | ContainerDefaultsTest.connectorValues; ConnectionRuleTest.trailerSections | accepted (AM14 b) |
| D-28 | P2-3 | §2 | `textproto` unfolds obs-fold with one space, trimmed (htab-led `a`/TAB `b` gives operator_id `"a b"`, an empty first line then ` b` gives `"b"`). | Tomcat unfolds before any filter differently (`"a\tb"`, `" b"`), which also moves some internal-token, role and `Authorization: Bearer` cases between 403 and 200/201. | ConnectionRuleTest.obsFoldValuesAreTomcats, requestHeadsGoAndTomcatBothServe | accepted (AM14 a) |
| D-HTTP-1 | P2-3, P3-10 | §2; §3.1, §4 (P3-10, inferred) | The status line carries Go's reason phrase (`HTTP/1.1 400 Bad Request`, interim `HTTP/1.1 100 Continue`). | Tomcat writes no reason phrase (`HTTP/1.1 400 `, interim `HTTP/1.1 100 `), so a client that prints `resp.Status` (stream-gateway `main.go:229`) shows `500 `. Since P3-10 the dispatcher and the stream-gateway share this Tomcat setting (not measured there; P3-10.md). | java/scripts/control-api-probe (AM5 status-line rule); ControlHttpContractTest.statusLineAndConnectionPins | accepted (AM5) |
| D-HTTP-2 | P2-3 | §2 | Go sends no `Connection: close` on these 400, 500 and 503 replies and keeps the connection open. | Tomcat adds `Connection: close` to 400, 500 and 503 and closes. | java/scripts/control-api-probe (AM5 tolerance, logged to `tolerated.txt`); ControlHttpContractTest.statusLineAndConnectionPins; HungStoreReplyIT.frozenRequestFailsAndTheServiceAnswersAfterTheThaw (the 500 after a hung store call, P3-3) | accepted (AM5) |
| expect-withheld-body-close | P2-3 | §2 (inferred) | When the final response arrives before an announced Expect body, Go keeps reading until the body arrives and then closes. | Tomcat closes after the reply on its own schedule (before the body for mux replies); once the body is sent both sides have closed. | java/scripts/control-api-probe (Expect steps send the withheld body before the closed watch) | documented (AM9 comparison rule) |
| header-buffer-per-connection | P2-3 | §2 (inferred) | Go allocates only what it received for an incomplete request head (RSS per stalled connection 13.5 KiB head stall, 19.7 KiB trailer stall). | Tomcat allocates `maxHttpRequestHeaderSize` plus the read buffer per processor while a head is incomplete, about 72 KiB at 64 KiB (RSS 85.8 and 170.5 KiB on the round-4 jar). | ControlApiProcessIT.headerFlood, headerFloodNegativeControl | accepted (AM11; AM14 b) |
| case-insensitive-name-fold | P2-11, P3-4 | GoJson reader callers (inferred): §5.1 stream `command` field and `relay:presence:{device_id}` value, §6.1 outbox `payload`, §2.5 replies read by the gateway, §11.1 Load; control-api §2.1 compensates with `GoDecode.FoldHandler` (P2-3.md:65) and the §3.3 envelope uses `EnvelopeDecoder` with Go's fold | Go matches names case-insensitively with `foldName` (U+017F matches `s`) and no locale. | Phase 2: U+017F does not match `s`, and Jackson lower-cases names with the JVM locale (under `tr`, `DEVICE_ID` misses `device_id`). Since P3-4, `GoNames` reports each member name as the canonical property name (exact first, then Go's fold: ASCII, U+017F as `S`, U+212A as `K`) in all three GoJson readers, with `ACCEPT_CASE_INSENSITIVE_PROPERTIES` off and no locale; control-api's `FoldHandler` is deleted. | GoNamesTest; RestDecodeDifferentialTest (P3-4) | closed by P3-4 |
| content-type-restore-tomcat-only | P2-2 | §2.1, §3.1, §4 (inferred) | Go writes `Content-Type` verbatim, e.g. `text/plain; charset=utf-8`. | `GoMuxFilter.preserveContentType` restores the exact string through Tomcat coyote methods only, so on another container, or behind an earlier filter that buffers the body and sets the type on the raw response (Spring `ContentCachingResponseWrapper`), the container's form such as `text/plain;charset=utf-8` stays. | GoMuxFilterTest.outerResponseWrapperKeepsTheGoHeader, writerFlushAndCharsetStayOnTheGoHeader | documented (P2-2 residual risk) |
| D-9 | P2-3 | §2.1 | P2-3.md does not give Go's reply to `OPTIONS *` beyond the absence of Tomcat's `Allow`. | `OPTIONS *` carries Tomcat's `Allow`, because CoyoteAdapter answers before any filter. | none (outside the probe) | documented (AM15 section 2) |
| D-14 | P2-3 | §2.1 | `CONNECT` gets the mux's 405 `Method Not Allowed` for a known path and 404 `404 page not found` (kept) for an unknown path and for `CONNECT x:443`. | Tomcat answers its 501 page (443 bytes) and closes, because CoyoteAdapter rejects CONNECT before any filter. | ConnectionRuleTest.connectIsTomcats501 | accepted (AM13 c, d) |
| D-15 | P2-3 | §2.1 | Go routes request targets with raw non-ASCII bytes, `#`, `%00` or `..` above the root (200/404/307). | Tomcat answers its 400 page (request-line parser and URI normalization, not relaxable). | ConnectionRuleTest.unacceptableTargetsAreTomcats400 | accepted (AM13 c) |
| D-26 | P2-3 | §2.1 | For `GET http://x` the mux sees an empty path and answers 307 `Location: /` with `<a href="/">Temporary Redirect</a>.`. | Tomcat hands the filter `/`, so Java answers the mux's 404 `404 page not found` directly. | ConnectionRuleTest.absoluteFormWithoutPathIsTheRootPath | accepted (AM14 a) |
| jackson-limits | P2-11 | §2.1 Request decoding, §11.1 Load (inferred) | Go has no limit on number length, string length or member-name length. | Jackson refuses numbers over 1,048,576 characters (mapper, REST reader; 10,000 digits before P3-4) or 10,000 digits (journal), strings over 32 MiB, and names over 32 MiB (mapper, REST reader) or 50,000 bytes (journal), names counted in UTF-8 bytes for every input. | GoInputTest.longNamesFollowEachReadersLimit; RestDecodeDifferentialTest (numbers, P3-4); JournalLoadDifferentialTest (50,001-character `executed` id) | accepted (R0-2 ruling for the 32 MiB names; journal limit A12); number part for the mapper and the REST reader closed by P3-4 |
| rest-number-beyond-body-cap | P3-4 | §2.1 Request decoding (inferred) | Go's decoder has no number-length limit. | A number longer than 1 048 576 characters is refused by the core readers. No request under control-api's 1 MiB body cap can carry it (an over-cap body is 400 on both sides). On the gateway's delivery path such a number in a stream entry's payload fails the command's outer `GoJson.read`, so the entry is acked as malformed where Go delivers the command with null at that key (P3-5.md, Residual risks); only a writer other than control-api can put such an entry on the stream. | RestDecodeDifferentialTest (row `number-int-1048577`) | documented (P3-4; unreachable through control-api; the delivery case needs a foreign stream writer, P3-5) |
| tomcat-dotdot-invalid-uri | P2-2 | §2.1 Unknown path row, §3.1, §4 (inferred) | Go's mux answers a `/../` target with 307 to the cleaned path (`GET /../healthz`: `Location: /healthz`, `text/html; charset=utf-8`, the `http.Redirect` HTML body). | Tomcat 11.0.27 answers before `GoMuxFilter` with 400 `text/html;charset=utf-8` and its `Invalid URI` page (HEAD: empty body) for `/../healthz`, `/../metrics`, `/../readyz` on all three services, the `/../v1/...` control-api paths and `/../ws`. | GoMuxFilterTest.controlApiThroughTomcat, gatewayThroughTomcat, dispatcherThroughTomcat, commandIdsAreUuidTextAndDeviceIdIsNotAPathSegment | accepted (no repo client sends such paths) |
| tomcat-encoded-slash-invalid-uri | P2-2 | §2.1, §3.1, §4 (inferred) | `%2F` is not a slash to Go's mux, so `/healthz/%2F` and the `/v1/commands/%2F...` targets match no pattern: 404 `404 page not found\n`, `text/plain; charset=utf-8`, nosniff. | Tomcat answers before the filter with 400 `text/html;charset=utf-8` and its page `Invalid URI: [The encoded slash character is not allowed]` (HEAD: empty body). | GoMuxFilterTest.controlApiThroughTomcat, gatewayThroughTomcat, dispatcherThroughTomcat, commandIdsAreUuidTextAndDeviceIdIsNotAPathSegment | accepted (no repo client sends such paths) |
| type-binding-coercion | P2-11 | §2.1 session request `device.capabilities` (REST reader); §6.2 ListDevices → §2.5 Device (default mapper); numeric fields in §5.1 delivery commands and presence, §6.1 outbox payloads, §2.5 command/session replies and §11.1 journal version (strict reader) | Go rejects a blank string in an integer field and a nested array in a string slice. A null element leaves a string slice slot untouched (a fresh slot is empty); a null string map value decodes to the empty string. | A blank string becomes zero in mapper-bound command counters or presence generation, and in the journal reader's plain version field before validation; the journal's custom uint64 counter reader rejects it. Before P3-4 the REST reader flattened `[["a"]]` to `["a"]` for a string list; since P3-4 `[["a"]]`, `[{}]`, `[1]`, `[true]`, `"a"` and `{}` in `device.capabilities` are 400 as in Go, `[null]` is `[""]` and `["a",null]` is `["a",""]`. The default mapper and journal reader reject that nested input. Databind retains null string entries: `PostgresStore.listDevices` reads jsonb capabilities through `GoJson.readStringList`, which returns a null element for `[null]`, then the Device constructor's `List.copyOf` throws. The control-api request setter separately implements Go slice reuse. | P2-11.md, GoJson reader probes in phase-2 verification evidence; REST part: RestDecodeDifferentialTest, ControlHttpPostgresIT.restDecodeRowsMatchGo (P3-4) | documented (pre-existing; follow-up candidate); REST part closed by P3-4 |
| D-7 | P2-3 | §2.2 (uint64 fields: §2.5) | Go accepts the uint64 counters `session_generation`, `lease_epoch` and `device_sequence` up to 2^64-1. | A counter above `Long.MAX_VALUE` is a decode 400 `{"error":"invalid request"}` (frozen `long` models). | ControlHttpContractTest.negativeAndFractionalCountersFailDecode (sends 18446744073709551615) | documented (AM15 section 2) |
| D-20 | P2-3 | §2.2 (decoding: §2.1) | An invalid byte in a string value becomes U+FFFD (201), in a struct key it makes the key unknown (400), and in a `payload` key or string it is kept raw and echoed (201, `"payload":{"k\xff":1}`). | Phase 2: a body whose JSON value is not strict UTF-8 (invalid bytes, overlong `C0 AF`, encoded surrogates `ED A0 80`, `F4 90 80 80`) gets 400 `{"error":"invalid request"}` from `GoDecode.requireUtf8`, and nothing is stored. Since P3-4 the core readers decode as Go: one U+FFFD per ill-formed byte in a string value (201, stored), an unknown name for a struct key with an ill-formed byte (400); the `payload` case continues as `rest-raw-invalid-utf8`. | ControlHttpContractTest.invalidUtf8BecomesReplacementCharacters (was invalidUtf8BodyIsRejected), utf16BodyIsRejectedAndNothingIsStored | closed by P3-4 (FU-2; the payload case continues as `rest-raw-invalid-utf8`) |
| D-21 | P2-3 | §2.2 | Go accepts a JSON number of any length within the 1 MiB body. | Phase 2: a number over 10 000 digits got 400 (`GoJson` `StreamReadConstraints.maxNumberLength`); 10 000 digits were accepted. Since P3-4 the mapper and the REST reader accept numbers up to `GoJson.MAX_NUMBER_LENGTH` = 1 048 576 characters, the body cap, on every reader of the command payload (see `rest-number-beyond-body-cap`). | ControlHttpContractTest.jsonNameAndNumberLimits; RestDecodeDifferentialTest; CommandPathNumberLimitTest | closed by P3-4 (FU-2) |
| D-21-names | P2-3 | §2.2 | Go accepts long JSON member names within the 1 MiB body. | Before P2-11 a name over 50 000 UTF-16 code units got 400; since P2-11 raised `maxNameLength` to 32 MiB, names of 50 001 (ASCII and `é`) and 25 001 (U+1F600) characters get 201, as in Go. | ControlHttpContractTest.jsonNameAndNumberLimits | closed by P2-11 |
| D-23 | P2-3 | §2.2 | An `expires_at` offset of 24 h or more (±24:00, +23:60, -23:60, +24:60) gives 201 with an empty body in memory mode (command stored, `command.created` with a nil payload) and 500 with no rows in durable mode. | Memory mode gives 500 `internal error` (the frozen `MemoryStore` stores the command, then its outbox marshal throws, no `command.created`); durable mode matches Go. | ControlHttpMemoryTest.offsetOf24HoursIsFrozenStoreError; ControlHttpPostgresIT.offsetOf24HoursFailsTheTransaction | accepted (AM13 c) |
| rest-raw-invalid-utf8 | P3-4 | §2.2 (decoding: §2.1); §2.5 Command `payload` (inferred) | A `payload` string or key with ill-formed UTF-8 is kept raw (`json.RawMessage`): an otherwise valid request is 201 in memory mode; in durable mode it is 500 when the stored payload holds the bytes (SQLSTATE 22021) and 201 when a later, clean `payload` replaced them. | Such a request, or a repeated `payload` whose earlier value held such bytes, gets 400 `{"error":"invalid request"}`: `RawJson` holds the payload as a Java `String` (P2-11 B7-B8). | RestDecodeDifferentialTest (`RAW_ILL_FORMED_REST`); ControlHttpPostgresIT.restDecodeRowsMatchGo (`DecodeReplay.FAIL_CLOSED`); ControlHttpContractTest.invalidUtf8BecomesReplacementCharacters | accepted (AM13 c, narrowed from D-20 by P3-4) |
| terminal-command-read-outage | P7-2 | §2.4 `GET /v1/commands/{id}` | Every authorized read queries PostgreSQL, so the read fails with 500 while the database is unreachable. | With `-Dfleetrelay.control-api.terminal-cache=true`, a command in REJECTED, SUCCEEDED, FAILED, EXPIRED or CANCELLED that this process has read before is answered from memory, also while the database is unreachable. Other reads still fail with 500 and `/readyz` stays 503. With the property off (the default) the read is as in Go. | TerminalCacheIT.onlyAWarmTerminalReadSurvivesLossOfTheDatabasePath; LateAckAfterAckTimeoutIT; and their platform subclasses | option, off by default ([P7-2](phase7/P7-2.md)) |
| devices-list-ttl | P7-6 | §2.4 `GET /v1/devices` | Every authorized list read queries PostgreSQL and then Redis for each device, so the list shows the current rows and presence. | With `-Dfleetrelay.control-api.devices-ttl-ms=<ms>` above 0, a list read by this process is reused until that many milliseconds after its read began, rows and `state` together. A connect, a disconnect or a new device can be missing from the list for that time, and a list younger than the limit is also returned while PostgreSQL or Redis is down. With 0 (the default) the read is as in Go. | DevicesTtlCacheTest; DevicesTtlIT, DevicesTtlPlatformIT | option, off by default ([P7-6](phase7/P7-6.md)) |
| D-4 | P2-3 | §2.4 `GET /readyz` | While PostgreSQL is down Go fails in under 2 ms. | `/readyz` is bounded at 5 s (then 503 `{"status":"unavailable"}`) and other routes keep Hikari's 30 s wait. | ReadyTimeoutTest.blockedCheckIsBoundedAndOnlyTheWorkerIsInterrupted | accepted (AM3) |
| tomcat-encoded-backslash-invalid-uri | P2-2 | §2.4 `{id}` routes, §2.1 (inferred) | Go treats `%5C` as an ordinary `{id}` segment, so `/v1/commands/%5C`, `.../ack` and `.../dispatched` reach the route (unauthenticated: 403 `{"error":"forbidden"}`; other methods 405). | Tomcat answers before the filter with 400 `text/html;charset=utf-8` and the `Invalid URI` page. | GoMuxFilterTest.controlApiThroughTomcat, commandIdsAreUuidTextAndDeviceIdIsNotAPathSegment | accepted (no repo client sends such paths) |
| core-records-negative-uint64 | P2-7 | §2.5 (inferred) | Go's `uint64` rejects a negative `device_sequence` or `lease_epoch`. | A negative `device_sequence` or `lease_epoch` is accepted. | none | documented |
| core-records-null-elements | P2-7 | §2.5, §3.4 (inferred) | Go decodes a `null` element of `devices` and a `null` capability to zero values. | A `null` element of `devices` stays null and a `null` capability fails the `Device` constructor (frozen core records). | none | documented |
| core-records-u017f-key-fold | P2-7, P3-4 | §2.5 (inferred) | Go folds a key spelled with U+017F (e.g. `ſtatus`) onto `status`. | Phase 2: such a key was not matched in control-api bodies (frozen core records). Since P3-4 records match folded names: `{"ſtatus":"FAILED"}` reads as `status`. | GoNamesTest (P3-4) | closed by P3-4 |
| core-records-unknown-enum | P2-7 | §2.5, §8 (inferred) | Go keeps an unknown `delivery_policy` or `status` as a string. | An unknown `delivery_policy` or `status` fails the enum (frozen core). | none | documented |
| model-types-uint64-range | P2-7 | §2.5 uint64 fields (inferred) | Go decodes `device_sequence` and `lease_epoch` as `uint64`, so values above 2^63-1 decode. | Frozen core uses `long`, so a control-api body with a value above 2^63-1 fails to decode (wsframe rows `lease-minus-0800-nanos`, `command-big-numbers`). | WsEncoderGoldenTest.everyFrameMatchesGo (these 2 of 43 rows excluded) | documented |
| R0-1 | P2-11 | §2.5 Command `payload`, §3.3 envelope `payload` (inferred) | A `json.RawMessage` holding ill-formed UTF-8 (`raw-invalid-string`, `raw-invalid-object`) is accepted, and `json.Marshal` writes the raw bytes unchanged. | `RawJson.Deserializer` refuses it in every reader with `json.RawMessage holds ill-formed UTF-8, which RawJson cannot keep byte for byte`, because `RawJson` is a Java String. | GoEncodingGateTest.everyReaderAndEntryPointMatchesGo; GoInputTest.rawMessageSpanningAnIllFormedByteIsRefusedAndOnlyThen | accepted (review R0-1; amendment B7) |
| no-ws-route-in-p2-6 | P2-6 | §3.1 `GET /ws` (inferred) | Go serves `GET /ws` (coder/websocket). | P2-6 registered no `OperatorWebSocket` bean, so `/ws` got the Go-mux 404; P2-7's `ConsoleSocket` now serves it. | ConsoleProtocolIT; java/scripts/ws-diff | closed by P2-7 |
| readyz-503-until-grpc-serving | P2-6 | §3.1 `GET /readyz` (inferred) | Go creates the gRPC listener (`main.go:474-476`) before it starts HTTP (`main.go:480-497`). | Tomcat starts in `onRefresh`, before the `SmartLifecycle` beans, so `/readyz` stays 503 until `GatewayServing` (the last lifecycle phase) has started; `/healthz` stays 200. | none | documented |
| readyz-background-ctx | P2-6 | §3.1 `GET /readyz` (inferred) | Go's `/readyz` control-api call has no timeout beyond the request context. | Before P3-5, `/readyz` called Redis and control-api on `Ctx.background()`, so an abandoned `/readyz` kept its control-api GET and its thread until control-api answered. Since P3-5 the PING wait and the control-api GET are bound to the request through `CloseWatch` (shared with the dispatcher); no timeout is added. | GatewayReadyzCancelIT, GatewayReadyzRedisCancelIT (P3-5) | closed by P3-5 |
| readyz-trailing-data | P2-11 | §3.1 `GET /readyz` (inferred) | The gateway's `json.Decoder.Decode` of control-api `/readyz` accepts data after the first value, such as `{"status":"ok"}x` or `nullx`. | `ControlClient.readReady` uses `GoJson.mapper()` (`json.Unmarshal` rules), so it rejects data after the readyz object. | none | documented (pre-existing; outside P2-11) |
| sniff-first-write-vs-first-flush | P2-2 | §3.1, §4 sniffed bodies, §15.1 (inferred) | Go sniffs the buffered prefix at the first flush (at most 512 of up to 2048 buffered bytes). | `GoHttp` sniffs the first non-empty write, so a handler that writes a short prefix and later bytes that would change the detected type can disagree with Go. | none (the goldens write each body in one call) | documented (P2-2 residual risk) |
| http-503-closes-keepalive-dispatcher-gateway | P3-10 | §3.1 `GET /readyz`, §4 `/readyz` and `/metrics` (inferred) | A 503 on a keep-alive connection keeps the connection, and the next request is served. | A 503 gets `Connection: close` and the connection closes; status, `Content-Length: 12` and body equal Go's. Measured on `/readyz` of both services (dispatcher with its Redis stopped, gateway while control-api is unavailable); the dispatcher's `/metrics` 503 is not measured. Tomcat's `Http11Processor.statusDropsConnection` has no setting; the same rule as D-HTTP-2. | DispatcherHttpDefaultsDiffIT, GatewayHttpDefaultsDiffIT (`PIN_READYZ_503`) | accepted (AM5, as D-HTTP-2; P2-3 AM8 rejected a forked `Http11Processor`) |
| http-head-above-64kib-gateway | P3-10 | §3.1, §3.2 (inferred) | Go serves request heads up to 1 MiB + 4 KiB, then answers 431. | As `http-head-above-64kib-dispatcher`, on every gateway HTTP route and the WebSocket upgrade request. | GatewayHttpDefaultsDiffIT (`PIN_HEAD_65537`, `PIN_HEAD_1048576`) | accepted (AM11, the bound of D-12) |
| 1007-invalid-utf8-text | P2-7 | §3.2, §3.3 (inferred) | Go's handler answers a text frame with invalid UTF-8. | Tomcat closes such a text frame with 1007 before the handler sees it; binary frames are sanitized the Go way. | ConsoleProtocolIT.invalidUtf8TextIsClosed1007ByTomcat | documented |
| absolute-form-case-only-mismatch | P2-7 | §3.2 Origin check (inferred) | Go's 403 body quotes the request-line host. | Tomcat's host agreement check ignores ASCII case, so a target that differs from the Host header only in case is served and Java's 403 body quotes the Host header. | none | documented |
| absolute-form-host-mismatch | P2-7 | §3.2 Origin check (inferred) | Go serves `GET http://evil.test/ws` with `Host: gw.test`, using `r.Host = evil.test`. | Tomcat 11.0.27 rejects a request-line host that differs from the Host header with 400 before any servlet (rows X12, X13); a target identical to the Host header (X14) matches Go. | WsOriginTest.httpRowsMatchGo | documented |
| client-violation-1byte-close-reserved-opcode | P2-7 | §3.2 (inferred) | A 1-byte close payload and a reserved opcode get 1002 with Go's reasons. | Both get 1002 with Tomcat's reasons. | none (not in W1's scripted sessions) | documented |
| client-violation-close-1005 | P2-7 | §3.2 (inferred) | A wire close code 1005 gets 1002 with reason `received invalid close payload: invalid status code StatusNoStatusRcvd`. | It gets 1002 with an empty reason. | none (not in W1's scripted sessions) | documented |
| client-violation-empty-close | P2-7 | §3.2 (inferred) | Go echoes an empty close payload without a status code. | Tomcat echoes it as 1000. | none (not in W1's scripted sessions) | documented |
| client-violation-invalid-utf8-close-reason | P2-7 | §3.2 (inferred) | Go echoes a close reason with invalid UTF-8 as 1000 with the same bytes. | Java closes with 1002 and Tomcat's reason. | none (not in W1's scripted sessions) | documented |
| client-violation-unmasked-frame | P2-7 | §3.2 (inferred) | An unmasked client frame ends in EOF. | It ends in 1002 with Tomcat's reason. | none (not in W1's scripted sessions) | documented |
| close-ordering | P2-7 | §3.2 Writer (inferred) | Go's FIFO `writeFrameMu` makes the close frame follow the in-flight frame. | Once a close is requested no queued data frame is sent, and the close frame follows the in-flight frame. | WsBackpressureIT (mutation 'close step does not wait for the in-flight send') | accepted (design v4 §4.3, §10) |
| fragmentation | P2-7 | §3.2 Writer (inferred) | Go sends each text message as one frame. | Tomcat sends text messages over 8192 bytes as continuation frames. | java/scripts/ws-diff (compares reassembled messages) | documented |
| guarded-callbacks | P2-7 | §3.2 Read error / EOF (inferred) | A Go handler panic is recovered and the deferred `CloseNow` gives EOF with no close frame. | Every handler callback catches `Throwable`, and an unexpected fault cancels the session and aborts through the writer (EOF), so Spring's `StandardWebSocketHandlerAdapter` never sends 1011. | WsLifecycleIT.faultInARequestEndsWithEofNotSpring1011, faultInABinaryRequestEndsWithEofNotSpring1011, faultInAfterConnectionEstablished; ConsoleUnitTest.callbacksNeverThrowWhenTheSessionThrows | accepted (design v4 §4.4, §10) |
| host-header-validation | P2-7 | §3.2 (inferred) | Go accepts `Host: stream_gateway:8081` (an underscore, valid in Docker service names), runs Accept and answers 101. | Tomcat rejects some Host values that Go accepts with its HTML 400 page, `Host: stream_gateway:8081` included. | none | documented |
| lifecycle | P2-7 | §3.2 Writer, Read error (inferred) | A write error cancels the connection context, the read fails, and `CloseNow` follows. | Client close, transport error, send failure and fault cancel the session `Ctx` (in-flight control-api calls abort) and stop the writer and every watcher within 1 s. | WsLifecycleIT (clientCloseDuringAWatch, abruptDropDuringAWatch, injectedSendFailureEndsWithEofAndNoCloseFrame, inFlightGetIsAbortedOnClientClose) | accepted (design v4 §4.3, §10) |
| no-interrupts | P2-7 | §3.2 Writer (inferred) | Go's writer goroutine has no interrupt equivalent. | Nothing interrupts the writer, and its interrupt status is cleared before every send and close, because an interrupt that reaches Tomcat's blocking semaphore becomes a 1001 close. | TomcatCloseProbeIT.g7_interruptBeforeABlockingSendGives1001; WsConcurrencyIT | accepted (design v4 §4.5, §10) |
| reliable-high-water | P2-5 | §3.2 Outbound reliable queue (inferred) | `Outbound` has no high-water field, and `PushReliable` is a non-blocking channel send. | Phase 2: `reliableHighWater()` was the queue size after a successful `offer`, read before the offer lock was released, and only tests read it. Since P5-5 `Outbound` has no high-water mark either; tests observe the queue through `reliableSize()` and a capacity probe. | OutboundReliableStress; OutboundTest.copiesValuesAndKeepsOrder | closed by P5-5 |
| RSV1-reason | P2-7 | §3.2 (inferred) | Go closes an RSV1 frame with 1002 and reason `received header with unexpected rsv bits set: true:false:false`. | Tomcat closes with the same 1002 and reason `The client frame set the reserved bits to [4] for a message with opCode [1] which was not supported by this endpoint`. | WsOriginTest.rsv1FrameClosesWithGosCode | accepted (A2) |
| session-close-timeout-tick | P2-7 | §3.2 (inferred) | Go waits 5 s for the peer's close reply (`writeClose` budget). | `SESSION_CLOSE_TIMEOUT` is checked on Tomcat's background tick, so the wait can run a little past 5 s. | none | documented |
| W5-a | P2-7 | §3.2 Non-upgrade request (inferred) | Go sends no `Connection: close` on the six 400 handshake rows (version 8, version missing, key missing, `invalid!`, 15-byte key, two keys). | Tomcat adds `Connection: close` to those six 400 rows. | WsOriginTest.httpRowsMatchGo; java/scripts/ws-diff | accepted (design v4 §6.4 (a), W5 allowlist) |
| W5-b | P2-7 | §3.2 Non-upgrade request (inferred) | On the HTTP/1.0 row Go answers without `Connection: close` and with its own status-line version. | Tomcat adds `Connection: close` and writes `HTTP/1.1`. | WsOriginTest.httpRowsMatchGo; java/scripts/ws-diff | accepted (design v4 §6.4 (b), W5 allowlist) |
| W5-c | P2-7 | §3.2 (inferred) | Go writes reason phrases on status lines, e.g. `400 Bad Request`. | Tomcat writes no reason phrase on any status line, the 101 included (`HTTP/1.1 400 `). | WsOriginTest.httpRowsMatchGo; java/scripts/ws-diff | accepted (design v4 §6.4 (c), W5 allowlist) |
| W5-header-name-case | P2-7 | §3.2 (inferred) | Go writes `Sec-Websocket-Accept`. | Tomcat writes `Sec-WebSocket-Accept`; header names are compared case-insensitively. | WsOriginTest.httpRowsMatchGo | accepted (design v4 §6.4, W5 allowlist) |
| writer-and-close-budget | P2-7 | §3.2 Writer, Slow consumer close (inferred) | `c.Write(ctx)` has no send deadline, `writeClose` has a 5 s budget, and after a failed close write `c.close()` gives EOF with no close frame. | One virtual thread per session sends data frames through the async remote with no send timeout, sends the close frame within 5 s after a 1013 or 1009, and otherwise aborts without writing a byte (`BLOCKING_SEND_TIMEOUT=0`, then `close(1000)`). | TomcatCloseProbeIT.g8_faultWhileAMultiPartMessageIsInFlightWritesNoCloseFrame; WsBackpressureIT | accepted (design v4 §4, §10) |
| ws-origins-invalid-utf8 | P2-7 | §3.2 Origin check, §9 `WS_ORIGINS` (inferred) | Go's `strings.ToLower` makes one U+FFFD per invalid byte in a `WS_ORIGINS` pattern. | The JDK decodes the environment and replaces a whole malformed sequence with one U+FFFD, so such a pattern can match differently; valid UTF-8 patterns match Go. | none | documented |
| gojson-lone-surrogate | P2-7 | §3.3 Outbound (inferred) | Go's encoder writes a lone surrogate as U+FFFD. | GoJson writes a lone surrogate as `?`. | none | documented |
| controlclient-4096-cut | P2-7 | §3.4 control-api client error text (inferred) | Go gives one U+FFFD per byte when a multi-byte character is cut at the 4096-byte error-body limit. | Java gives one U+FFFD for the cut character. | none | documented |
| controlclient-connection-close | P2-7 | §3.4 control-api client (inferred) | Go uses `http.DefaultClient` and sends no `Connection: close`. | `ControlClient` sends `Connection: close` by default. With `fleetrelay.gateway.callback-keepalive=true`, dispatched and acknowledgement POSTs use a per-gateway HTTP/1.1 pool. | CallbackKeepAliveTest, CallbackLeaseTest | documented |
| controlclient-error-text | P2-7, P3-13 | §3.4 control-api client error text (inferred) | Go's decode and transport error texts are Go's spelling; an empty body gives `EOF`. | Outside the context-cancel cases they are spelled differently; an empty body reads `Post "<url>": EOF` on console calls and, since P3-13, `Get "<url>": EOF` on `getCommand`. None of this changes the retire outcome: `retireIfTerminal` reads only the status and treats every error as not terminal, as Go does. | none | documented |
| controlclient-get-resend | P2-7 | §3.4 control-api client (inferred) | Go sends a GET once and reports `EOF` when control-api closes a fresh connection before the status line. | `HttpURLConnection` resends the GET once in that case. | none | documented |
| controlclient-invalid-utf8-body | P2-7, P3-13 | §3.4 control-api client (inferred) | Go copies `Command.payload` raw (`json.RawMessage`), invalid UTF-8 included. | Invalid UTF-8 in a console body, and since P3-13 in the `getCommand` reply, becomes U+FFFD everywhere, including inside `Command.payload`. | none | documented |
| controlclient-no-redirects | P2-7 | §3.4 control-api client (inferred) | Go's `http.DefaultClient` follows 3xx redirects. | `ControlClient` does not follow 3xx redirects. | none | documented |
| controlclient-syntax-error-timing | P2-7, P3-13 | §3.4 control-api client (inferred) | Go's `json.Decoder` reports a syntax error on a held connection at once. | The value is checked once it is complete (console bodies and, since P3-13, the `getCommand` reply), so a syntax error on a held connection is reported at EOF. | none (ConsoleProtocolIT.controlApiBodiesAreDecodedLikeGosDecoder covers the matched part) | documented |
| controlclient-trimspace | P2-7 | §3.4 control-api client error text (inferred) | Go trims the error body with `strings.TrimSpace`. | The error-body `trimSpace` trims fewer runes than `strings.TrimSpace`. | none | documented |
| gojson-mapper-limits | P2-7 | §3.4 (inferred) | Go decodes keys longer than 50000 characters, numbers longer than 10000 digits and lone-surrogate escapes in keys. | The frozen GoJson mapper rejected all three, so a `command.request` payload with a 60000-character key that control-api echoes got an error frame instead of `command.status`; P2-11 later lifted the mapper's name limit to 32 MiB and decodes lone surrogates to U+FFFD, and the number limit stayed (jackson-limits) until P3-4 raised it to 1 048 576 characters, the body cap. | GoInputTest (P2-11); RestDecodeDifferentialTest, DeliveryNumberLimitTest (P3-4) | closed by P3-4 (number part; the name and surrogate parts by P2-11) |
| undecoded-device-ids | P2-7 | §3.4 `withDevice`, §15.18 (inferred) | Go writes an invalid UTF-8 byte in an undecoded string as the six-character escape `\ufffd` (withdevice row `str-invalid-utf8-device`). | The gateway's device id always comes out of the envelope decode, where the byte is already U+FFFD, so that input cannot reach `withDevice`. | WithDeviceGoldenTest.everyRowMatchesGo (the 1 unreachable row of 80) | documented |
| W1-watch-narrowing | P2-7 | §3.4 `watchCommand` (inferred; P2-7.md cites design v3 §7) | `watchCommand` pushes `command.status` frames whose intermediate timing depends on the live lifecycle. | ws-diff compares the strict watch (offline device, `QUEUE_UNTIL`, one `expires_at` per session) exactly, and for the device-sim watch compares the create and terminal frames and checks intermediate frames against Go's lifecycle order. | java/scripts/ws-diff sessions `strict-watch-1..3`, `devsim-watch` | accepted (design v3 §7; design v4 §8) |
| dispatcher-store-bounds | P3-3 | §4 `/readyz` (inferred); §9 `DATABASE_URL` (inferred) | The dispatcher's store calls end when their context ends; a login waits for `connect_timeout` or pgconn's 2 min default; `/readyz` on a hung store waits for the client. | The dispatcher has the store's call bound (35 s), the login bound min(10 s, connect_timeout) and the leader read bound; `/readyz` answers 503 after at most 35 s on a hung store; startup against a silent PostgreSQL exits 1 after about 10 s where Go exits after about 121 s. | DispatcherPostgresHalfOpenIT, DispatcherLoginTimeoutIT, DispatcherStartupSignalIT, LeadershipHalfOpenIT | documented (P3-3; FU-4) |
| http-head-above-64kib-dispatcher | P3-10 | §4 (inferred) | Go serves request heads up to 1 MiB + 4 KiB, then answers 431. | A request head over 65536 bytes (measured: 65537 bytes and 1 MiB) gets HTTP 400, `Connection: close` and Tomcat's 435-byte page; 65536 bytes is 200. Tomcat allocates the head buffer in every processor, so the limit is control-api's 64 KiB (`GoTomcatDefaults.HEADER_LIMIT`). | DispatcherHttpDefaultsDiffIT (`PIN_HEAD_65537`, `PIN_HEAD_1048576`) | accepted (AM11, the bound of D-12) |
| liveness-delete | P2-6 | §5.1 alive key (inferred) | On stop Go deletes the alive key with the Lua delete-if-equal script. | The refresh thread only cancels the root `Ctx`, and `GatewayShutdown` runs the compare-and-delete on `ContextClosedEvent`. | none | accepted (design v3 §5) |
| mapper-repeated-object-keys | P3-4 | §5.1 stream `command` field, §6.1 outbox `payload`, §11.1 Load (inferred) | Go decodes a repeated struct key into the existing value. | The mapper and the journal reader replace a repeated struct key and keep Jackson's list semantics (a `null` element stays `null`). Only a foreign writer produces such input. | RestDecodeDifferentialTest (`MAPPER_RECORDED`) | documented (P3-4; foreign writer only) |
| redis-keys-gatewayalive-javadoc | P2-6 | §5.1 alive key (inferred) | The wire command is `SET relay:gateway:{id}:alive <instance> EX 3 NX` (go-redis `SetNX` of 3 s). | The gateway sends `SET … EX 3 NX` as Go does; only the frozen `RedisKeys.gatewayAlive` javadoc still says `SET NX PX 3000`. | java/scripts/gateway-redis-diff anchor `SET <alive> <inst> EX 3 NX`; java/scripts/tests/test_gateway_redis_diff.py (VacuityTest) | accepted (A4) |
| consumer-read-backoff | P2-6 | §5.2 Read (inferred) | Go does not sleep after `XREADGROUP` errors; it logs and the loop continues. | After a non-timeout error only, Java sleeps 100 ms, doubling to at most 1 s, and resets on success. | java/scripts/gateway-redis-diff (healthy MONITOR traffic matched Go) | accepted (A4) |
| getcommand-body-limit | P3-13 | §5.2 route failure (`main.go:277-292`); the read is `g.do` (`main.go:221-235`) | `json.NewDecoder(resp.Body).Decode` reads the first value with no size cap; a terminal status then gets XACK and XDEL. | Before P3-13, `getCommand` kept the first 1 MiB and decoded that slice with `GoJson.read`, so a longer 2xx body failed and `retireIfTerminal` left the PEL entry; that read also rejected trailing data, replaced invalid UTF-8 the JDK's way and reported an empty body as `unexpected end of JSON input`. Since P3-13 it reads the first value with no size cap through the console decoder, and a terminal entry whose reply exceeds 1 MiB is retired. | ControlClientReplyTest; LargeStatusReplyRetireIT; DeliveryNumberLimitTest.commandStatusReplyKeepsEveryPayload | closed by P3-13 |
| no-lettuce-command-retry | P2-6 | §5.2 Redis client options (inferred) | go-redis defaults (`Addr` only) retry a failed command (`MaxRetries: 3`). | There is no Lettuce command retry: with `DisconnectedBehavior.REJECT_COMMANDS` Lettuce 6.8.2 cancels in-flight commands with `Connection disconnected` when a connection drops and rejects writes until it reconnects. | none | accepted (A4) |
| null-command-delivery-entry | P2-6 | §5.2 Route (inferred) | Go unmarshals a JSON `null` `command` into a zero `Command`, leaves the entry pending and still routes the rest of the batch. | Before P3-5, `GoJson.read` returned `null` and `DeliveryLoop.route` threw a `NullPointerException` that ended the current `XREADGROUP` or `XAUTOCLAIM` batch, so a `null` entry at the head of the PEL kept the entries claimed after it from being routed (needs a foreign writer). Since P3-5 a JSON `null` is a zero command, the terminal-status lookup runs for `/v1/commands/`, the entry stays pending unless that lookup is terminal, and `routeEach` routes the rest of the reply. | DeliveryNullEntryIT, DeliveryBatchIsolationTest (P3-5) | closed by P3-5 |
| redis-retry-backoff-midpoint | P2-3 | §5.2 Redis client options (inferred) | go-redis jitters its command retry backoff; once the dial-error circuit is open a 503 takes a median of about 150 ms (16 clients, refused address). | Java waits the middle of go-redis's backoff range, median about 101 ms. | none (measured in P2-3 round 5; the raw output is not published) | documented (residual risk) |
| shared-redis-connection | P2-4 | §5.2 Redis client options (inferred; P2-4.md cites A4) | The dispatcher's go-redis pool gives a call made while another connection is being dialled another pool connection. | `LettuceRedisOps` keeps one shared `StatefulRedisConnection`, so a call that arrives while another caller dials fails at once with `IllegalStateException("redis: connection is connecting")`, and the CLIENT LIST count stays at most 1. | RedisReconnectIT.restartsKeepASingleConnection, autoReconnectWithoutClosingTheOldConnectionExceedsOne (F07 negative control) | accepted (A4; F07) |
| xgroup-case-in-diff | P2-6 | §5.2 Create (inferred) | go-redis sends `create` / `mkstream`. | Lettuce sends `CREATE` / `MKSTREAM`; the gateway-redis-diff comparator folds those command words and keeps keys and the group name as sent. | java/scripts/gateway-redis-diff; java/scripts/tests/test_gateway_redis_diff.py | accepted (A3) |
| xreadgroup-xautoclaim-activate-ping | P2-6 | §5.2 Read, Reclaim (inferred) | Go's periodic `XREADGROUP` and `XAUTOCLAIM` repeat a timing-dependent number of times in go-redis option order, and there is no activation `PING`. | Counts may differ and arguments may not: `BLOCK`/`COUNT` order is folded, and the `PING` that follows `HELLO`, `CLIENT` or `SELECT` is dropped (a later `PING` stays). | java/scripts/gateway-redis-diff | accepted (A3) |
| gateway-reclaim-off-read-path | P6-5 | §5.2 Reclaim | Go's loop sends one `XAUTOCLAIM` after every `XREADGROUP` (main.go:244, 253): about every 2 s on an idle stream, and after every reply on a busy one. An entry without an `XACK` after 3 s is offered to its live session again. | The default is the same loop. With `-Dfleetrelay.gateway.reclaim-off-read-path=true` a second virtual thread claims every second, and again at once after a reply of 32 entries, on the shared connection. The loop then sends `XREADGROUP` only. The arguments of both commands are the same. An entry that a live session already holds is not offered to that session again. | ReclaimScheduleIT, ReclaimSchedulePlatformIT, GatewayThreadModelIT, GatewayThreadModelPlatformIT | option, off by default ([P6-5](phase6/P6-5.md)) |
| generation-java-long | P2-5 | §6.1 `device_sessions` (inferred; P2-5.md:72 cites §4, which is dispatcher HTTP) | `DeviceConnection.Generation` is `uint64`, and `Remove`/`Route` take a `uint64` generation. | Generation is a signed Java `long`; `device_sessions.session_generation` is `bigint CHECK >0`, so every value the check allows fits. | none | documented |
| store-pool-internals | P3-3 | §6.2 (inferred) | pgxpool has no validation timeout, uses no custom socket factory, and bounds the leadership statements with the caller's context. | Not client-visible: Hikari `validationTimeout` is 2 s (Hikari's default is 5 s); a custom `socketFactory` named in a `jdbc:` URL, the properties or the classpath defaults is wrapped and stays bounded when it returns a normal TCP socket, but a factory whose socket has its own close semantics keeps them; on a frozen TLS path the dispatcher's leadership reads outside `Ctx` (TRY_LOCK at startup, UNLOCK at shutdown) end within 4 s instead of 2 s. | StoreSocketFactoryIT; LeadershipHalfOpenIT; PgTransportFactoryTest | documented (P3-3) |
| cold-jvm-latency | P2-8 | §7 device-sim timing rows (inferred) | With `GATEWAY_GRPC_ADDR=',<gw>'` Go's first gateway contact comes 1.01 s after spawn, its first ACK takes 35-64 ms and steady-state ACKs 41-46 ms. | JVM and Spring start make the first gateway contact 2.4-5.4 s after spawn, the first ACK takes 190-590 ms and steady-state ACKs about 54 ms; later reconnect gaps match Go within 8 ms. | none (round-2 review measurement, load average about 20) | documented (residual risk) |
| dispatcher-notify-on-create | P6-3 | §7 outbox poll | A new command is found by the 250 ms outbox scan only. The dispatcher uses no LISTEN/NOTIFY. | With `-Dfleetrelay.store.notify-on-create=true`, the create transaction sends an empty notification on the channel `fleetrelay_command_created`. With `-Dfleetrelay.dispatcher.listen-notify=true`, the leading dispatcher listens on one more PostgreSQL connection outside the pool, and a notification starts one run of the same scan. The 250 ms scan stays. With both properties off (the default) nothing is sent and no connection is opened. | ListenNotifyIT, ListenNotifyPlatformIT, DispatcherThreadModelPlatformIT | option, off by default ([P6-3](phase6/P6-3.md)) |
| D-3 | P2-3 | §8 (as cited) | A client disconnect cancels the request context, so an in-flight create may roll back and a same-key retry may get 201. | A client disconnect does not cancel the store call: the create commits and a same-key retry replays with 200. | ControlHttpDisconnectTest.storeCallIsNotCancelledWhenTheClientResets; ControlHttpPostgresIT.disconnectedCreateCommits | accepted (F06) |
| D-30 | P2-3, P3-3 | §8 (as cited) | A hung store call is released when its client gives up (request context cancelled, pgx closes the connection), and startup against a silent PostgreSQL exits 1 after about 121 s. | GET /v1/devices and POST /v1/commands, the routes that also make a Redis presence lookup, run under `STORE_BOUND` = 35 s from the handler start (then 500 `{"error":"internal error"}`, or 503 `{"error":"dependency unavailable"}` during a Redis presence lookup). The other store routes (POST /v1/sessions, POST /v1/leases/acquire, GET /v1/commands/{id}, POST /v1/commands/{id}/dispatched and /ack) are bounded by the store (P4-6): their one store call fails with 500 `{"error":"internal error"}` about 35 s after it starts (plus the moment needed to close the connection and abort), the pool borrow included, so at most 35 s after the complete request body; a request body slower than 35 s on these routes now gets Go's response instead of a possible 500 (the deviation narrows). Logins use pgjdbc `loginTimeout=10` with `PgConnectExecutor`, and startup against a silent PostgreSQL exits 1 after about 13 s (phase 2). Cost of the bound (P4-7, Java only: control-api with StoreBound on every store route, at P4-6's base, against P4-6, where only GET /v1/devices and POST /v1/commands keep it, so the cost is that of the routes P4-6 unwrapped; full PostgreSQL store, P4-3's REST throughput mode with 8 clients on 1 CPU and 16 on 2 CPUs, each submitting a command and reading it back; median of five AB/BA pairs per setting; docs/evidence/2026-12-06-phase4-storebound): on 1 CPU, the lab limit, within noise: a difference below the A/A spread of 3.7 % cannot be resolved by this method (2,414 against 2,431 requests/s with and without, pair ratios 0.994-1.016, A/A spread 3.7 %); on 2 CPUs, within noise: a difference below the A/A spread of 5.3 % cannot be resolved by this method (2,553 against 2,507 requests/s with and without, pair ratios 0.936-1.020, A/A spread 5.3 %). The phase-2 figures (memory mode, 64 keep-alive loops, P2-3.md:123: about 14-20 % on 1 CPU, about 8 % on 2 CPUs) were taken with another method and are not directly comparable. Since P3-3 the store bounds every store call for both services (on the two routes that keep `STORE_BOUND`, the per-request bound still decides when a hung request gets its 500): a watchdog closes the call's TCP connection (the plain socket under TLS) and aborts it 35 s after the store call starts, for reads and writes on plain and TLS connections, and Hikari evicts it; the aborted backend gets no cancel request. Login is min(10 s, connect_timeout) and startup against a silent PostgreSQL exits 1 after about 10 s. The store's watchdog runs in both P4-7 variants, so its per-call cost is in both figures and is not separated. | ControlApiProcessIT.halfOpenPostgresRecovers, halfOpenHoleLongerThanTheBound, halfOpenReadyzDuringTheHole; StoreBoundTest; ClearedRouteStoreBoundIT; PgConnectExecutorTest; HungStoreReplyIT, StoreHalfOpenIT, StoreDeadlineTest, PgTransportFactoryTest, StoreLoginBoundTest, StoreLoginOptionsTest, StoreSocketFactoryIT, StoreShutdownTest, OpenCancelIT, DispatcherStartupSignalIT (P3-3; PgConnectExecutorTest now covers the store's login wiring) | accepted (AM16); FU-4 and F05 closed by P3-3, which retired AM17's local login executor; P4-6 removed `STORE_BOUND` from the routes the store bounds; P4-7 measured the cost |
| D-22 | P2-3 | §9 `DATABASE_URL` | Go/pgx opens the database for a keyword/value `DATABASE_URL` or a URL completed by `PGPASSWORD`/`PG*`, and for `postgres:///db` with `PGHOST`/`PGPORT` it connects to `PGHOST:PGPORT`. | Phase 2: Java exited 1 with `postgres unavailable` (`unsupported database URL scheme …` or `… no password was provided`), and for `postgres:///db` it dialled `localhost:5432`. Since P3-2, `PgUrl` resolves a keyword/value `DATABASE_URL`, a URL completed by `PGPASSWORD` or another `PG*` variable, and `postgres:///db` with `PGHOST` and `PGPORT` to the database pgx would open; `postgres:///db` with no host fails closed with `host` when a candidate socket directory exists (P3-2-D1) and dials `localhost` only when pgconn's `defaultHost` would. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection (`env-` rows); ControlApiProcessIT.keywordValueDsnWithPgPassword, DispatcherProcessIT.keywordValueDsnWithPgPassword (P3-2) | closed by P3-2 (FU-1) |
| P3-2-D1 | P3-2 | §9 `DATABASE_URL` (inferred) | pgx accepts the setting and connects as pgconn resolves it. | Setting: `host` when the host is an absolute path, including the default socket directory. Startup fails. The message is `host`. Cause: JDBC cannot dial a unix socket (`config.go:154-162`, `defaults.go:49-62`). Connecting to `localhost` would be a different server. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D2 | P3-2 | §9 `DATABASE_URL` (inferred) | pgx accepts the setting and connects as pgconn resolves it. | Setting: explicit `passfile` or `PGPASSFILE`. Startup fails. The message is `passfile` and does not contain the path. Cause: `config.go:398-408` may fill an empty password from that file. The driver cannot. Continuing would omit a password Go would have used. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D3 | P3-2 | §9 `DATABASE_URL` (inferred) | pgx accepts the setting and connects as pgconn resolves it. | Setting: the default passfile exists and the password is empty. Startup fails. The message is `passfile`. Cause: Same read as P3-2-D2 for the path `defaults.go:24` sets. A missing file does not fail: pgconn ignores a read error, and production only signals the file when it exists. | PgUrlDifferentialTest.passfileAndHomeTlsDefaultsAreInjectable | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D4 | P3-2 | §9 `DATABASE_URL` (inferred) | pgx accepts the setting and connects as pgconn resolves it. | Setting: `service` or `PGSERVICE`. Startup fails. The message is `service`. Cause: `config.go:271-277` merges the service file before the connection string. The file can set the host and the password. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D5 | P3-2 | §9 `DATABASE_URL` (inferred) | pgconn accepts the key when no service name is set. | Setting: `servicefile` or `PGSERVICEFILE`. Startup fails. The message is `servicefile`. Cause: The driver will not read the file. pgconn accepts the key when no service name is set, so this row is a rejection Go does not make. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D6 | P3-2 | §9 `DATABASE_URL` (inferred) | pgx accepts the setting and connects as pgconn resolves it. | Setting: `sslsni`. Startup fails. The message is `sslsni`. Cause: The driver property is not pgconn's SNI flag (`config.go:659-668`). | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D7 | P3-2 | §9 `DATABASE_URL` (inferred) | pgx accepts the setting and connects as pgconn resolves it. | Setting: `krbspn`. Startup fails. The message is `krbspn`. Cause: GSSAPI (`config.go:337-343`) has no JDBC equivalent. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D8 | P3-2 | §9 `DATABASE_URL` (inferred) | pgx accepts the setting and connects as pgconn resolves it. | Setting: `krbsrvname`. Startup fails. The message is `krbsrvname`. Cause: Same as P3-2-D7. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D9 | P3-2 | §9 `DATABASE_URL` (inferred) | pgx accepts the setting and connects as pgconn resolves it. | Setting: `statement_cache_capacity`. Startup fails. The message contains the key. A non-integer uses class `statement-cache-parse`. Cause: `conn.go:170-178`. No JDBC equivalent; rejected also for a value Go accepts. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D10 | P3-2 | §9 `DATABASE_URL` (inferred) | pgx accepts the setting and connects as pgconn resolves it. | Setting: `description_cache_capacity`. Startup fails. The message contains the key. A non-integer uses class `description-cache-parse`. Cause: `conn.go:180-188`. Same reason as P3-2-D9. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D11 | P3-2 | §9 `DATABASE_URL` (inferred) | pgx accepts the setting and connects as pgconn resolves it. | Setting: `default_query_exec_mode`. Startup fails. The message contains the key. An unknown token uses class `query-exec-mode`. Cause: `conn.go:190-206`. No JDBC equivalent. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D12 | P3-2 | §9 `DATABASE_URL` (inferred) | pgconn tries the hosts in order and stops at a host that refuses the password (28P01), the database (3D000) or the privilege (42501). | Setting: several hosts (a comma in the resolved `host`). Startup fails. The message names `host` and says several hosts are not supported. Cause: pgconn tries the hosts in order and stops at a host that refuses the password (28P01), the database (3D000) or the privilege (42501) (`pgconn.go:274-283`); the driver moves on to the next host and can connect to one pgx never reaches. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection; PgUrlAndSqlTest.hostRulesMatchPgxAndHostListsFailClosed | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D13 | P3-2 | §9 `DATABASE_URL` (inferred) | pgx accepts the setting and connects as pgconn resolves it. | Setting: `sslrootcert=system`. Startup fails. The message names `sslrootcert`. Cause: pgx loads Go's system certificate pool and forces `verify-full` (`config.go:682-690`); the driver's trust store is a different set of roots. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D14 | P3-2 | §9 `DATABASE_URL` (inferred) | pgx accepts the setting and connects as pgconn resolves it. | Setting: `sslcert` and `sslkey` both set outside `disable`, including the home default pair. Startup fails with class `tls`. The message names `sslcert` and `sslkey` and no path. Cause: pgconn reads a PEM key, decrypts it with `sslpassword` and loads the certificate while parsing (`config.go:770-821`); the driver reads its own key formats when the server asks for a certificate. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D15 | P3-2 | §9 `DATABASE_URL` (inferred) | pgx accepts the setting and connects as pgconn resolves it. | Setting: `target_session_attrs` `primary`, `standby` or `prefer-standby`. Startup fails. The message names `target_session_attrs`. Cause: pgx checks `pg_is_in_recovery()` for these (`config.go:912-953`); the driver's target types check `transaction_read_only`. `read-write`, `read-only` and `any` are mapped. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection; PgUrlAndSqlTest.driverPropertiesAreNotStartupParameters | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D16 | P3-2 | §9 `DATABASE_URL` (inferred) | pgx accepts an empty user, sends no user in the startup message, and the server refuses the startup, so Go does not connect either. | Setting: an empty user. Startup fails. The message names `user`. Cause: pgconn sends no user and the server refuses the startup; the driver would pick a user itself. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D17 | P3-2 | §9 `DATABASE_URL` (inferred) | pgx accepts the setting and connects as pgconn resolves it. | Setting: runtime parameter `timezone` (also from `PGTZ`), `client_encoding` or `DateStyle`, any case; an `options` value that sets one of them, or sets `application_name` while the key is unset. Startup fails. The message names the key, or `options`. Cause: The driver always sends its own `TimeZone`, `client_encoding` and `DateStyle` startup values and sets `application_name` after it connects; the server applies those over `options`. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection; PgUrlAndSqlTest.driverPropertiesAreNotStartupParameters | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D18 | P3-2 | §9 `DATABASE_URL` (inferred) | pgconn sends the runtime parameter in the startup message with its name as it is. | Setting: a runtime parameter name that is empty or contains `-`, `=`, a backslash or white space. Startup fails. The message names the parameter. Cause: The parameter travels as `-c name=value` in `options`; the server turns `-` into `_` and splits at the first `=`, while pgconn sends the name as it is. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D19 | P3-2 | §9 `DATABASE_URL` (inferred) | pgconn uses the host and the database as the connection string gives them. | Setting: a host or database the JDBC URL does not reproduce. Startup fails. The message names `host` or `database`. Cause: `PgUrl` reads its URL back with the driver's `parseURL`. A keyword host such as `a/b` would be read as host `a`. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D20 | P3-2 | §9 `DATABASE_URL` (inferred) | Go keeps the decoded bytes in its strings. | Setting: percent-escapes in the URL, outside the fragment, that decode to bytes that are not UTF-8. Startup fails with class `url`. Cause: Go keeps such bytes in its strings; a Java string cannot hold them without a replacement character, which could name a different object. | `PgUrlAndSqlTest.escapesThatAreNotUtf8FailClosedOutsideTheFragment` (P3-21; P3-2.md has no Go row, the golden is UTF-8 text) | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D21 | P3-2 | §9 `DATABASE_URL` (inferred) | pgx rejects it as an invalid keyword/value string. | Setting: a `jdbc:postgresql:` URL. Java accepts it with `stringtype=unspecified` and no `PG*` merge. The transport factory selects the SAN verifier when the JDBC mode resolves to verify-full for a physical connection. pgx rejects it as an invalid keyword/value string. Cause: A Java-only extension kept from phase 2. No FleetRelay deployment passes this form; tests use it for driver-level URLs. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection (`closed-jdbc-url`); PgUrlAndSqlTest.defaultsAndJdbcPassThrough | documented (P3-2: a Java-only extension kept from phase 2; no deployment passes this form) |
| P3-2-D22 | P3-2 | §9 `DATABASE_URL` (inferred) | pgx accepts the setting and connects as pgconn resolves it. | Setting: `sslmode` `verify-ca` or `verify-full` (also from `PGSSLMODE`, also with `sslnegotiation=direct`) with no `sslrootcert` and no home `root.crt`. Startup fails with class `sslrootcert`. The message names `sslrootcert` and the mode. Cause: pgconn sets `RootCAs` only from `sslrootcert` (`config.go:679-698`); with none, Go verifies against the system certificate pool. The driver then reads `root.crt` from the account's `.postgresql` directory and never uses a system pool or the JVM trust store. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection; PgUrlDifferentialTest.trustAnchorsAndTheDriverDefaultPairFailClosed | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D23 | P3-2 | §9 `DATABASE_URL` (inferred) | pgconn's default client pair is `postgresql.crt` with `postgresql.key`; with only `postgresql.pk8` present pgx presents no client certificate. | Setting: the driver's default client pair, `postgresql.crt` with `postgresql.pk8` in the account's `.postgresql` directory, outside `disable`. Startup fails with class `tls`. The message names `sslcert` and no path. Cause: With no `sslcert` or `sslkey` property the driver presents that pair when the server asks for a certificate; pgconn's default pair is `postgresql.crt` with `postgresql.key` (`defaults.go:26-33`), so with only the `.pk8` key pgx presents no certificate. | PgUrlDifferentialTest.trustAnchorsAndTheDriverDefaultPairFailClosed | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| P3-2-D24 | P3-2 | §9 `DATABASE_URL` (inferred) | pgconn accepts any non-negative 64-bit number of seconds. | Setting: `connect_timeout` above 2147483 seconds. Startup fails with class `connect-timeout`. The message names `connect_timeout`. Cause: pgconn accepts any non-negative 64-bit number of seconds (`config.go:863-872`). The driver multiplies `connectTimeout` by 1000 in a 32-bit `int`, so a larger value would wrap to a different timeout. | PgUrlDifferentialTest.everyRowMatchesPgxOrARecordedRejection | accepted (P3-2 contract: settings JDBC cannot express fail closed with an error that names the setting) |
| verify-full-common-name | P3-2, P4-12 | §9 `DATABASE_URL` | In `verify-full`, pgx checks the certificate’s DNS or IP subject alternative names. A matching subject common name alone cannot authenticate the server. | Each physical login selects GoHostnameVerifier from the connecting driver’s final TLS mode. The driver retains its cached defaults, and a named service supplies one snapshot per login. | GoHostnameVerifierTest (Go VerifyHostname golden), VerifyFullHostnameIT (CN-only and DNS SAN PostgreSQL certificates), PgUrlDifferentialTest, PgUrlAndSqlTest.ordinaryDsnHonorsClasspathSslMode and namedServiceUsesOneTlsPolicyPerLogin | Closed by P4-12. VerifyFullHostnameIT also covers existing and new driver instances after a classpath configuration change, and both connection paths with classpath hosts and URL ports. |
| env-bytes-fail-closed | P2-8 | §9, §12 | Go opens the raw byte path for a `DEVICE_JOURNAL_PATH` that is not valid UTF-8, and with a non-UTF-8 `DEVICE_ID` it loops on `device disconnected` because the hello cannot be marshaled. | Before the journal is opened the simulator exits 1 (`open execution journal`) when `DEVICE_JOURNAL_PATH` is not valid UTF-8 or not representable in the JVM file-name encoding, or `DEVICE_ID` is not valid UTF-8. | ProcessEnvTest.nonUtf8JournalPathFailsClosedAndTouchesNothing, nonUtf8DeviceIdFailsClosed, posixLocaleNonAsciiJournalPathFailsClosedWithoutAStackTrace | accepted (review R0-A7-1, V0-A7-1, V0-A7-2) |
| environ-fallback-fail-closed | P2-8 | §9, §12 (inferred) | Go uses the raw environment bytes. | When `/proc/self/environ` cannot be read (no `/proc`, or EACCES), a non-empty `DEVICE_JOURNAL_PATH` and a non-ASCII `DEVICE_ID` fail closed; memory mode with an ASCII id still starts. | ProcessEnvTest.unreadableEnvironFallsBackOnlyWhereNoExactBytesAreNeeded | documented |
| fat-jar-listen-addresses | P2-6 | §9 `HTTP_ADDR`, `GRPC_ADDR` (inferred) | Not a Go behaviour difference: design v3 §1 maps `HTTP_ADDR`/`GRPC_ADDR` through `GatewayEnvironmentPostProcessor`. | `JarLauncher` does not load `EnvironmentPostProcessor.imports` from `BOOT-INF`, so `main` binds the same map through an `ApplicationContextInitializer`. | none (GatewayProcessExitIT, runtime-matrix and service-image-check start the jar with `java -jar`) | documented |
| launcher-repeated-env | P2-3 | §9 parsing (inferred) | For a repeated environment variable Go keeps the first copy. | The local launcher `build/java-bin/control-api` (a `/bin/sh` script from `java/scripts/java-bin`) keeps the last copy; the jar started with `java -jar` (the image) keeps the first. | none (measured in P2-3 round 3; the raw output is not published) | documented (round-3 verification, recorded, not changed) |
| eintr-not-retried | P2-8 | §11.1 Persist (inferred; P2-8.md cites design PosixIo) | Go retries EINTR in `os.OpenFile`, `Write` and `Sync`. | `PosixIo` does not retry EINTR, and an EINTR during persist sets `failed` (fail closed). | none | accepted (design PosixIo) |
| executed-key-name-length | P2-8 | §11.1 Load | Go accepts an `executed` key of any length. | Jackson `StreamReadConstraints.maxNameLength` rejects an `executed` key longer than 50,000 UTF-8 bytes (bytes, not characters). | JournalLoadDifferentialTest (50,001 x `k`, 25,001 x U+00E9, 12,501 x U+1F600 rejected; 50,000-byte keys accepted by both) | accepted (A12) |
| ill-formed-utf8-rejected | P2-8 | §11.1 Load | Go's encoding/json accepts ill-formed UTF-8 inside a string value or member name and substitutes U+FFFD. | device-sim's byte gate (strict `CharsetDecoder` over the capped prefix) rejects the file, e.g. `C0 B2`, `ED A0 80`, `F4 90 80 80`, a stray `80` or a truncated `E2 82` in `detail`. | JournalLoadDifferentialTest FAIL_CLOSED `detail` rows; negative control m12 | accepted (A12) |
| jackson-error-text | P2-8 | §11.1 Load | Go reports `json.SyntaxError` and `json.UnmarshalTypeError` texts, and reports a syntax error anywhere in the value before other errors. | Jackson's type-mismatch text differs and Jackson reports the first error in stream order; since P2-11 a first-value syntax error or a cut-short first value carries Go's text. | JournalLoadDifferentialTest; JournalOpenEdgeTest; PosixIoTest | accepted (only accept versus reject must match) |
| journal-syntax-error-text | P2-11 | §11.1 Load (P2-8.md:72) | A syntax error inside the first value is a `json.SyntaxError` text (e.g. `invalid character 'ï' looking for beginning of value`), and a cut-short value is `unexpected EOF` (Decoder) or `unexpected end of JSON input` (`json.Unmarshal`). | Since P2-11 the gate throws `GoInput.Rejected` with Go's text, so device-sim's `invalid journal; refusing execution: ` message carries Go's text for a first-value syntax error; type-mismatch texts still differ (jackson-error-text). | GoEncodingGateTest.everyReaderAndEntryPointMatchesGo, gateQuotesEveryByteLikeGo; GoInputTest.truncatedValueUsesTheEntryPointsText | closed by P2-11 (syntax-error part only) |
| non-amd64-fails-closed | P2-8 | §11.1 Owner lock, §12 (inferred; P2-8.md cites design PosixIo) | P2-8.md records no architecture restriction for Go. | A JVM whose `os.arch` is not `amd64` and that has a non-empty `DEVICE_JOURNAL_PATH` exits 1 (`open execution journal`) before the first native call; memory-only mode runs anywhere. | none (PosixIoTest.ensureAmd64PassesOnThisHost covers only the pass case) | accepted (design PosixIo) |
| oneof-message-remerge | P2-8 | §11.1 Fingerprint | Go starts a message-typed `Value` oneof member fresh when it appears again on the wire after another member replaced it. | protobuf-java merges the reappearing member into the earlier message, so the parsed payload, its fingerprint and the ack can differ. | none | accepted (review R0-FP-1) |
| A6 | P2-8 | §11.1 Load | Go's `unquote` decodes a lone-surrogate escape (`\ud800`, reversed pairs) in a name or a string value to U+FFFD and accepts the journal. | Until P2-11 Java refused these journals as pinned fail-closed rows; since P2-11 GoJson rewrites each unpaired escape to U+FFFD and Java accepts with a re-marshal byte-equal to Go's. | JournalLoadDifferentialTest ACCEPT rows `lone low-surrogate escape in an id`, `lone high-surrogate escape in detail`, `reversed surrogate escapes in detail` | closed by P2-11 (amendments B1-B5) |
| persist-error-path-text | P2-8 | §11.1 Persist (P2-8.md row cites §11.1 Load) | Go's persist errors keep the configured target path and use the cleaned directory. | Java persist errors carry java.nio path text: for an unclean `DEVICE_JOURNAL_PATH` a doubled `/` is collapsed in the rename target and a `/./` stays in the temp name. | none | documented (P2-8 round 1, R1-S2-RENAME-PATHTEXT) |
| quote-unicode-version | P2-8 | §11.1 Load | Go 1.26.8 escapes `%q` in `json: unknown field %q` with Unicode 15.0 tables, so it escapes code points added in Unicode 15.1 or 16.0. | Java follows the JDK's Unicode 16 tables and writes such a code point raw. | none | documented (P2-8 round 1, R1-QUOTE-UNICODE) |
| unknown-proto-fields-reencoded | P2-8 | §11.1 Fingerprint, §15.15 | Go copies a command's received unknown protobuf fields verbatim into the bytes it fingerprints. | protobuf-java re-encodes unknown fields before the fingerprint (sorted by field number, canonical varint and length encodings, group contents reordered), so such a command gets a different fingerprint. | none (the golden `commands.tsv` rows carry no unknown fields) | accepted (A3) |
| close-1005-empty-close | P2-9 | §11.2 close payloads (inferred) | On an empty server close (status 1005) Go would echo an empty close payload. | JDK `sendClose` also rejects 1005, so Java would write no echo; no scenario sends an empty close. | none | documented (residual risk) |
| live-second-device-sim | P2-9 | §11.2 step 3; §9 `DEVICE_ID` | The Go probe leases and commands `vacuum-floor-3`, while device-sim's `DEVICE_ID` default is `vacuum-floor-2` and frstack starts one sim at that default. | `wsprobe-diff --live` (the harness, not the probe) starts a second Go device-sim with `DEVICE_ID=vacuum-floor-3` and waits until `GET /v1/devices` shows it `ONLINE` before it requires Java exit 0. | java/scripts/tests/test_wsprobe_diff.py test_gateway_ws_url_and_floor3_env; `wsprobe-diff --live --label p2-9-live` | accepted (P2-9 contract P3) |
| read-limit-fragment-count | P2-9 | §11.2 (inferred) | coder/websocket stops one byte past 32768 on the socket. | The read limit is counted on the fragments the JDK has delivered; a single 32769-byte frame behaves like Go, and a message split so that no fragment crosses 32768 is not exercised. | wsprobe-diff `too-big` scenario; WsProbeTest.readLimitAndFullQueueFailWithoutAnotherFrame | documented (residual risk) |
| inbound-queue-full-latency | P2-9 | §11.2 | The Go probe calls `conn.Read(ctx)` on demand. It has no 256-message application queue or corresponding overflow error. | The JDK listener records `websocket: inbound queue full` when its 256-entry queue rejects a message. `receiveText` returns queued items first and reports the stored failure once the queue is empty. Each blocking poll waits up to 50 ms or the remaining deadline. | WsProbeTest.readLimitAndFullQueueFailWithoutAnotherFrame | documented (residual risk) |
| stderr-dial-403-text | P2-9 | §11.2 "any mismatch/timeout → panic (exit 2)" | Go's stderr reads `failed to WebSocket dial: expected handshake response status code 101 but got 403`. | Java's reads `failed to WebSocket dial: Get "http://127.0.0.1:13000/ws": dial java.net.http.WebSocketHandshakeException`; both must contain `failed to WebSocket dial` and exit 2. | wsprobe-diff `dial-403` scenario (`ALLOWED_STDERR["dial-403"]`) | accepted (P2-9 contract P1) |
| stderr-one-line | P2-9 | §11.2 "any mismatch/timeout → panic (exit 2)" | Any mismatch or timeout panics, so stderr carries the `panic:` wrapper and a Go stack, exit 2. | `WsProbe.run` prints the failure message as one stderr line (no `panic:` prefix, no stack) and returns 2. | wsprobe-diff `ALLOWED_STDERR` (13 scenarios); java/scripts/tests/test_wsprobe_diff.py; WsProbeTest.unexpectedTypeAndErrorFrameExit2AfterPrintingTheFrame | accepted (P2-9 contract P1) |
| stderr-server-close-text | P2-9 | §11.2 "any mismatch/timeout → panic (exit 2)" | Go's stderr reads `panic: failed to get reader: received close frame: status = StatusGoingAway and reason = "server close"`. | Java's reads `received close frame: status = StatusGoingAway and reason = "server close"`; the close payload itself is byte-equal (`CLOSE:` + `\x03\xe9` + `server close`). | wsprobe-diff `server-close` scenario; WsProbeTest.serverCloseIsEchoedBeforeTheProbeObservesIt | accepted (P2-9 contract P1) |
| stderr-timeout-text | P2-9 | §11.2 "any mismatch/timeout → panic (exit 2)" | Go's stderr reads `panic: failed to get reader: context deadline exceeded`. | Java's reads `context deadline exceeded`, exit 2, no stdout. | wsprobe-diff `timeout` scenario; WsProbeTest.serverCloseAndDeadlineExit2WithNoStdout, deadlineIsMonotonicNanos | accepted (P2-9 contract P1) |
| stderr-too-big-text | P2-9 | §11.2 "any mismatch/timeout → panic (exit 2)" | Go's stderr contains `message too big` followed by `: read limited at 32769 bytes`, inside a panic stack. | Java's is `websocket: message too big` as one line; both must contain `message too big` and exit 2. | wsprobe-diff `ALLOWED_STDERR["too-big"]`; java/scripts/tests/test_wsprobe_diff.py test_too_big_allows_only_the_jdk_refused_1009_close | accepted (P2-9 contract P1) |
| too-big-no-close-1009 | P2-9 | §11.2 close payloads (P2-9 Amendment 1) | On an oversized message (32769 bytes) coder/websocket writes close payload `\x03\xf1` + `read limited at 32769 bytes`. | The probe calls `sendClose(1009, "read limited at 32769 bytes")`, which JDK `WebSocket.sendClose` rejects, so no close frame is written. | wsprobe-diff `too-big` scenario; java/scripts/tests/test_wsprobe_diff.py test_too_big_allows_only_the_jdk_refused_1009_close; WsProbeTest.oversizedMessageAttemptsClose1009AndStillFailsWhenSendCloseRejectsIt | accepted (P2-9 Amendment 1) |
| WSPROBE_URL | P2-9 | §11.2 "No flags/env." | Go's wsprobe has no flags or env and always dials `ws://127.0.0.1:13000/ws`. | Java wsprobe takes `WSPROBE_URL`, when non-empty, to override the dial URL (`WsProbe.resolveUrl`); unset or empty keeps the default `ws://127.0.0.1:13000/ws`. | WsProbeTest.defaultsMatchTheGoProbe; wsprobe-diff (default mode drops `WSPROBE_URL`; `--live --label p2-9-live`) | accepted (P2-9 contract scope item 2) |
| D-6 | P2-3 | §12 | Startup failures exit 1 through `os.Exit` with pgx's text in the slog `error` attribute, and a listen failure's `server stopped` error reads `listen tcp …`. | Startup failures use `Runtime.halt(1)`, and the slog `error` text is Java's, also for `server stopped`. | none (ControlApiProcessIT.listenFailuresExitOneWithServerStopped, unreachablePostgresExitsOne check the `msg` only) | documented (AM15 section 2) |
| exit-latency | P2-8 | §12 (inferred) | In Go, SIGTERM or SIGINT to process exit takes 1-17 ms. | In Java it takes about 364 ms (the JVM's exit sequence); exit code 0 and the journal are the same. | none | documented (residual risk) |
| go-panic-exit-status | P2-2 | §15.13 (inferred) | An unrecovered Go panic exits with status 2. | The P2-2 runtime template (`WorkerGroup`) maps a worker or release throwable to process status 1 after release; no wire change. The services do not inherit that mapping where Go exits 2: the dispatcher returns 2 for a missing `DATABASE_URL` (`DispatcherApplication.run`, P2-4.md:41) and for a worker throwable (worker-throwable-exit-2), and the gateway exits 2 on a gRPC listen failure (`GatewayApplication`, P2-6.md:42), so the §12 panic rows keep Go's 2. | none | documented (P2-2 exit-code table) |
| goroot-zoneinfo-fallback | P2-8 | §12 slog `time` (inferred) | A Go binary that still finds its GOROOT falls back to GOROOT `zoneinfo.zip` and logs with the zone's offset for `TZ=US/Pacific` or `EST5EDT` when the host has no such zone file. | The fallback is not modelled, so Java logs UTC then; the lab's `-trimpath` Go images also log UTC. | none | documented |
| grpc-error-text | P2-8 | §12 device-sim `device disconnected` | grpc-go status failures read `rpc error: code = Unavailable desc = ...`, and an empty target fails at the first RPC. | The `error` text is grpc-java's (`UNAVAILABLE: io exception`), and `forTarget("")` fails at channel build time (`Expected authority at index 2: //`) and is handled as an attempt error. | none (SimulatorProtocolIT.anEmptyFirstTargetIsAnAttemptErrorAndTheSecondTargetCompletesTheHello asserts only a non-empty error) | documented (no script parses these texts, §12) |
| pre-main-signal-window | P2-8 | §12 (inferred) | Go dies by SIGHUP and exits 0 on SIGINT or SIGTERM. | Before `main` runs (about 130 ms on the test host), the JVM's own handlers answer SIGHUP, SIGINT and SIGTERM with exit 129, 130 and 143. | none | documented |
| signal-inherited-sig-ign | P2-2 | §12 (A4) | `signal.NotifyContext(parent, SIGINT, SIGTERM)` installs its handler even for a signal the process inherited as ignored, so SIGINT and SIGTERM still cancel the context. | `sun.misc.Signal` leaves an inherited `SIG_IGN` in place and the handler never runs; `Handle.termIgnored()`/`intIgnored()` record it and stderr gets `GoSignal warning: inherited SIG_IGN leaves the handler unset for TERM` (or `INT`, `TERM and INT`), so Java services must not be started with INT or TERM ignored. | GoSignalHookTest.sigtermExitsZeroAfterRelease, sigintExitsZeroAfterRelease (GoSignalHookMain fails with `inherited ignore` instead of hanging) | accepted (A4) |
| signal-one-handle-per-process | P2-2 | §12 (inferred; A4) | Go fans a signal out to every `Notify` channel, so every `NotifyContext` context in the process is cancelled. | Java keeps one handler per signal, so only one `GoSignal.notifyContext` handle may be active per process; this is a documented rule with no code guard. | none | accepted (A4) |
| sigquit-thread-dump | P2-3 | §12 (inferred) | SIGQUIT makes Go dump goroutines to stderr and exit 2. | The JVM prints a thread dump to stdout and keeps running. | none | documented |
| sigterm-exits-0 | P2-6 | §12, §15.13 (inferred) | The Go gateway exits 0 on SIGTERM and SIGINT. | A process killed by the Spring shutdown hook can exit 143, so Java calls `setRegisterShutdownHook(false)`, the signal handler only cancels the root `Ctx`, and `main` exits 0. | GatewayProcessExitIT.sigtermRemovesTheAliveKey, sigintRemovesTheAliveKey; java/scripts/runtime-matrix | accepted (design v3 Key Decision 7) |
| slog-badkey-null-message | P2-8 | §12 logging (inferred) | Go's slog writes a dangling attribute key as `!BADKEY`. | `Slog` drops a dangling attribute key and logs a Java exception without a message as `null`; no current call site does either. | none | documented (residual risk) |
| worker-throwable-exit-2 | P2-4 | §12, §15.13 (inferred; P2-4.md cites A4) | The dispatch loop runs on the main goroutine: an unrecovered panic exits 2, and returned errors are logged while the loop continues. | `DispatcherApplication.run` returns 2 for any `Throwable` that `WorkerGroup.shutdown` rethrows, `Exception` included, after the workers are joined and the leadership connection is closed. | WorkerFailureTest.workerErrorReturnsTwoAfterJoin (the `Exception` path has no test) | accepted (A4) |
| device-sim-image-healthcheck | P3-19 | §13 (inferred) | The Go device-sim image has no healthcheck (`Healthcheck` null); the frozen lab assumes devices are registered when `compose up --wait` returns, which holds because the Go simulator starts within milliseconds. | The Java device-sim image has a Docker `HEALTHCHECK` that passes after the simulator's first accepted session (a readiness marker under `/tmp`, written after the device-row commit). Not a client contract: gRPC, REST, environment variable names, metrics and the journal format are unchanged; control-api, dispatcher and stream-gateway keep a null healthcheck. | ReadyFileTest (P3-19); `java/scripts/service-image-check` | accepted (P3-19 contract item 3: image-level difference recorded for this table) |
| occupied-http-addr-exits-1 | P2-6 | §15.13 (as cited); Go behaviour in §3.1; A5.5 files it under §12 | Go ignores the `srv.ListenAndServe()` error (`main.go:497`) and keeps serving gRPC without HTTP. | Spring Boot fails startup when Tomcat cannot bind, so the gateway exits 1. | GatewayProcessExitIT.occupiedHttpAddressExits1 | accepted (A5.5) |
| F28 | P2-7 | §15.16; §3.4 `lease.acquire` row | On `lease.acquire` or `command.request`, `"payload":null` panics in `withDevice` (nil map), the peer sees 1006, and stderr shows `http: panic serving`. | Java sends one `device_id is required` error frame and keeps the connection open (in ws-diff the next frame gets `subscribe first`, then the 1000 close echo). | ConsoleProtocolIT.f28NullPayloadKeepsTheSessionOpen; ws-diff session `f28`; java/scripts/tests/test_ws_diff.py (F28StepTest, F28SessionTest) | accepted (F28) |
| alert-client-classpath | P2-6 | none (harness) | Not a Go behaviour difference: the plan was `mvn -pl stream-gateway`. | `java/scripts/mvn` always uses `java/pom.xml`, so gateway-redis-diff installs `-pl stream-gateway -am` first and then runs the exec goal on stream-gateway alone. | java/scripts/gateway-redis-diff | accepted (A4) |
| d6-two-fresh-databases | P2-4 | none (test harness; P2-4.md cites A4) | No Go behaviour is involved: design v3 planned a `SELECT current_schema()` probe and two schemas on one database. | CommandBytesDifferentialIT skips the `search_path` probe and creates two fresh `frj_p24_*` databases, one for the Go run and one for the Java run. | CommandBytesDifferentialIT.goAndJavaPublishTheSameBytes | accepted (A4) |
| g1-transport | P2-6 | none (test plan) | Not a Go behaviour difference: contract G1 and design v3 G1 say in-process gRPC plus `ConnectService`. | ConnectStateMachineIT uses Spring Netty (`NettyChannelBuilder`), and `DeliveryAckOrderingIT.notReadyCancelInProcess` is the in-process row. | ConnectStateMachineIT; DeliveryAckOrderingIT.notReadyCancelInProcess | documented |
| go-helper-build-dir | P2-8 | none (test tooling; P2-8.md cites design S3) | Not a Go runtime behaviour: design S3 put the Go helper build directory at `build/p2-8-journalcheck/`. | `GoTool` builds the Go helpers in `java/device-sim/target/_go-tools/<name>`, which `go ./...` skips and `mvn clean` removes. | none | accepted (design S3) |
| grpc-netty-compile-scope | P2-6 | none (ADR-020 decision 4) | Not a Go behaviour difference: the Spring gRPC starter treats `NettyServerBuilder` as optional. | `grpc-netty` is compile scope, because without it the fat jar does not listen. | none | documented |
| step-boundary-command-status | P2-6 | none (harness) | On both sides the outbox XADD can follow `GET` `SUCCEEDED` (harness ordering). | Before `frj-step-3` the scenario waits for the `command.status` event with payload status `SUCCEEDED` and idempotency key `p2-6-diff-pause`. | java/scripts/gateway-redis-diff --label p2-6-diff | accepted (A3 per-step comparison rule) |
| step-boundary-reconnect | P2-6 | none (harness) | On both sides the outbox XADD can follow the presence `GET` (harness ordering). | gateway-redis-diff waits for `device.session.started` with `session_generation` 2 before `frj-step-4`. | java/scripts/gateway-redis-diff --label p2-6-diff | accepted (A3 per-step comparison rule) |
| three-routes-one-actor | P2-5 | none (contract invariant R4) | Go has no registry test; R4 requires that `route(d, gen)` never reaches another generation under concurrent register and remove. | RegistryGenerationStress has four actors (register gen 2, register gen 3, remove gen 1, and one actor that routes to each generation in turn), because six actors did not finish inside the quick-mode check. | RegistryGenerationStress (jcstress-check quick mode) | documented |
| FU-3 | P2-3 (follow-up 3) | §5 Redis client options, §9 REDIS_ADDR | go-redis selects the Unix network when the address starts with `/` in any of the three services. | Phase 2: control-api uses the Unix socket. Gateway (`GatewayRedis.uri`) and dispatcher (`LettuceRedisOps.HostPort.parse`) require a TCP host and port, so a socket path such as `/tmp/redis.sock` fails. Both needed the slash-prefix transport selection. Since P3-5, `GatewayRedis.uri` and `LettuceRedisOps.uri` dial a leading `/` as a unix socket with the TCP timeouts (epoll added to the gateway). | RedisPresenceTest.slashAddressIsAUnixSocket, RedisPresenceIT.unixSocketAddress and ControlApiProcessIT.unixSocketRedisAddr cover control-api; GatewayRedisUriTest, LettuceRedisUriTest, GatewayRedisUnixSocketIT, DispatcherRedisUnixSocketIT cover the gateway and the dispatcher (P3-5) | closed by P3-5 |
| tomcat-defaults-gateway | P2-3 (open question 2) | §3.1, §3.2 (inferred) | As for the dispatcher: Go's `net/http` server and mux behaviour on every gateway HTTP route and the WebSocket upgrade; slog JSON lines on stdout (`cmd/stream-gateway/main.go:462`). | The P2-7 connector customizer disables Tomcat's extra keep-alive response headers for HTTP and WebSocket upgrades. The other defaults recorded in P2-3 remain: GoMuxFilter sends HEAD 404/405 without Go's `Content-Length: 19`; its 404/405/307 replies skip Go's unread-body and `Expect` closes; Tomcat sends an early `100`; the 100-request keep-alive limit, the 8 KiB header limit, 60 s timeouts, the 8192-connection cap and the 100-field `maxHeaderCount`; targets with a double quote, `<`, `>`, `[`, `]`, `^`, a backtick, `{`, a vertical bar, `}`, `%2F`, `%5C` or a raw backslash are rejected; small replies were chunked where Go sends `Content-Length` (Go chunks only a body over 2048 bytes; the phase-2 text said identity framing, corrected by P3-10's measurement); also Boot's `/error` JSON and multipart parsing (`spring-boot-starter-webmvc`). Framework (Spring, Tomcat) log lines go to stdout in Boot's default Logback console format, next to the service's own lines; control-api moves Logback to stderr. Since P3-10 both services use control-api's connector values and connection rules (`GoTomcatDefaults`, `GoServerRules`): HEAD lengths, unread-body and `Expect` closes, the early `100`, the `Keep-Alive` fields and the 100-request cap, the 8 KiB head, the 100-field cap, the 60 s timeouts, the relaxed target characters, `%2F`, `%5C` and a raw backslash, the framing of small replies and framework lines on stdout match Go; the connection cap is -1 as in Go (not measured). Boot's `/error` JSON and multipart parsing are off. What remains is `http-head-above-64kib-gateway`, `http-503-closes-keepalive-dispatcher-gateway` and D-10. | ConsoleProtocolIT (keep-alive request to /healthz and WebSocket upgrade); P2-7.md:93; `keep-alive-headers.txt` in phase-2 verification evidence; remaining defaults from P2-3.md:180 and connector configuration; since P3-10: DispatcherHttpDefaultsDiffIT, GatewayHttpDefaultsDiffIT, GoServerRulesTest (`docs/evidence/2026-12-03-phase3-http-defaults/`) | closed by P3-10 except the rows it names |
| tomcat-defaults-dispatcher | P2-3 (open question 2) | §4 (inferred) | Go's `net/http` server and mux: no keep-alive or header-count limits beyond `MaxHeaderBytes` 1 MiB, HEAD replies carry the GET length, unread bodies and `Expect` close the connection, relaxed target characters are routed; slog JSON lines on stdout (`cmd/dispatcher/main.go:27`). | `DispatcherHttp` builds a `TomcatServletWebServerFactory` with only the address, a virtual-thread executor and a context valve, its connector customizer sets the executor and leaves the keep-alive response header and request limit at their defaults. P2-3 reports these differences: GoMuxFilter sends HEAD 404/405 without Go's `Content-Length: 19`; its 404/405/307 replies skip Go's unread-body and `Expect` closes; Tomcat sends an early `100`; `Keep-Alive` fields, the 100-request keep-alive limit, the 8 KiB header limit, 60 s timeouts, the 8192-connection cap and the 100-field `maxHeaderCount`; targets with a double quote, `<`, `>`, `[`, `]`, `^`, a backtick, `{`, a vertical bar, `}`, `%2F`, `%5C` or a raw backslash are rejected; small replies were chunked where Go sends `Content-Length` (Go chunks only a body over 2048 bytes; the phase-2 text said identity framing, corrected by P3-10's measurement), also on the async `/readyz` and `/metrics`. Boot's `/error` JSON and multipart parsing do not apply (Boot web auto-configuration is off). Framework (Spring, Tomcat) log lines also go to stdout, through `logback.xml`, next to the service's own lines; control-api moves Logback to stderr. Since P3-10 both services use control-api's connector values and connection rules (`GoTomcatDefaults`, `GoServerRules`): HEAD lengths, unread-body and `Expect` closes, the early `100`, the `Keep-Alive` fields and the 100-request cap, the 8 KiB head, the 100-field cap, the 60 s timeouts, the relaxed target characters, `%2F`, `%5C` and a raw backslash, the framing of small replies and framework lines on stdout match Go; the connection cap is -1 as in Go (not measured). What remains is `http-head-above-64kib-dispatcher`, `http-503-closes-keepalive-dispatcher-gateway` and D-10. | keep-alive response headers measured on /healthz (`keep-alive-headers.txt` in phase-2 verification evidence); other defaults inferred from P2-3.md:180 and DispatcherHttp; since P3-10: DispatcherHttpDefaultsDiffIT, GatewayHttpDefaultsDiffIT, GoServerRulesTest (`docs/evidence/2026-12-03-phase3-http-defaults/`) | closed by P3-10 except the rows it names |
| it-no-jvm-race-detector | P2-10 | §14 `tests/integration` (inferred) | `scripts/test-integration.sh` builds the services with `go build -race`, and `TestRealServicesDeliverCommandToSimulator` fails when a service log contains `WARNING: DATA RACE`. | RealServicesDeliverCommandToSimulatorIT keeps the check: `[go]` runs `go build -race` binaries (`GoRaceBinaries`, live), `[java]` runs the boot jars, where the JVM has no race detector and the check cannot fire; concurrency on the Java side is covered by the jcstress tests instead. | RealServicesDeliverCommandToSimulatorIT; negative control in docs/evidence/2026-11-28-phase2-verify | documented |
