# Benchmark fixtures

Inputs of the JMH benchmarks, read by `dev.fleetrelay.benchmarks.Fixtures` as committed (UTF-8, no trailing newline in
the payload files). Paths are relative to the repository root.

## Payload shapes (measured inputs)

The gateway receives a command payload as compact JSON (control-api stores it compacted, contract inventory, Command
row), converts it to a Struct and sends it to the device, which fingerprints the command. Each shape is measured by
`StructBench` and, inside a command, by `DigestBench`. `StructBench.structToJsonReference` prints the same Structs
with protobuf's `JsonFormat`: a library reference, on no service path. `shapes.tsv` lists each shape's byte count and top-level
member count; the benchmark setup checks both.

| file | shape | source |
|---|---|---|
| `payload-small.json` | `{"fixture":"docker-lab"}`, 24 bytes | the payload the lab and the load generators send: java/perf/closedloop/closedloop.py:41 (from scripts/verify-docker-lab.py), java/loadgen/src/main/java/dev/fleetrelay/loadgen/ControlClient.java:46, java/perf/startup:671 |
| `payload-typical.json` | ten members of every JSON kind, a list of objects and a nested object, 296 bytes | written for the benchmark; no lab tool sends a payload this size |
| `payload-64k.json` | `{"items":[727 records],"pad":"x..."}`, exactly 65,536 bytes | generated for the benchmark (records of numbers, strings, booleans and a two-string list, padded to 64 KiB); control-api accepts bodies up to 1 MiB (internal/controlhttp/server.go:124) |
| `payload-nested.json` | 64 levels of `{"level":n,"child":...}` around a mixed list | generated for the benchmark |
| `payload-unicode.json` | five members, one per string row of `payload-golden.tsv` (escapes, lone and paired surrogates as escapes and raw UTF-8), each under its row id | built from the Go golden rows below |
| `payload-numbers.json` | 29 members, one per number or null row of `payload-golden.tsv` (exact and Eisel-Lemire paths, range errors, signed zeros, subnormals, halfway cases), each under its row id | built from the Go golden rows below |
| `shapes.tsv` | name, bytes, top-level members of each shape | counted from the files above |

## Reference values (setup checks)

| file | used by | source |
|---|---|---|
| `payload-golden.tsv` | `StructBench`: every row converts to Go's Struct; the unicode and numbers shapes match member by member | rows copied unchanged from java/stream-gateway/src/test/resources/go-fixtures/payloadgen.txt (Go's encoding of `structpb.NewStruct` of `json.Unmarshal`): every single-member `k` or `s` row, plus `nested` and `lone-low-key` |
| `struct-text-golden.tsv` | `StructBench`: Struct to text equals Go's text (the JSON reference row is checked by converting its output back, not against a file) | the text column copied unchanged from java/stream-gateway/src/test/resources/go-fixtures/structgen.txt; the JSON column is a payload whose Struct is that file's case (GoStructTextTest) |
| `commands.tsv` | `DigestBench`: every row's fingerprint equals Go's; row 1 is the measured command around each shape | copied unchanged from java/device-sim/src/test/resources/go-fixtures/commands.tsv (FingerprintGoldenTest) |

## Outbound items

| file | used by | source |
|---|---|---|
| `frame-command-status.json` | `OutboundBench` reliable lane item | a console push frame in the gateway's field order (`device_id`, `payload`, `schema_version`, `type`; cmd/stream-gateway/main.go:304) carrying a command row; values written for the benchmark, 552 bytes |
| `telemetry-state.txt` | `OutboundBench` telemetry lane value | the gateway's text of the simulator's telemetry fields (battery_percent and state, java/device-sim/src/main/java/dev/fleetrelay/devicesim/Simulator.java:240-242; text form, contract inventory, Telemetry row) |
