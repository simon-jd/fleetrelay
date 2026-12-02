# P3-1 Go reference runs of the phase-3 harness (2026-12-02)

These are the published attempts of the four Go reference runs that prove the phase-3 runners
(`docs/java-port/phase3/P3-1.md`). Every attempt was made on the package's final code: each run file records the code
fingerprint, the git HEAD SHA and `git status --porcelain` (the package's changes were uncommitted), and
`java/scripts/evidence-complete p3-1- docs/evidence/2026-12-02-phase3-harness` ties them to the current tree.

`check.py` recomputes every verdict from the raw files in this directory:
`python3 -B docs/evidence/2026-12-02-phase3-harness/check.py` (from the repository root).

## Machine and versions

From each attempt's `host-state.txt` (`java/scripts/host-state`, taken before the run): machine label `home-ubuntu`,
x86_64, 32 CPUs (13th Gen Intel Core i9-13900K), 123 GiB memory, kernel 7.0.0-42-generic, a shared host whose other
containers are listed as anonymous neighbours. Docker 29.10.1, Docker Compose 5.3.1, OpenJDK 25.0.5.1, Go 1.26.8,
Maven 3.9.16, Python 3.14.4. git HEAD `3f056013b3ee8738725d5eb78d2904d363e72664` with this package's changes
uncommitted (`git status --porcelain` is in each run file); code fingerprint
`02f9a03415d8254e…` (the full value is in each run file) for all four counted attempts.

## Commands

The counted attempts were made in the package's worktree with the default ledger, in this order:

```
java/scripts/lab-run --label p3-1-lab-go-3 --image-set go --build
java/scripts/lab-failover --label p3-1-failover-go-3 --gateway-a go --gateway-b go --rest go --build
java/scripts/console-e2e --label p3-1-e2e-go-3 --image-set go --build
java/scripts/go-bin --race
java/scripts/runtime-matrix --java none --race --label p3-1-race-3
```

Each attempt directory was then copied here with `java/scripts/lab-run publish --from build/<runner>/<label>
--to docs/evidence/2026-12-02-phase3-harness/<runner>/<label>`: no symbolic link, executable or jar is copied (each is
listed in the copy's run file under `published.skipped`, with its size and SHA-256), the repository root is written
`<repo>` and other home directories `~`, and the attempt's ledger lines are in `ledger.jsonl`.

## Results

| Runner | Attempt | What passed | Raw files |
|---|---|---|---|
| lab-run | `lab-run/p3-1-lab-go-3` | all eight lab scenarios `passed`; the backup inventories cover the seven tables and are equal; the runtime image ids equal the four rebuilt `fleetrelay-lab-*` images; provenance checked on 14 containers, no mismatch; no resource left | `raw/reliability.json`, `run.json` (`images`, `provenance`, `cleanup`), `lab.log`, `image-build/` |
| lab-failover | `lab-failover/p3-1-failover-go-3` | 45 submissions, all accepted and `SUCCEEDED`; gateway-a (lab-device-1's gateway) SIGKILLed after 20 accepted; all four devices were on it and had new sessions on gateway-b within the move phase; 5 commands crossed: 1 of kind 1 (submission 19, for lab-device-4: accepted before the kill, routed to gateway-a about 3 ms before it and routed again to gateway-b after the 3 s ACK deadline) and 4 of kind 2 (accepted after the kill, before their device moved, each attempted on gateway-a and then gateway-b); every command id is in its device's `executed` map and each device's `simulated_effects` grew by exactly its number of executed commands; provenance checked on 14 containers | `submissions.json`, `sessions-*.json`, `journals-*.json`, `decision-input.json`, `run.json` (`kill`, `move`, `decision`) |
| console-e2e | `console-e2e/p3-1-e2e-go-3` | `GET /` 200 and byte-equal to the built `index.html`; its script and stylesheet 200; `/healthz` 200; vacuum-floor-1..3 ONLINE through `/api/v1/devices`; the Go probe and the Java probe both printed `ws_terminal_status=SUCCEEDED` and exited 0; provenance checked on the seven application containers and the console | `checks.json`, `index.served.html`, `index.built.html`, `probe-go.log`, `probe-java.log`, `run.json` |
| runtime-matrix | `runtime-matrix/p3-1-race-3` | the Go real-services integration test passed with the four race-built services from `build/go-bin-race` (`go_build.race` true; the Go test fails on any `WARNING: DATA RACE` in a service log) | `go-test.log`, `result.json` (`go_bin_dir`, `go_build`, `published.skipped` lists the four `bin/` links into `build/go-bin-race`) |

Phase 3 makes no performance claims; the recovery times inside `raw/reliability.json` are single observations.

## Attempts

| Runner | Label | Start (UTC) | Verdict | Cause |
|---|---|---|---|---|
| lab-run | p3-1-lab-go-3 | 2026-12-02T14:23:31.339578Z | passed | |
| lab-failover | p3-1-failover-go-3 | 2026-12-02T14:25:05.838709Z | passed | |
| console-e2e | p3-1-e2e-go-3 | 2026-12-02T14:26:22.273739Z | passed | |
| runtime-matrix | p3-1-race-3 | 2026-12-02T14:27:32.850408Z | passed | |

Every attempt with the prefix `p3-1-` is listed here or under "Superseded attempts"; there were no failed or
interrupted attempts. (Debugging
runs before the final code used other labels, output directories outside `build/<runner>/` and a scratch ledger.)

## Superseded attempts

Two earlier sets of the same four attempts were made with the same commands, all passed, and were published here
first. The `-1` set ran on the package's code over java-track `afb5619` (fingerprint `fedcd85ce7a4c21a…`); java-track
then advanced (`68f62bc` and `0c5a5a3` changed files the fingerprint covers, none of this package's files), the package
was fast-forwarded onto it, and the runs were repeated as the `-2` set (fingerprint `a06c0e025cd448ea…`). java-track
advanced again (`3f05601` changed stream-gateway files, none of this package's files), the package was fast-forwarded
once more, and the runs were repeated as the counted attempts above. The copies under `superseded/` do not count for
the verdict.

| Runner | Label | Start (UTC) | Verdict | Reason |
|---|---|---|---|---|
| lab-run | p3-1-lab-go-1 | 2026-12-02T05:16:21.454483Z | passed | made before a code change (java-track advanced) |
| lab-failover | p3-1-failover-go-1 | 2026-12-02T05:18:03.837298Z | passed | made before a code change (java-track advanced) |
| console-e2e | p3-1-e2e-go-1 | 2026-12-02T05:19:25.331260Z | passed | made before a code change (java-track advanced) |
| runtime-matrix | p3-1-race-1 | 2026-12-02T05:20:37.207795Z | passed | made before a code change (java-track advanced) |
| lab-run | p3-1-lab-go-2 | 2026-12-02T13:12:15.907364Z | passed | made before a code change (java-track advanced) |
| lab-failover | p3-1-failover-go-2 | 2026-12-02T13:14:23.910024Z | passed | made before a code change (java-track advanced) |
| console-e2e | p3-1-e2e-go-2 | 2026-12-02T13:15:42.736476Z | passed | made before a code change (java-track advanced) |
| runtime-matrix | p3-1-race-2 | 2026-12-02T13:17:12.380878Z | passed | made before a code change (java-track advanced) |

## What these runs do not show

- They run the Go images only. The Java images, the cross matrix, mixed gateways and the console against Java are
  P3-6, P3-7 and P3-8.
- The lab run runs each of the lab's eight scenarios once; the failover run kills one gateway once.
- The race run executes the Go real-services integration test once with race-instrumented services; a data race on a
  path that test does not reach is not seen.
