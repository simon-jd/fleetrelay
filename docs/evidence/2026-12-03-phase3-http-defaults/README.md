# P3-10 HTTP defaults

Raw replies of the Go and Java dispatcher and stream-gateway HTTP servers to the same requests, sent over a raw socket by `DispatcherHttpDefaultsDiffIT` and `GatewayHttpDefaultsDiffIT`. Each request is one `.http` file (the bytes read from the socket for the measured reply) and one `.meta` file (`status`, `saw100`, `closed`, `follow`). `follow` is the status of a `GET /healthz` sent next on the same socket (`keepalive-*`, `unread-404-small`, `chunk-ext-4000`, `chunk-ext-4093`, `chunk-ext-4094`), the number of successful replies (`concurrent-32`), or -1. `status=-1` with an empty `.http` file means the server had already closed the socket (the 62 s idle rows, and the 101st request on the phase-2 connector). `Date` is not part of the comparison, and neither is the reason phrase of the status line (Tomcat writes none; D-HTTP-1 applies to every Tomcat-based service).

[`check.py`](check.py) recomputes [`table.tsv`](table.tsv) from these files.

## Captures

All three captures come from one run of the two ITs in this package's worktree, on java-track `4fa1b5c3498b787ea35dd0fb119a20e329914e6a` with this package's uncommitted changes. [`sources.sha256`](sources.sha256) is `<path> <SHA-256>` for every file under `java/` that the package changed or added, as they were for the run. In each IT the three processes run at the same time on separate ports (the dispatchers on separate private databases, because the Go dispatcher exits while another dispatcher holds the leadership lock), so the 62 s idle and read-timeout rows wait once.

| Side | Directory | What ran |
|---|---|---|
| Go binary | `<service>/go` | `dispatcher` or `stream-gateway` built by `GoBinaries` |
| Java, phase-2 switch | `<service>/java-phase2` | the service jar with `-Dfleetrelay.http.phase2=true -Dlogback.configurationFile=logback-phase2.xml -Dlogging.config=classpath:logback-phase2.xml` |
| Java, final | `<service>/java-final` | the service jar |

`<service>` is `dispatcher` or `gateway`. The switch makes `GoTomcatDefaults.customize` and `GoTomcatDefaults.quietErrorPage` no-ops, skips `GoServerRules`, keeps `GoMuxFilter`'s HEAD replies without a length, leaves the gateway's Boot error page, multipart resolver and Boot connector defaults in place, and selects the phase-2 log configuration (`logback-phase2.xml`; the dispatcher reads `logback.configurationFile`, the gateway `logging.config`).

The gateway's stub control-api answers `GET /readyz` with 200 for every row except `keepalive-readyz-503` and `close-readyz-503`, which run after the stub was switched to 503. The three dispatchers share a Redis container the test owns; `keepalive-readyz-503` and `close-readyz-503` run after the test stopped it and each dispatcher's `/readyz` answered 503. The idle rows and `stdout.txt` are taken before that.

`chunk-ext-4000`, `chunk-ext-4093` and `chunk-ext-4094` send a complete chunked body with one 1-byte chunk whose chunk-size line (`1;e=` and a token value) is that many bytes before the CRLF, then the next request on the same socket. 4094 bytes is the longest line Go accepts; Tomcat counts the extension from the `;` (4093 bytes) and rejects it above control-api's limit of 4092. `chunk-ext-4096` sends a chunked body that is only the first 4096 bytes of a chunk-size line, without a line end, then shuts down the client's sending side, so Go has read every byte sent when it closes (a body left partly unread makes Go reset the connection); it measures a truncated body, not the extension limit.

## Machine and versions

[`host-state-before.txt`](host-state-before.txt) and [`host-state-after.txt`](host-state-after.txt) are `java/scripts/host-state` just before and after the run: machine label `home-ubuntu`, x86_64, 32 cores, i9-13900K, kernel 7.0.0-42-generic, `openjdk version "25.0.5.1" 2026-11-17`, `go1.26.8 linux/amd64`, Maven 3.9.16, Docker 29.10.1, and the host load. Tomcat 11.0.27 (named by the phase-2 dispatcher's 400 page in `dispatcher/java-phase2/head-1048576.http`) and Spring Boot 4.0.10 (`java/pom.xml`). Phase 3 makes no performance claims; the times are single observations.

## Command

From the repository root:

```
FLEETRELAY_REQUIRE_INTEGRATION=1 java/scripts/mvn -B -pl dispatcher,stream-gateway -am clean verify -Dtest=NoSuchTest -Dit.test=DispatcherHttpDefaultsDiffIT,GatewayHttpDefaultsDiffIT -Dsurefire.failIfNoSpecifiedTests=false -Dfailsafe.failIfNoSpecifiedTests=false -Dfleetrelay.http.capture=docs/evidence/2026-12-03-phase3-http-defaults
```

[`capture-summary.txt`](capture-summary.txt) is the result lines of that run: exit 0, `DispatcherHttpDefaultsDiffIT` 2 tests, 0 failures, 0 errors, 0 skipped (68.64 s), `GatewayHttpDefaultsDiffIT` the same (65.67 s).

## Stdout

`stdout.txt` in each side directory is the process stdout. The Go processes and the final Java processes wrote no bytes. The phase-2 gateway log names the jar and the account; the published copy replaces a home directory with `~`, the account name with `<user>`, and a host name with `<host>`. The HTTP replies are not rewritten.

## Check

`python3 -B docs/evidence/2026-12-03-phase3-http-defaults/check.py` from the repository root. It requires the same request names in all three captures, checks each `.meta` status against the reply bytes, compares each final Java reply with the Go reply, and checks the kept rows on both services: `head-65537` and `head-1048576` (Go 200, Java 400 and close), `chunk-ext-4094` (Go 404, connection kept, next request 200; Java 400 and close), `chunk-ext-4096` (Go 404 and close, Java 400 and close) and `keepalive-readyz-503` (both 503 with the same body; Go keeps the connection and serves the next request, Java closes). A kept reply, with its `Date` line removed, must equal byte for byte the base64 pin in the differential test (`PIN_HEAD_65537`, `PIN_HEAD_1048576`, `PIN_CHUNK_EXT_4094`, `PIN_CHUNK_EXT_4096`, `PIN_READYZ_503`). It also requires the phase-2 capture to differ from Go on the names the negative control names and to equal Go on `chunk-ext-4094`, and `table.tsv` to equal the recomputation. Result: `items=128 matched=116 kept=10`.
