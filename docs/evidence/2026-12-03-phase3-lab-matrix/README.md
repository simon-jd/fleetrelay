# P3-6: Docker lab reliability with Java images and the Go/Java cross matrix

Package doc: [docs/java-port/phase3/P3-6.md](../../java-port/phase3/P3-6.md). Check, from the repository root:
`python3 -B docs/evidence/2026-12-03-phase3-lab-matrix/check.py` (add `--summary-json` for the machine-readable summary). Every table
below is recomputed by check.py from the files in this directory, and check.py fails on any difference.

Tree: git HEAD `af5609370109f24ced88f4f64bcc78855397e9c7`, code fingerprint `4dec8c48ea2e976f7bc2af753e143b2638e50415a62e0980851ac09a503b138c` (SHA-256 over the sorted `<path> <SHA-256>` lines
of every file outside docs/ and the root README.md, `java/scripts/labkit.py`). Every counted attempt records both.

## How the runs were made

Every attempt was made in the package's worktree with the default attempt ledger and the runners' default output
directories, then copied here with `java/scripts/lab-run publish` (which never copies a link, an executable binary or a
jar, and records each one it skips with its SHA-256 in the run file's `published.skipped`). Each attempt directory
holds the runner's run.json or result.json and its ledger lines.

1. `java/scripts/go-bin --race`, then `java/scripts/runtime-matrix --java <combination> --race --label
   p3-6-rm-<combination>-<n>` for the combinations none, all, control-api, dispatcher, stream-gateway and device-sim
   (no host lab lock: these runs use their own Testcontainers-style containers).
2. In one hold of the host lab lock `/tmp/frj-docker-lab.lock`, so that no other lab run could rebuild a `:candidate`
   image between a cell's build and the image checks: `java/scripts/lab-run --build --image-set <set> [--service
   device-sim=<set>] --label p3-6-<cell>-<n>` for the cells go, cp-go-sim-java, java and cp-java-sim-go, then
   `java/scripts/service-image-check <service> [--go] --label p3-6-img-<service>[-go]-<n>` for the seven images.
   Inside that hold the runners took a private lock file (`--lock`), because the host lock was already held.
   The evidence does not record that hold (the runs' `lock` field is empty); what the image checks rely on is
   checked from the recorded ids and times instead: each check saw the id that the last passing lab cell built for
   its image name, and started after that cell ended.

| cell | lab-run selection | control-api, dispatcher, gateway-a, gateway-b | device-sim |
|---|---|---|---|
| go | `--image-set go` | Go | Go |
| java | `--image-set java` | Java | Java |
| cp-go-sim-java | `--image-set go --service device-sim=java` | Go | Java |
| cp-java-sim-go | `--image-set java --service device-sim=go` | Java | Go |

Go images are `fleetrelay-lab-<service>:candidate`, Java images `fleetrelay-java-<service>:candidate`; every cell
rebuilt the images of its selection from this tree (`image_builds` in run.json, logs under `image-build/`).

## Environment

| Key | Value |
|---|---|
| compose | 5.3.1 |
| docker | 29.10.1 |
| go | go version go1.26.8 linux/amd64 |
| java | openjdk version "25.0.5.1" 2026-11-17 |
| machine | home-ubuntu x86_64 nproc 32 |

## Attempts

| Runner | Label | Start (UTC) | Recorded verdict | Verdict | Cause |
|---|---|---|---|---|---|
| runtime-matrix | p3-6-rm-none-1 | 2026-12-03T16:47:13.169119Z | passed | passed |  |
| runtime-matrix | p3-6-rm-all-1 | 2026-12-03T16:47:20.422780Z | passed | passed |  |
| runtime-matrix | p3-6-rm-control-api-1 | 2026-12-03T16:47:37.904454Z | passed | passed |  |
| runtime-matrix | p3-6-rm-dispatcher-1 | 2026-12-03T16:47:51.639846Z | passed | passed |  |
| runtime-matrix | p3-6-rm-stream-gateway-1 | 2026-12-03T16:48:03.568866Z | passed | passed |  |
| runtime-matrix | p3-6-rm-device-sim-1 | 2026-12-03T16:48:17.230714Z | passed | passed |  |
| lab-run | p3-6-go-1 | 2026-12-03T16:49:22.681815Z | passed | passed |  |
| lab-run | p3-6-cp-go-sim-java-1 | 2026-12-03T16:50:56.157323Z | passed | passed |  |
| lab-run | p3-6-java-1 | 2026-12-03T16:52:39.958331Z | passed | passed |  |
| lab-run | p3-6-cp-java-sim-go-1 | 2026-12-03T16:54:18.472281Z | passed | passed |  |
| service-image-check | p3-6-img-control-api-1 | 2026-12-03T16:55:44.737166Z | passed | passed |  |
| service-image-check | p3-6-img-dispatcher-1 | 2026-12-03T16:55:53.845366Z | passed | passed |  |
| service-image-check | p3-6-img-stream-gateway-1 | 2026-12-03T16:56:00.756504Z | passed | passed |  |
| service-image-check | p3-6-img-device-sim-1 | 2026-12-03T16:56:10.413878Z | passed | passed |  |
| service-image-check | p3-6-img-control-api-go-1 | 2026-12-03T16:56:29.090942Z | passed | passed |  |
| service-image-check | p3-6-img-dispatcher-go-1 | 2026-12-03T16:56:33.695249Z | passed | passed |  |
| service-image-check | p3-6-img-stream-gateway-go-1 | 2026-12-03T16:56:37.459238Z | passed | passed |  |

## Images

| Label | Service | Image | Id |
|---|---|---|---|
| p3-6-go-1 | control-api | `fleetrelay-lab-control-api:candidate` | `sha256:ec52dd1509e187c28e87ff37acf27bd14f7ab2f3c2d82b70aad3a14f6cb064a3` |
| p3-6-go-1 | device-sim | `fleetrelay-lab-device-sim:candidate` | `sha256:91a20829fd8fca1c63fd9f658fe4f69975752b86cf42c1ec2617f519edd13289` |
| p3-6-go-1 | dispatcher | `fleetrelay-lab-dispatcher:candidate` | `sha256:477306bf8c8eeac1b9523f860e421e6fff6e39622d7cd111958212843b12fa3c` |
| p3-6-go-1 | gateway-a | `fleetrelay-lab-stream-gateway:candidate` | `sha256:957c13c41c24108123e1c0562e290733837548c9f796323f05fc3fabfff88301` |
| p3-6-go-1 | gateway-b | `fleetrelay-lab-stream-gateway:candidate` | `sha256:957c13c41c24108123e1c0562e290733837548c9f796323f05fc3fabfff88301` |
| p3-6-cp-go-sim-java-1 | control-api | `fleetrelay-lab-control-api:candidate` | `sha256:b9fbe738775f3bfbd19bc1bde20fc9bddcbe2182481278cc66c6b4f5b80db69b` |
| p3-6-cp-go-sim-java-1 | device-sim | `fleetrelay-java-device-sim:candidate` | `sha256:5c39b7211bdc0fe1af655165d7a0ddeb7ffb51604701635e238125e594d4918b` |
| p3-6-cp-go-sim-java-1 | dispatcher | `fleetrelay-lab-dispatcher:candidate` | `sha256:e1613c6736cd6dce1a02d6c48207d0d6aac435b546e569ad8d8fc0fafabead90` |
| p3-6-cp-go-sim-java-1 | gateway-a | `fleetrelay-lab-stream-gateway:candidate` | `sha256:c63a6109beb28a2342360d8cb5797763bb163d4f30ccfab37b634c7d3c235453` |
| p3-6-cp-go-sim-java-1 | gateway-b | `fleetrelay-lab-stream-gateway:candidate` | `sha256:c63a6109beb28a2342360d8cb5797763bb163d4f30ccfab37b634c7d3c235453` |
| p3-6-java-1 | control-api | `fleetrelay-java-control-api:candidate` | `sha256:f27f68b3aee635d16098ea42506e7b326c0948c0e4dcc4de990e2f39ea18da26` |
| p3-6-java-1 | device-sim | `fleetrelay-java-device-sim:candidate` | `sha256:7a6bd12df368ef164846ce58feca0d84e4fa4dd7e6902c148dd9428192d81996` |
| p3-6-java-1 | dispatcher | `fleetrelay-java-dispatcher:candidate` | `sha256:9c656ad5003108ad596bcb07d275c8497c2412ef6151f0bf14794a189df4e9ae` |
| p3-6-java-1 | gateway-a | `fleetrelay-java-stream-gateway:candidate` | `sha256:a94ee15da3ff758aeb2bd012c04fb7705c37abf86023c8b89ca547b749c631dc` |
| p3-6-java-1 | gateway-b | `fleetrelay-java-stream-gateway:candidate` | `sha256:a94ee15da3ff758aeb2bd012c04fb7705c37abf86023c8b89ca547b749c631dc` |
| p3-6-cp-java-sim-go-1 | control-api | `fleetrelay-java-control-api:candidate` | `sha256:4aa3a7652d476ba8910730a54bb10490e2c327c75290236a1c7e6ad599143d12` |
| p3-6-cp-java-sim-go-1 | device-sim | `fleetrelay-lab-device-sim:candidate` | `sha256:bd5a727b17de9efae79987c5e843eb70e7c00732e9f9ffa637ea696233c48355` |
| p3-6-cp-java-sim-go-1 | dispatcher | `fleetrelay-java-dispatcher:candidate` | `sha256:817c9da895f14d93eb04e3228eba8806eabf81c54b8579bafa691d8c34a3b1b5` |
| p3-6-cp-java-sim-go-1 | gateway-a | `fleetrelay-java-stream-gateway:candidate` | `sha256:d9ed0e98b0cd166d235c123a8d6948cdad13c50a247c4a81bc1cb03bab6359f3` |
| p3-6-cp-java-sim-go-1 | gateway-b | `fleetrelay-java-stream-gateway:candidate` | `sha256:d9ed0e98b0cd166d235c123a8d6948cdad13c50a247c4a81bc1cb03bab6359f3` |
| p3-6-img-control-api-1 | control-api | `fleetrelay-java-control-api:candidate` | `sha256:4aa3a7652d476ba8910730a54bb10490e2c327c75290236a1c7e6ad599143d12` |
| p3-6-img-dispatcher-1 | dispatcher | `fleetrelay-java-dispatcher:candidate` | `sha256:817c9da895f14d93eb04e3228eba8806eabf81c54b8579bafa691d8c34a3b1b5` |
| p3-6-img-stream-gateway-1 | dependency | `fleetrelay-lab-control-api:candidate` | `sha256:b9fbe738775f3bfbd19bc1bde20fc9bddcbe2182481278cc66c6b4f5b80db69b` |
| p3-6-img-stream-gateway-1 | stream-gateway | `fleetrelay-java-stream-gateway:candidate` | `sha256:d9ed0e98b0cd166d235c123a8d6948cdad13c50a247c4a81bc1cb03bab6359f3` |
| p3-6-img-device-sim-1 | device-sim | `fleetrelay-java-device-sim:candidate` | `sha256:7a6bd12df368ef164846ce58feca0d84e4fa4dd7e6902c148dd9428192d81996` |
| p3-6-img-control-api-go-1 | control-api | `fleetrelay-lab-control-api:candidate` | `sha256:b9fbe738775f3bfbd19bc1bde20fc9bddcbe2182481278cc66c6b4f5b80db69b` |
| p3-6-img-dispatcher-go-1 | dispatcher | `fleetrelay-lab-dispatcher:candidate` | `sha256:e1613c6736cd6dce1a02d6c48207d0d6aac435b546e569ad8d8fc0fafabead90` |
| p3-6-img-stream-gateway-go-1 | dependency | `fleetrelay-lab-control-api:candidate` | `sha256:b9fbe738775f3bfbd19bc1bde20fc9bddcbe2182481278cc66c6b4f5b80db69b` |
| p3-6-img-stream-gateway-go-1 | stream-gateway | `fleetrelay-lab-stream-gateway:candidate` | `sha256:c63a6109beb28a2342360d8cb5797763bb163d4f30ccfab37b634c7d3c235453` |

## Lab matrix

| Label | Scenario | Status |
|---|---|---|
| p3-6-go-1 | container_deployment_and_idempotency | passed |
| p3-6-go-1 | gateway_sigkill_accepted_command_recovery | passed |
| p3-6-go-1 | live_dispatcher_down_alert | passed |
| p3-6-go-1 | live_prometheus_and_grafana_provisioning | passed |
| p3-6-go-1 | logical_backup_restore | passed |
| p3-6-go-1 | postgres_sigkill_committed_command_recovery | passed |
| p3-6-go-1 | redis_pause_and_recovery | passed |
| p3-6-go-1 | simulator_crash_after_persist_before_ack | passed |
| p3-6-cp-go-sim-java-1 | container_deployment_and_idempotency | passed |
| p3-6-cp-go-sim-java-1 | gateway_sigkill_accepted_command_recovery | passed |
| p3-6-cp-go-sim-java-1 | live_dispatcher_down_alert | passed |
| p3-6-cp-go-sim-java-1 | live_prometheus_and_grafana_provisioning | passed |
| p3-6-cp-go-sim-java-1 | logical_backup_restore | passed |
| p3-6-cp-go-sim-java-1 | postgres_sigkill_committed_command_recovery | passed |
| p3-6-cp-go-sim-java-1 | redis_pause_and_recovery | passed |
| p3-6-cp-go-sim-java-1 | simulator_crash_after_persist_before_ack | passed |
| p3-6-java-1 | container_deployment_and_idempotency | passed |
| p3-6-java-1 | gateway_sigkill_accepted_command_recovery | passed |
| p3-6-java-1 | live_dispatcher_down_alert | passed |
| p3-6-java-1 | live_prometheus_and_grafana_provisioning | passed |
| p3-6-java-1 | logical_backup_restore | passed |
| p3-6-java-1 | postgres_sigkill_committed_command_recovery | passed |
| p3-6-java-1 | redis_pause_and_recovery | passed |
| p3-6-java-1 | simulator_crash_after_persist_before_ack | passed |
| p3-6-cp-java-sim-go-1 | container_deployment_and_idempotency | passed |
| p3-6-cp-java-sim-go-1 | gateway_sigkill_accepted_command_recovery | passed |
| p3-6-cp-java-sim-go-1 | live_dispatcher_down_alert | passed |
| p3-6-cp-java-sim-go-1 | live_prometheus_and_grafana_provisioning | passed |
| p3-6-cp-java-sim-go-1 | logical_backup_restore | passed |
| p3-6-cp-java-sim-go-1 | postgres_sigkill_committed_command_recovery | passed |
| p3-6-cp-java-sim-go-1 | redis_pause_and_recovery | passed |
| p3-6-cp-java-sim-go-1 | simulator_crash_after_persist_before_ack | passed |

## Backup comparison

| Label | Seven tables equal |
|---|---|
| p3-6-go-1 | yes |
| p3-6-cp-go-sim-java-1 | yes |
| p3-6-java-1 | yes |
| p3-6-cp-java-sim-go-1 | yes |

## Runtime matrix

| Label | Combination | Race | Classify | Go bin | Java jars |
|---|---|---|---|---|---|
| p3-6-rm-none-1 | none | true | PASS | build/go-bin-race |  |
| p3-6-rm-all-1 | all | true | PASS |  | control-api,dispatcher,stream-gateway,device-sim |
| p3-6-rm-control-api-1 | control-api | true | PASS | build/go-bin-race | control-api |
| p3-6-rm-dispatcher-1 | dispatcher | true | PASS | build/go-bin-race | dispatcher |
| p3-6-rm-stream-gateway-1 | stream-gateway | true | PASS | build/go-bin-race | stream-gateway |
| p3-6-rm-device-sim-1 | device-sim | true | PASS | build/go-bin-race | device-sim |

## Image checks

| Label | Service | Set | Image | Id | Built | Verdict |
|---|---|---|---|---|---|---|
| p3-6-img-control-api-1 | control-api | java | fleetrelay-java-control-api:candidate | sha256:4aa3a7652d476ba8910730a54bb10490e2c327c75290236a1c7e6ad599143d12 | no | passed |
| p3-6-img-dispatcher-1 | dispatcher | java | fleetrelay-java-dispatcher:candidate | sha256:817c9da895f14d93eb04e3228eba8806eabf81c54b8579bafa691d8c34a3b1b5 | no | passed |
| p3-6-img-stream-gateway-1 | stream-gateway | java | fleetrelay-java-stream-gateway:candidate | sha256:d9ed0e98b0cd166d235c123a8d6948cdad13c50a247c4a81bc1cb03bab6359f3 | no | passed |
| p3-6-img-device-sim-1 | device-sim | java | fleetrelay-java-device-sim:candidate | sha256:7a6bd12df368ef164846ce58feca0d84e4fa4dd7e6902c148dd9428192d81996 | no | passed |
| p3-6-img-control-api-go-1 | control-api | go | fleetrelay-lab-control-api:candidate | sha256:b9fbe738775f3bfbd19bc1bde20fc9bddcbe2182481278cc66c6b4f5b80db69b | no | passed |
| p3-6-img-dispatcher-go-1 | dispatcher | go | fleetrelay-lab-dispatcher:candidate | sha256:e1613c6736cd6dce1a02d6c48207d0d6aac435b546e569ad8d8fc0fafabead90 | no | passed |
| p3-6-img-stream-gateway-go-1 | stream-gateway | go | fleetrelay-lab-stream-gateway:candidate | sha256:c63a6109beb28a2342360d8cb5797763bb163d4f30ccfab37b634c7d3c235453 | no | passed |

## Recovery times

| Label | Scenario | Field | Seconds |
|---|---|---|---|
| p3-6-go-1 | gateway_sigkill_accepted_command_recovery | recovery_seconds | 1.403701 |
| p3-6-go-1 | postgres_sigkill_committed_command_recovery | recovery_seconds | 2.420321 |
| p3-6-go-1 | redis_pause_and_recovery | recovery_seconds_after_resume | 0.759386 |
| p3-6-cp-go-sim-java-1 | gateway_sigkill_accepted_command_recovery | recovery_seconds | 1.502466 |
| p3-6-cp-go-sim-java-1 | postgres_sigkill_committed_command_recovery | recovery_seconds | 2.018890 |
| p3-6-cp-go-sim-java-1 | redis_pause_and_recovery | recovery_seconds_after_resume | 0.996258 |
| p3-6-java-1 | gateway_sigkill_accepted_command_recovery | recovery_seconds | 1.515628 |
| p3-6-java-1 | postgres_sigkill_committed_command_recovery | recovery_seconds | 4.623371 |
| p3-6-java-1 | redis_pause_and_recovery | recovery_seconds_after_resume | 0.867888 |
| p3-6-cp-java-sim-go-1 | gateway_sigkill_accepted_command_recovery | recovery_seconds | 1.681908 |
| p3-6-cp-java-sim-go-1 | postgres_sigkill_committed_command_recovery | recovery_seconds | 6.272692 |
| p3-6-cp-java-sim-go-1 | redis_pause_and_recovery | recovery_seconds_after_resume | 0.825033 |

Recovery times are the lab's own single-run observations (`raw/reliability.json`), not performance results.

## Superseded attempts

| Runner | Label | Start (UTC) | Recorded verdict | Reason |
|---|---|---|---|---|
