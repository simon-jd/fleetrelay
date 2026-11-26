# FleetRelay external contract inventory (Go reference, for the Java port)

Status: phase 0.4 inventory. Source of truth is the Go code on branch `java-track`; every row cites `file:line`.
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

Command payload conversion (gateway main.go:273-276): `json.Unmarshal(c.Payload, &map)` (errors ignored → empty map; non-object payload → empty Struct), `structpb.NewStruct` (error ignored → nil payload). Numbers become doubles. `expires_at = timestamppb.New(command.expires_at)`.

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
| Unknown path / wrong method | Go mux defaults: `404 page not found\n` (text/plain); method mismatch `405 Method Not Allowed\n` with `Allow` header. `GET` patterns also answer `HEAD`. Paths with `//` get a 301 to the cleaned path | Go stdlib |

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

---

## 4. dispatcher HTTP (`cmd/dispatcher/main.go:107-119`, `outbox.go:90-107`; listen `METRICS_ADDR` default `:8082`)

| Path | Response |
|---|---|
| `GET /healthz` | 200 `{"status":"ok"}` (no newline, sniffed `text/plain; charset=utf-8`) |
| `GET /readyz` | 200 `{"status":"ok"}` if PG ping and Redis PING succeed; else 503 `unavailable\n` (`http.Error`) |
| `GET /metrics` | 1 s timeout on `OutboxStats`. Success: 200, `Content-Type: text/plain; version=0.0.4; charset=utf-8`, exact body in §10. Failure: 503 `outbox metrics unavailable\n` and **no samples** (fail closed) |

HTTP server failure cancels the dispatcher (main.go:74-79). Shutdown timeout 3 s (81).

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

---

## 9. Environment variables

Parsing: all services use `env(k, default)` = value if non-empty else default (empty string == unset). No trimming or validation unless stated.

| Variable | Service | Default | Parsing / missing / invalid | Source |
|---|---|---|---|---|
| DATABASE_URL | control-api | (none) | unset → **in-memory store** (warn `using in-memory store; state is not durable`), presence always true if REDIS_ADDR unset; set but unreachable → exit 1 | control-api main.go:26-37 |
| DATABASE_URL | dispatcher | (none) | unset → `panic("DATABASE_URL is required")` (exit 2, stack trace); unreachable → exit 1 | dispatcher main.go:30-34, 219-225 |
| REDIS_ADDR | control-api | (none) | unset + DATABASE_URL set → exit 1 (`REDIS_ADDR is required with durable mode to enforce REQUIRE_ONLINE`); unreachable at start is not checked (readyz fails) | main.go:38-68 |
| REDIS_ADDR | gateway, dispatcher | `redis:6379` | not checked at start for dispatcher; gateway SetNX failure → exit 1 | gateway 465; dispatcher 71 |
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

---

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
