# P3-8 console end-to-end runs against the Go and the Java services (2026-12-03)

These are the published attempts of the two console e2e runs of `docs/java-port/phase3/P3-8.md`: the Go image set
first, as the reference, then the Java image set, on the same harness (`java/scripts/console-e2e`), the same console
image source (`web/`) and the same tree. Every attempt was made on the package's final code: each run file records the
code fingerprint, the git HEAD SHA and `git status --porcelain`, and
`java/scripts/evidence-complete p3-8- docs/evidence/2026-12-03-phase3-console-e2e` ties them to the current tree.

`check.py` recomputes every verdict from the raw files in this directory:
`python3 -B docs/evidence/2026-12-03-phase3-console-e2e/check.py` (from the repository root).

## Machine and versions

From each attempt's `host-state.txt` (`java/scripts/host-state`, taken before the run): machine label `home-ubuntu`,
x86_64, 32 CPUs (13th Gen Intel Core i9-13900K), 123 GiB memory, kernel 7.0.0-42-generic, a shared host whose other
containers are listed as anonymous neighbours; load averages 4.87, 5.83, 5.36 (p3-8-go-1) and 4.52, 5.55, 5.30 (p3-8-java-1). Docker 29.10.1, Docker Compose 5.3.1,
OpenJDK 25.0.5.1, Go 1.26.8, Maven 3.9.16, Python 3.14.4; console toolchain node v20.20.2, npm 11.21.1
(`web-check.log`). git HEAD `af5609370109f24ced88f4f64bcc78855397e9c7` with one untracked file, `docs/java-port/phase3/P3-8.md` (this package's document; `docs/` is outside the code fingerprint); code fingerprint `4dec8c48ea2e976f7bc2af753e143b2638e50415a62e0980851ac09a503b138c` for every counted attempt.

## Commands

In the package's worktree, with the default attempt ledger, in this order:

```
java/scripts/web-check > build/<log> 2>&1    # copied here afterwards as web-check.log
java/scripts/console-e2e --label p3-8-go-1 --image-set go --build --lock-timeout 14400
java/scripts/console-e2e --label p3-8-java-1 --image-set java --build --lock-timeout 14400
```

The web-check log was written under the worktree's ignored `build/` directory and copied here as `web-check.log`,
with the repository root written `<repo>`. `--lock-timeout 14400` only lets `console-e2e` wait longer for the shared
host lock (other packages' lab runs were queued on it); it changes nothing in the run.

`--build` rebuilds, inside Docker from the current files, every service image of the set
(`scripts/build-docker-lab.py --only <service> --image-set <set>`: control-api, stream-gateway, dispatcher and
device-sim) and the console image from `web/Dockerfile`; each run file lists the build commands, exit codes, logs and
image ids under `image_builds`. Before starting anything the runner builds the Java probe's jar
(`java/scripts/mvn -B -q -DskipTests package -pl wsprobe -am`, `jar-build.log`, SHA-256 under `jars`) and the Go
probe (`java/scripts/go-bin`, SHA-256 under `go_probe`). Each attempt directory was copied here with
`java/scripts/lab-run publish --from build/console-e2e/<label> --to docs/evidence/2026-12-03-phase3-console-e2e/console-e2e/<label>`:
no symbolic link, executable or jar is copied, the repository root is written `<repo>` and other home directories
`~`, and the attempt's ledger lines are in `ledger.jsonl`.

## What each run checks

Through the console's nginx at 127.0.0.1:13000 (`web/nginx.conf`: `/api/` and `/healthz` go to control-api, `/ws`
to gateway-a):

- `GET /` is 200 and byte-equal to the `index.html` inside the console image (`index.served.html`,
  `index.built.html`), and every script and stylesheet it references is 200 with a non-empty body (`check.py` also
  shows that each is the file and not nginx's single-page fallback, which answers a missing `/assets/*` path with
  200 and the index: no asset has the index's size, and the access log records the runner's request of that path
  with the same number of body bytes);
- `GET /healthz` is 200;
- `GET /api/v1/devices` with the compose viewer token is 200 and lists vacuum-floor-1, vacuum-floor-2 and
  vacuum-floor-3 as `ONLINE`;
- the Go probe (`tests/e2e/wsprobe`) and the Java probe (`java/wsprobe`) each authenticate, subscribe, acquire a lease
  on vacuum-floor-3, request a `PAUSE_TASK` command, and exit 0 after printing `ws_terminal_status=SUCCEEDED`;
- the web container's access log (`compose.log`) shows the runner's REST requests and one `GET /ws` upgrade (101)
  from each probe, so both probes went through nginx;
- provenance: every application container (control-api, gateway-a, gateway-b, dispatcher, the three device-sim
  services) and the console ran the image id recorded for it, and the tags still resolved to those ids at topology
  start and before cleanup (`run.json` `provenance`).

## Results

| Run | Image set | Attempts | Verdict |
|---|---|---|---|
| go | Go services (`fleetrelay-lab-*`), console `fleetrelay-lab-web` | 1 (`p3-8-go-1`) | passed |
| java | Java services (`fleetrelay-java-*`, with `deploy/compose/docker-compose.java.yml`), console `fleetrelay-lab-web` | 1 (`p3-8-java-1`) | passed |

Both runs passed on their first attempt, so no attempt needed a host-interference signature. Against the Java
services every check above passed as it did against the Go services.

Phase 3 makes no performance claims; the timings in the logs are single observations.

## WebSocket message sequences

| Label | Probe | Messages received, in order |
|---|---|---|
| p3-8-go-1 | go | authenticated, snapshot, lease.changed, command.status, command.status |
| p3-8-go-1 | java | authenticated, snapshot, lease.changed, command.status, command.status |
| p3-8-java-1 | go | authenticated, snapshot, lease.changed, command.status, command.status |
| p3-8-java-1 | java | authenticated, snapshot, lease.changed, command.status, command.status |

The four sequences are the same: both probes received the same message types in the same order from the Go and from
the Java services. In every log the two `command.status` messages carry `PENDING_TRANSPORT` and then `SUCCEEDED`.
`check.py` compares each probe of the Java run with the same probe of the Go run, message by message: the type,
whether a device is given, and the payload shape (field names at every level, each value's JSON type, and the
values of `status`, `state` and `role`; ids and times differ from run to run and are not compared).

## Images

| Label | Service | Image | Id |
|---|---|---|---|
| p3-8-go-1 | control-api | `fleetrelay-lab-control-api:candidate` | `sha256:6fa8f7e352a97ed285c2da077807075baa26cfed2d54b4e314fab0744ae5ff31` |
| p3-8-go-1 | device-sim | `fleetrelay-lab-device-sim:candidate` | `sha256:f8f5002511377f762ff2469e282cc4c4209b2dcfd137249d2b0a8f1fdf58da83` |
| p3-8-go-1 | device-sim-floor-2 | `fleetrelay-lab-device-sim:candidate` | `sha256:f8f5002511377f762ff2469e282cc4c4209b2dcfd137249d2b0a8f1fdf58da83` |
| p3-8-go-1 | device-sim-floor-3 | `fleetrelay-lab-device-sim:candidate` | `sha256:f8f5002511377f762ff2469e282cc4c4209b2dcfd137249d2b0a8f1fdf58da83` |
| p3-8-go-1 | dispatcher | `fleetrelay-lab-dispatcher:candidate` | `sha256:ce7d65eb56f92c501fc8dc7686f183f5eb36ca1a29e5eda593ecaaf4ae2f9709` |
| p3-8-go-1 | gateway-a | `fleetrelay-lab-stream-gateway:candidate` | `sha256:184121bcefa434af2d3f469abd2a5c8bb969e43176fcb57cfd5b927a6cfe4fab` |
| p3-8-go-1 | gateway-b | `fleetrelay-lab-stream-gateway:candidate` | `sha256:184121bcefa434af2d3f469abd2a5c8bb969e43176fcb57cfd5b927a6cfe4fab` |
| p3-8-go-1 | web | `fleetrelay-lab-web:candidate` | `sha256:e95431e47237afd2222c48f0904b1422bdd8a4ac6e566da980eeadbbdb0b7b66` |
| p3-8-java-1 | control-api | `fleetrelay-java-control-api:candidate` | `sha256:7192f2b1709801c8cf1b8492f71b6fcf18032b8e27d34f09a9b459025e184645` |
| p3-8-java-1 | device-sim | `fleetrelay-java-device-sim:candidate` | `sha256:71ae859323908d25a70a5c280921f50e123f1bb8b262745261dd815e046fc8a8` |
| p3-8-java-1 | device-sim-floor-2 | `fleetrelay-java-device-sim:candidate` | `sha256:71ae859323908d25a70a5c280921f50e123f1bb8b262745261dd815e046fc8a8` |
| p3-8-java-1 | device-sim-floor-3 | `fleetrelay-java-device-sim:candidate` | `sha256:71ae859323908d25a70a5c280921f50e123f1bb8b262745261dd815e046fc8a8` |
| p3-8-java-1 | dispatcher | `fleetrelay-java-dispatcher:candidate` | `sha256:9633240cd559ae7f88cf5ce84feac5de6b2737db5992ab808ea59c0309420757` |
| p3-8-java-1 | gateway-a | `fleetrelay-java-stream-gateway:candidate` | `sha256:a3826d43b1e4cf57d7b9e851d4e48d3e484682fe033ae0d609b332f2288ef6b2` |
| p3-8-java-1 | gateway-b | `fleetrelay-java-stream-gateway:candidate` | `sha256:a3826d43b1e4cf57d7b9e851d4e48d3e484682fe033ae0d609b332f2288ef6b2` |
| p3-8-java-1 | web | `fleetrelay-lab-web:candidate` | `sha256:9c69f0aad53f6af89086992d8578ea5752231bdb61f5cda4990f8a47d352a8f9` |

## Attempts

| Runner | Label | Start (UTC) | Verdict | Cause |
|---|---|---|---|---|
| console-e2e | p3-8-go-1 | 2026-12-03T16:58:11.814609Z | passed |  |
| console-e2e | p3-8-java-1 | 2026-12-03T16:59:20.641672Z | passed |  |

Every attempt with the prefix `p3-8-` is listed here or under "Superseded attempts". (Debugging runs before the final
code used other labels, output directories outside `build/<runner>/` and a scratch ledger.)

## Superseded attempts

None: the two attempts above are the only `p3-8-` attempts in the ledger.

| Runner | Label | Start (UTC) | Verdict | Reason |
|---|---|---|---|---|

## What these runs do not show

- No browser renders the console: the console is checked through its HTTP and WebSocket contract (static files,
  REST through `/api/`, the browser WebSocket protocol through `/ws`), not through its React views.
- Each probe makes one authenticate-to-`SUCCEEDED` pass on one device. Reconnects, lease conflicts, failed commands
  and gateway failover are not exercised here; the Docker lab with Java images and the Go/Java cross matrix (P3-6) and
  the mixed-gateway failover runs (P3-7) cover them.
- `/ws` reaches gateway-a only (`web/nginx.conf`); gateway-b is running but not on the console's path.
