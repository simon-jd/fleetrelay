# Java spike evidence (2026-11-25)

Raw files for [ADR-020](../../adr/020-java-port.md). Each run directory holds `run.txt`, `client.log`,
`container.log` and `host-state.txt`. `docker-build.log` is the image build for the three measured runs.

## Images

| Run | Image |
|---|---|
| a-jvm-defaults, b-ram75, c-tuned | `fleetrelay-java-spike:dev` `sha256:bdd961d9cd32267cfdad7499b77a7189f91103ca7cad5605a5300b05ba3f9097` |
| smoke | `fleetrelay-java-spike:dev` `sha256:21a01274e27499c39a85a84912229c0767ede5892db0f2d9ddd215bd0aa0e3f5` |

Smoke used an earlier image. That build is not in `docker-build.log`.

## What the files say

- `smoke/run.txt` has `spring_started_line: ?`. `smoke/container.log` records `Started SpikeApplication in 2.291 seconds`.
- Every `container.log` (the Netty line) says the epoll library under `/tmp` could not be executed. The server in all four runs is on NIO. `-Dio.netty.native.workdir=/tmp` does not change that. The host-side load client was not on that tmpfs.
- `host-state.txt` reports a neighbour CPU sum. It also lists `fleetrelay-evidence-lab-*` containers from the compose project `fleetrelay-evidence-lab` (`tests/docker/compose.yml`). Those containers are not in the neighbour sum. On the c-tuned snapshot they add up to about 19% CPU. ADR-020 quotes the neighbour sums and names this stack in the limits list.
- Machine: home-ubuntu, i9-13900K, 24 cores / 32 logical CPUs. See `host-state.txt` in each run. Client paths in `run.txt` are written with `~`.
