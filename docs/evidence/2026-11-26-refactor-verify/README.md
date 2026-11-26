# Refactor verify (2026-11-26)

`java/scripts/mvn -B clean verify` on the java-track tree after the WP1–WP5 modules (enforcer, `GoJson.restReader` / `strictReader`, `fleetrelay-config`). The default reactor sources are the commit below. The uncommitted WP6 edits are documentation plus a comment in `java/spike` (`EchoRelayService`); `-Pspike` is not part of this reactor, so that comment was not compiled here.

| Item | Value |
|---|---|
| git SHA | `f916ac4b24227889494b4ea6d7c1f0850e11ffdc` |
| machine | Linux 7.0.0-42-generic x86_64, i9-13900K, 24 cores / 32 logical CPUs |
| Java | 25.0.5.1, Ubuntu, runtime `/usr/lib/jvm/java-25-openjdk-amd64` |
| Maven | 3.9.16 (`2bdd9fddda4b155ebf8000e807eb73fd829a51d5`), via `java/scripts/mvn` |
| command | `java/scripts/mvn -B clean verify` |
| finished | 2026-11-26T09:30:41-08:00 |
| total time | 23.105 s |
| result | BUILD SUCCESS |

Surefire totals (failures 0, errors 0, skipped 0): fleetrelay-core 27, fleetrelay-contract 11, fleetrelay-config 8, fleetrelay-test-support 13, fleetrelay-store 16. Failsafe totals, same zeroes: fleetrelay-test-support 4, fleetrelay-store 39.

`verify.log` in this directory is that run with `/home/<user>` written as `~`. The compiler plugin printed a `package-info` `NumberFormatException` warning while compiling `benchmarks` and `jcstress-tests`. Both modules still finished SUCCESS, and neither has tests.

Reactor: FleetRelay (Java), fleetrelay-core, fleetrelay-contract, fleetrelay-config, fleetrelay-test-support, fleetrelay-store, control-api, dispatcher, stream-gateway, device-sim, loadgen, wsprobe, benchmarks, jcstress-tests. All SUCCESS.
