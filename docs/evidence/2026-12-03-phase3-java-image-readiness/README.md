# P3-19 Java image readiness: lab proof runs, empty-cache build, negative controls

Raw output for package P3-19 (docs/java-port/phase3/P3-19.md). All runs here are debugging runs with labels starting
`fx19-`; none is a counted phase-3 attempt. Check: from the repository root, `python3 -B docs/evidence/2026-12-03-phase3-java-image-readiness/check.py`
(add `--current` to also compare the code fingerprint with the working tree).

## Tree and host

- Tree: java-track `1d55d532723c65857a51db72aee09943068d5230` plus the package's uncommitted changes (Dockerfile, device-sim, the two runners,
  tests, this directory and the package doc), code fingerprint `e366e03ab05437d654e26e3dbdf05dbc8990981ea902ebf1d95e133dffa4da2d` (labkit.fingerprint: every
  tracked and untracked non-ignored file except docs/ and README.md). Every counted attempt below records this
  fingerprint in its run.json. After these runs the package branch was fast-forwarded to java-track
  `33047161d78e` (P3-10, HTTP server defaults in control-api, dispatcher, stream-gateway and the runtime module). That
  changes the code fingerprint, so `--current` holds only on the tree above. None of this package's own files changed
  in that step, so the runs were not repeated; the package's acceptance was rerun on the fast-forwarded tree.
- Machine label `home-ubuntu x86_64 nproc 32`; Docker 29.10.1, compose 5.3.1. Each attempt's
  `host-state.txt` (java/scripts/host-state, taken by the runner before it starts) holds the load, memory, kernel and
  tool versions at that time; the load averages at start are listed below.
- Runs were made one at a time under the project's acceptance lock and the runners' lab lock, with the unmodified
  scripts/verify-docker-lab.py (`git diff --quiet main -- scripts` holds on this tree), each with `--build`.

## Attempts

Cells: `lab-java` = `java/scripts/lab-run --build --image-set java` (three in a row); `lab-go-simjava` =
`--image-set go --service device-sim=java`; `fo-go-java` / `fo-java-go` = `java/scripts/lab-failover --build --rest java`
with gateway-a/gateway-b go/java and java/go. Contract amendment AM2: an all-Java attempt either passes or fails only
in scenario 5 (`postgres_sigkill_committed_command_recovery`) with the lab's uncaught `TimeoutError: timed out` from
`completed()` after scenarios 1 to 4 passed. That stall is package P3-20's defect (the Java control-api does not answer
`GET /v1/commands/<id>` within the lab's 3 s client timeout after PostgreSQL restarts); check.py recomputes the
signature from run.json, raw/reliability.json, raw/reliability-failure.json and lab.log and rejects any other failure.

| Runner | Label | Start (UTC) | Cell | Verdict | Cause |
|---|---|---|---|---|---|
| lab-run | fx19-r2-lab-java-1 | 2026-12-03T09:01:19.659154Z | lab-java | passed |  |
| lab-run | fx19-r2-lab-java-2 | 2026-12-03T09:03:00.594156Z | lab-java | passed |  |
| lab-run | fx19-r2-lab-java-3 | 2026-12-03T09:04:24.343911Z | lab-java | passed |  |
| lab-run | fx19-r2-lab-gosimjava-1 | 2026-12-03T09:05:46.386216Z | lab-go-simjava | passed |  |
| lab-failover | fx19-r2-fo-go-java-1 | 2026-12-03T09:07:15.822798Z | fo-go-java | passed |  |
| lab-failover | fx19-r2-fo-java-go-1 | 2026-12-03T09:08:45.838504Z | fo-java-go | passed |  |

Details (exit code, result, load average at start, directory, lab command):

- `fx19-r2-lab-java-1`: exit 0, 8 scenarios passed, load average at start 9.20, 6.51, 4.69, `lab-run/fx19-r2-lab-java-1/`; lab command `/usr/bin/python3 scripts/verify-docker-lab.py --phase reliability --project frj-fx19-r2-lab-java-1 --image-set java --output build/lab-run/fx19-r2-lab-java-1/raw`
- `fx19-r2-lab-java-2`: exit 0, 8 scenarios passed, load average at start 4.83, 6.00, 4.71, `lab-run/fx19-r2-lab-java-2/`; lab command `/usr/bin/python3 scripts/verify-docker-lab.py --phase reliability --project frj-fx19-r2-lab-java-2 --image-set java --output build/lab-run/fx19-r2-lab-java-2/raw`
- `fx19-r2-lab-java-3`: exit 0, 8 scenarios passed, load average at start 2.77, 5.08, 4.50, `lab-run/fx19-r2-lab-java-3/`; lab command `/usr/bin/python3 scripts/verify-docker-lab.py --phase reliability --project frj-fx19-r2-lab-java-3 --image-set java --output build/lab-run/fx19-r2-lab-java-3/raw`
- `fx19-r2-lab-gosimjava-1`: exit 0, 8 scenarios passed, load average at start 2.53, 4.46, 4.34, `lab-run/fx19-r2-lab-gosimjava-1/`; lab command `/usr/bin/python3 scripts/verify-docker-lab.py --phase reliability --project frj-fx19-r2-lab-gosimjava-1 --image-set go --service device-sim=java --output build/lab-run/fx19-r2-lab-gosimjava-1/raw`
- `fx19-r2-fo-go-java-1`: exit 0, N=45, crossings 0/4, load average at start 4.76, 5.21, 4.64, `lab-failover/fx19-r2-fo-go-java-1/`
- `fx19-r2-fo-java-go-1`: exit 0, N=44, crossings 0/4, load average at start 2.57, 4.42, 4.42, `lab-failover/fx19-r2-fo-java-go-1/`

## Superseded attempts

Made on java-track 61b1123 with the same package changes (code fingerprint `7cc09b2b994006b2...`), before P3-17 and
P3-3 merged into java-track; the tree changed, so they do not count. On that tree all three all-Java runs failed in
scenario 5 with P3-20's signature (scenarios 1 to 4 passed, then `TimeoutError: timed out` in `completed()`), and the
other three cells passed; `fx19-neg-1` is the first run of negative control (b) on that tree (same `devices: null`
TypeError). `superseded/empty-cache-build-61b1123/` is the empty-cache build on that tree.

The four `fx19-diag-*` runs are diagnostic runs on the same tree, made after the three all-Java failures to look at the
scenario-5 stall; their raw files are here for P3-20. `fx19-diag-hc-1` and `-2` failed with the same signature;
`fx19-diag-hc-3` passed while control-api was sent SIGQUIT twice for thread dumps (1.2 s and 2.4 s after the
PostgreSQL restart), which perturbs the timing. With the device-sim healthcheck the all-Java cell on that tree thus
failed in scenario 5 in 5 of 6 runs. `fx19-diag-nohc-1` ran from a private copy of the tree without the device-sim
healthcheck (code fingerprint `0e224a6102f0...`) and with a one-line local patch to the lab script's `online()` that
treats `devices: null` as empty, so it is not a run of the frozen lab; it passed all 8 scenarios.

| Runner | Label | Start (UTC) | Cell | Verdict | Cause |
|---|---|---|---|---|---|
| lab-run | fx19-lab-java-1 | 2026-12-03T08:15:58.969030Z | lab-java | failed | made on java-track 61b1123 before P3-17 and P3-3 merged (code fingerprint 7cc09b2b...); tree changed |
| lab-run | fx19-lab-java-2 | 2026-12-03T08:17:56.217559Z | lab-java | failed | made on java-track 61b1123 before P3-17 and P3-3 merged (code fingerprint 7cc09b2b...); tree changed |
| lab-run | fx19-lab-java-3 | 2026-12-03T08:18:45.827754Z | lab-java | failed | made on java-track 61b1123 before P3-17 and P3-3 merged (code fingerprint 7cc09b2b...); tree changed |
| lab-run | fx19-lab-gosimjava-1 | 2026-12-03T08:19:36.195038Z | lab-go-simjava | passed | made on java-track 61b1123 before P3-17 and P3-3 merged (code fingerprint 7cc09b2b...); tree changed |
| lab-failover | fx19-fo-go-java-1 | 2026-12-03T08:21:09.939609Z | fo-go-java | passed | made on java-track 61b1123 before P3-17 and P3-3 merged (code fingerprint 7cc09b2b...); tree changed |
| lab-failover | fx19-fo-java-go-1 | 2026-12-03T08:22:40.735945Z | fo-java-go | passed | made on java-track 61b1123 before P3-17 and P3-3 merged (code fingerprint 7cc09b2b...); tree changed |
| lab-run | fx19-neg-1 | 2026-12-03T08:24:03.645457Z | lab-java | failed | made on java-track 61b1123 before P3-17 and P3-3 merged (code fingerprint 7cc09b2b...); tree changed |
| lab-run | fx19-diag-nohc-1 | 2026-12-03T08:28:22.061099Z | lab-java | passed | diagnostic run on a private copy of java-track 61b1123 plus the package's changes with the device-sim HEALTHCHECK removed and a one-line local patch to the lab script's online() treating devices: null as empty (not the frozen lab); passed; tree changed |
| lab-run | fx19-diag-hc-1 | 2026-12-03T08:30:30.215122Z | lab-java | failed | diagnostic rerun of the all-Java cell on java-track 61b1123 (code fingerprint 7cc09b2b...) before P3-17 and P3-3 merged; failed with P3-20's signature; tree changed |
| lab-run | fx19-diag-hc-2 | 2026-12-03T08:31:49.381735Z | lab-java | failed | diagnostic rerun of the all-Java cell on java-track 61b1123 (code fingerprint 7cc09b2b...) before P3-17 and P3-3 merged; failed with P3-20's signature; tree changed |
| lab-run | fx19-diag-hc-3 | 2026-12-03T08:32:46.306850Z | lab-java | passed | diagnostic rerun of the all-Java cell on java-track 61b1123 (code fingerprint 7cc09b2b...) before P3-17 and P3-3 merged; control-api was sent SIGQUIT twice (thread dumps) 1.2 s and 2.4 s after the PostgreSQL restart, which perturbs the timing; passed; tree changed |

## Empty-cache build (empty-cache-build/)

The four Java images built with a fresh BuildKit cache id `fx19-m2-20261203T090010Z-2167116` (`--build-arg MAVEN_CACHE_ID=...`) on the tree
above: cache records matching that id before the build 0, after it 1 (buildx-du-before.txt,
buildx-du-after.txt), exit codes control-api exit 0; dispatcher exit 0; stream-gateway exit 0; device-sim exit 0 (exit-codes.txt, build-*.log; no `Failed to validate Maven distribution`
line). `docker image inspect` Healthcheck (inspect.txt):

```
control-api null
dispatcher null
stream-gateway null
device-sim {"Test":["CMD","test","-f","/tmp/fleetrelay-device-sim.ready"],"Interval":10000000000,"Timeout":3000000000,"StartPeriod":120000000000,"StartInterval":1000000000,"Retries":10}
```

config-*.json is each image's Config; config-comparison.txt compares it key by key with reference/ (61b1123's runtime
stage): control-api, dispatcher and stream-gateway are identical, device-sim differs only by the ready-file system
property in the entrypoint and the healthcheck.

## Negative controls (negative-controls/)

(a) Defect 1 without its fix: nofix-dockerfile.diff removes only the unzip line; built with an empty cache id
(nofix-build-control-api.txt, nofix-build-control-api.log):

```
command: docker build --progress=plain -f nofix.Dockerfile --build-arg SERVICE=control-api --build-arg MAVEN_CACHE_ID=fx19-neg-m2-20261203T072927Z-923727 -t fleetrelay-java-control-api:fx19-neg .
cache records matching fx19-neg-m2-20261203T072927Z-923727 before the build: 0
exit 1
```

The log holds the wrapper's `Failed to validate Maven distribution SHA-256` and the failed mvnw step. This control was made on java-track
61b1123; it fails while the wrapper downloads Maven, before any repository source is compiled, and neither
java-track's Dockerfile nor this package's changed between 61b1123 and the tree above.

(b) Defect 2 without its fix: a private copy of the tree above with only the device-sim HEALTHCHECK removed
(nohealthcheck-dockerfile.diff; the ready-file property stays), all-Java lab run with `--build` and the unmodified lab
script (private ledger, not under this worktree's build/lab-run/):

- `fx19-neg-2` (tree 1d55d532723c plus the package's changes with the device-sim HEALTHCHECK removed, code fingerprint `2c803c4ada58f720...`): verdict failed, exit 1, lab failure `TypeError: 'NoneType' object is not iterable`, `negative-controls/lab-run/fx19-neg-2/`

neg-image-healthcheck.txt: `device-sim image sha256:e0241d313cfbc7d3b8a28531a73035247c7185e941862fae33b6a1ffb92d024c Healthcheck null` (docker image inspect of that run's device-sim image right after the run).
