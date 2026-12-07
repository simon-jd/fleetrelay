# Java CI local runs

Tree: b644d3c62b67f7893e4d0d4eb03dcd6f8e8e71c5
Earlier trees: aaf7a14e181ee20f20ba78a1c799d4ce94643176
Uncommitted: yes
Fingerprint: c03366421cc64ee4d4d58b8fe4f8f9dcd150f53c5d3f551e6b133ffd03de01ff

The tree includes the two workflow files and the local runner. The phase-3 fingerprint covers tracked and unignored code, including uncommitted files. Documentation and this archive are outside the fingerprint. Runs `q01`, `q02`, `q03`, `q04`, `q05`, `q06`, `q07`, `qn1`, `qn2` started on the earlier commit aaf7a14e181e. It differs from b644d3c62b67 only in documentation, so every current run has the same fingerprint and ran the same code; `check.py --tree` verifies the difference with git. The Java tests read one documentation file, `docs/java-port/test-mapping.md`; it is the same in both commits.

## Job attempts

The latest current row for each job and matrix value determines its verdict. Earlier trees have their complete ordinary job logs in `superseded/`. The two workflows run on separate job runners on GitHub. These local runs executed serially on one shared Linux machine.

<!-- attempts -->
| # | log | workflow | job | matrix | run id | fingerprint | exit | status | cause |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | superseded/a01-jcstress-quick.log | .github/workflows/java.yml | jcstress-quick | - | a01 | 174249cc9c8e12038c1a8720680f01ec1b7ca6405d665bbb745c0d931c168d0e | 0 | superseded | - |
| 2 | superseded/a02-java-verify.log | .github/workflows/java.yml | java-verify | - | a02 | 174249cc9c8e12038c1a8720680f01ec1b7ca6405d665bbb745c0d931c168d0e | 1 | superseded | Relative tool PATH made kill unavailable to the forked JVM. |
| 3 | superseded/a03-jcstress-quick.log | .github/workflows/java.yml | jcstress-quick | - | a03 | 42d7e2fa893e28049109e34de224c784d954d77dcb3e7e6acfa67ac238862d9b | 0 | superseded | - |
| 4 | superseded/a04-java-verify.log | .github/workflows/java.yml | java-verify | - | a04 | 42d7e2fa893e28049109e34de224c784d954d77dcb3e7e6acfa67ac238862d9b | 0 | superseded | - |
| 5 | superseded/a05-java-images-control-api.log | .github/workflows/java.yml | java-images | service=control-api | a05 | aac6b2035bd1dbedb4184a6f9af24b1cebeb112c45d4a4b9c80cacc0217c00ad | 0 | superseded | - |
| 6 | superseded/a06-java-images-dispatcher.log | .github/workflows/java.yml | java-images | service=dispatcher | a06 | aac6b2035bd1dbedb4184a6f9af24b1cebeb112c45d4a4b9c80cacc0217c00ad | 0 | superseded | - |
| 7 | superseded/a07-java-images-stream-gateway.log | .github/workflows/java.yml | java-images | service=stream-gateway | a07 | aac6b2035bd1dbedb4184a6f9af24b1cebeb112c45d4a4b9c80cacc0217c00ad | 0 | superseded | - |
| 8 | superseded/a08-java-images-device-sim.log | .github/workflows/java.yml | java-images | service=device-sim | a08 | aac6b2035bd1dbedb4184a6f9af24b1cebeb112c45d4a4b9c80cacc0217c00ad | 0 | superseded | - |
| 9 | superseded/a09-mixed-gateways.log | .github/workflows/java-nightly.yml | mixed-gateways | - | a09 | aac6b2035bd1dbedb4184a6f9af24b1cebeb112c45d4a4b9c80cacc0217c00ad | 1 | superseded | The a-java recovery cell timed out after the PostgreSQL kill: the Java control-api did not answer within the lab's 3 s after the PostgreSQL SIGKILL and restart. P3-20 (e8c8c42) fixed this; that commit is not in 489f533 and is in the current tree. |
| 10 | superseded/a11-console-e2e.log | .github/workflows/java-nightly.yml | console-e2e | - | a11 | ac8e9f56096ded6373133b6064367f0b122f29f394204e58965040f061e4fb4f | 0 | superseded | - |
| 11 | superseded/f01-jcstress-quick.log | .github/workflows/java.yml | jcstress-quick | - | f01 | a3927a932ca6878cec8db2bf6ed1622e8d1d8a947f236ba368e16539c34668ae | 0 | superseded | - |
| 12 | superseded/g02-java-verify.log | .github/workflows/java.yml | java-verify | - | g02 | a3927a932ca6878cec8db2bf6ed1622e8d1d8a947f236ba368e16539c34668ae | 1 | superseded | Old target/classes retained the removed PostgreSQL defaults file; java-verify failed its classpath assertion. |
| 13 | superseded/g12-java-verify.log | .github/workflows/java.yml | java-verify | - | g12 | a3927a932ca6878cec8db2bf6ed1622e8d1d8a947f236ba368e16539c34668ae | 0 | superseded | - |
| 14 | superseded/g13-java-images-control-api.log | .github/workflows/java.yml | java-images | service=control-api | g13 | a3927a932ca6878cec8db2bf6ed1622e8d1d8a947f236ba368e16539c34668ae | 0 | superseded | - |
| 15 | superseded/k01-jcstress-quick.log | .github/workflows/java.yml | jcstress-quick | - | k01 | f3fcf14be0899eb551b220a538bc4d2a27fc27b0b1aabbb9ba9f6ff09dad41fc | 0 | superseded | - |
| 16 | superseded/k02-java-verify.log | .github/workflows/java.yml | java-verify | - | k02 | f3fcf14be0899eb551b220a538bc4d2a27fc27b0b1aabbb9ba9f6ff09dad41fc | 1 | superseded | OpenCancelIT.inlineCloseLeavesHikariWorkers expected a throwable at line 44 and the call returned without one. This timing-sensitive integration test is a known flaky signature, with a stabilisation package (P4-9) then pending; java-verify was rerun on the same tree and fingerprint. |
| 17 | superseded/k03-java-images-control-api.log | .github/workflows/java.yml | java-images | service=control-api | k03 | f3fcf14be0899eb551b220a538bc4d2a27fc27b0b1aabbb9ba9f6ff09dad41fc | 0 | superseded | - |
| 18 | superseded/k04-java-images-dispatcher.log | .github/workflows/java.yml | java-images | service=dispatcher | k04 | f3fcf14be0899eb551b220a538bc4d2a27fc27b0b1aabbb9ba9f6ff09dad41fc | 0 | superseded | - |
| 19 | superseded/k05-java-images-stream-gateway.log | .github/workflows/java.yml | java-images | service=stream-gateway | k05 | f3fcf14be0899eb551b220a538bc4d2a27fc27b0b1aabbb9ba9f6ff09dad41fc | 0 | superseded | - |
| 20 | superseded/k06-java-images-device-sim.log | .github/workflows/java.yml | java-images | service=device-sim | k06 | f3fcf14be0899eb551b220a538bc4d2a27fc27b0b1aabbb9ba9f6ff09dad41fc | 0 | superseded | - |
| 21 | superseded/k07-lab-matrix.log | .github/workflows/java-nightly.yml | lab-matrix | - | k07 | f3fcf14be0899eb551b220a538bc4d2a27fc27b0b1aabbb9ba9f6ff09dad41fc | 0 | superseded | - |
| 22 | superseded/k08-mixed-gateways.log | .github/workflows/java-nightly.yml | mixed-gateways | - | k08 | f3fcf14be0899eb551b220a538bc4d2a27fc27b0b1aabbb9ba9f6ff09dad41fc | 0 | superseded | - |
| 23 | superseded/k09-console-e2e.log | .github/workflows/java-nightly.yml | console-e2e | - | k09 | f3fcf14be0899eb551b220a538bc4d2a27fc27b0b1aabbb9ba9f6ff09dad41fc | 0 | superseded | - |
| 24 | superseded/k22-java-verify.log | .github/workflows/java.yml | java-verify | - | k22 | f3fcf14be0899eb551b220a538bc4d2a27fc27b0b1aabbb9ba9f6ff09dad41fc | 0 | superseded | - |
| 25 | superseded/m01-jcstress-quick.log | .github/workflows/java.yml | jcstress-quick | - | m01 | 94737a26111e264cb1454b33aa30e17a7e79b20712c7b8a2397f30bfc97c1e3a | 0 | superseded | - |
| 26 | superseded/m02-java-verify.log | .github/workflows/java.yml | java-verify | - | m02 | 94737a26111e264cb1454b33aa30e17a7e79b20712c7b8a2397f30bfc97c1e3a | 0 | superseded | - |
| 27 | superseded/m03-java-images-control-api.log | .github/workflows/java.yml | java-images | service=control-api | m03 | 94737a26111e264cb1454b33aa30e17a7e79b20712c7b8a2397f30bfc97c1e3a | 0 | superseded | - |
| 28 | superseded/m04-java-images-dispatcher.log | .github/workflows/java.yml | java-images | service=dispatcher | m04 | 94737a26111e264cb1454b33aa30e17a7e79b20712c7b8a2397f30bfc97c1e3a | 0 | superseded | - |
| 29 | superseded/m05-java-images-stream-gateway.log | .github/workflows/java.yml | java-images | service=stream-gateway | m05 | 94737a26111e264cb1454b33aa30e17a7e79b20712c7b8a2397f30bfc97c1e3a | 0 | superseded | - |
| 30 | superseded/m06-java-images-device-sim.log | .github/workflows/java.yml | java-images | service=device-sim | m06 | 94737a26111e264cb1454b33aa30e17a7e79b20712c7b8a2397f30bfc97c1e3a | 0 | superseded | - |
| 31 | superseded/m07-lab-matrix.log | .github/workflows/java-nightly.yml | lab-matrix | - | m07 | 94737a26111e264cb1454b33aa30e17a7e79b20712c7b8a2397f30bfc97c1e3a | 1 | superseded | On 1de4797, cell cp-go-sim-java failed before any FleetRelay service started: the lab compose file then marked postgres healthy while the image entrypoint's temporary init server answered pg_isready on its Unix socket, and the migrate container connected 8 ms into the final server's startup (FATAL: the database system is starting up) and exited 2. P4-14 moved the health check to TCP, which the temporary server does not listen on; the current tree includes that change. |
| 32 | superseded/m17-lab-matrix.log | .github/workflows/java-nightly.yml | lab-matrix | - | m17 | 94737a26111e264cb1454b33aa30e17a7e79b20712c7b8a2397f30bfc97c1e3a | 1 | superseded | Rerun of m07 on 1de4797: cell cp-java-sim-go failed the same way before any FleetRelay service started (migrate connected 8 ms into the final PostgreSQL server's startup and exited 2). Fixed by P4-14's TCP health check, which the current tree includes. |
| 33 | superseded/p01-jcstress-quick.log | .github/workflows/java.yml | jcstress-quick | - | p01 | 76772bdff7150e2ca3a4d767f2bec6bdf3e6d6f6b05d873831388b8cdd8d4aed | 0 | superseded | - |
| 34 | superseded/p03-java-images-control-api.log | .github/workflows/java.yml | java-images | service=control-api | p03 | 76772bdff7150e2ca3a4d767f2bec6bdf3e6d6f6b05d873831388b8cdd8d4aed | 0 | superseded | - |
| 35 | superseded/p04-java-images-dispatcher.log | .github/workflows/java.yml | java-images | service=dispatcher | p04 | 76772bdff7150e2ca3a4d767f2bec6bdf3e6d6f6b05d873831388b8cdd8d4aed | 0 | superseded | - |
| 36 | superseded/p05-java-images-stream-gateway.log | .github/workflows/java.yml | java-images | service=stream-gateway | p05 | 76772bdff7150e2ca3a4d767f2bec6bdf3e6d6f6b05d873831388b8cdd8d4aed | 0 | superseded | - |
| 37 | superseded/p06-java-images-device-sim.log | .github/workflows/java.yml | java-images | service=device-sim | p06 | 76772bdff7150e2ca3a4d767f2bec6bdf3e6d6f6b05d873831388b8cdd8d4aed | 0 | superseded | - |
| 38 | logs/q01-jcstress-quick.log | .github/workflows/java.yml | jcstress-quick | - | q01 | c03366421cc64ee4d4d58b8fe4f8f9dcd150f53c5d3f551e6b133ffd03de01ff | 0 | current | - |
| 39 | logs/q03-java-images-control-api.log | .github/workflows/java.yml | java-images | service=control-api | q03 | c03366421cc64ee4d4d58b8fe4f8f9dcd150f53c5d3f551e6b133ffd03de01ff | 0 | current | - |
| 40 | logs/q04-java-images-dispatcher.log | .github/workflows/java.yml | java-images | service=dispatcher | q04 | c03366421cc64ee4d4d58b8fe4f8f9dcd150f53c5d3f551e6b133ffd03de01ff | 0 | current | - |
| 41 | logs/q05-java-images-stream-gateway.log | .github/workflows/java.yml | java-images | service=stream-gateway | q05 | c03366421cc64ee4d4d58b8fe4f8f9dcd150f53c5d3f551e6b133ffd03de01ff | 0 | current | - |
| 42 | logs/q06-java-images-device-sim.log | .github/workflows/java.yml | java-images | service=device-sim | q06 | c03366421cc64ee4d4d58b8fe4f8f9dcd150f53c5d3f551e6b133ffd03de01ff | 0 | current | - |
| 43 | logs/q02-java-verify.log | .github/workflows/java.yml | java-verify | - | q02 | c03366421cc64ee4d4d58b8fe4f8f9dcd150f53c5d3f551e6b133ffd03de01ff | 0 | current | - |
| 44 | logs/q07-lab-matrix.log | .github/workflows/java-nightly.yml | lab-matrix | - | q07 | c03366421cc64ee4d4d58b8fe4f8f9dcd150f53c5d3f551e6b133ffd03de01ff | 0 | current | - |
| 45 | logs/q08-mixed-gateways.log | .github/workflows/java-nightly.yml | mixed-gateways | - | q08 | c03366421cc64ee4d4d58b8fe4f8f9dcd150f53c5d3f551e6b133ffd03de01ff | 0 | current | - |
| 46 | logs/q09-console-e2e.log | .github/workflows/java-nightly.yml | console-e2e | - | q09 | c03366421cc64ee4d4d58b8fe4f8f9dcd150f53c5d3f551e6b133ffd03de01ff | 1 | current | Cell e2e-java stopped before any FleetRelay container started: building the console image could not resolve the Docker Hub registry host for the node:22.19-alpine base image metadata (the host DNS resolver answered "server misbehaving"), so console-e2e exited 2. The e2e-go cell of the same run had resolved the same image a few minutes earlier and passed. Its run record has verdict error with failure step `build web` at 2026-12-07T04:35:44Z. The failure text matches none of the phase-3 host-interference signatures (`java/scripts/lab_signatures.py`) and neither of the two known flaky build signatures; the rerun rests on the project's rule for environment failures, since the name lookup failed outside the workflow and the runner and nothing in either could be fixed for it. Code unchanged; console-e2e was rerun as q19 on the same tree and fingerprint. |
| 47 | logs/q19-console-e2e.log | .github/workflows/java-nightly.yml | console-e2e | - | q19 | c03366421cc64ee4d4d58b8fe4f8f9dcd150f53c5d3f551e6b133ffd03de01ff | 0 | current | - |
<!-- /attempts -->

Before the timeout repair, the first java-verify run at 3164dfd, `g02`, found `org/postgresql/driverconfig.properties` in the existing control-api target/classes directory. The resource matched the old tracked file in commit 4fa1b5c byte for byte (SHA-256 `e1697c307a18af95c9402628e638220afb4e520e1edb759e7f42cf797aa413ca`). Commit 1d55d53 removed the source. Maven verify retained the old copy from the reused checkout. The artifact upload ran after the failed assertion. Ahead of `g12`, all sixteen ignored module target directories were moved aside to reproduce the clean output directories of a new checkout. The workflow commands and tracked source stayed identical.

## Attempts without a job verdict

On the previous tree, console-e2e `a10` exited 2 during setup. Its Node archive validator rejected the in-tree corepack link. The following run on the repaired runner was `a11`. At 3164dfd, `f02` (java-verify) and `gn1` (a duplicate negative control) only queued for the shared lock. Neither started run-job or produced a job verdict. The control-api image launch `g03` returned 75 at the host measurement gate before invoking run-job. The dispatcher launch `g04` reached the shared-lock wait limit before run-job started. The second dispatcher launch, `g14`, was withdrawn from the queue after a timeout regression was reproduced. The two h-series groups were withdrawn before any run-job invocation when the base advanced to 27318ba. At 27318ba, the java-verify retry `k12` reached the lock wait limit before the runner started. At 1de4797, mixed-gateways `m08` and console-e2e `m09` were queued behind the lab-matrix rerun and never started run-job. At 5661ca7, java-verify `p02` was queued for the shared lock and withdrawn before run-job started when the base advanced, and the nightly group was not launched. Details are in `queue-records.txt`.

The earlier failure controls n01–n05, fn1, fn2, kn1, kn2, mn1, mn2, pn1, pn2 each returned 1. Their original logs and fingerprints are in [superseded-controls.txt](superseded-controls.txt). The earlier ordinary logs, including f01, g02, g12 and g13, are in the superseded rows above. A step that printed output and then timed out could lose its final job verdict on the earlier runner. The current fingerprint includes the timeout repair and its regression test. [Timeout regression](timeout-regression.txt) The 27318ba runs k01, k02, k03, k04, k05, k06, k07, k08, k09, k22 and the controls kn1, kn2 ran on fingerprint f3fcf14be0899eb551b220a538bc4d2a27fc27b0b1aabbb9ba9f6ff09dad41fc. All ordinary runs there exited 0 except java-verify `k02`, which failed only in the timing-sensitive `OpenCancelIT.inlineCloseLeavesHikariWorkers` and was rerun as `k22` on the same tree; both controls exited 1. They were superseded when the runner changed (reserved env keys refused, no local absolute setup path) and the base advanced to 1de4797. The 1de4797 runs m01, m02, m03, m04, m05, m06, m07, m17 and the controls mn1, mn2 ran on fingerprint 94737a26111e264cb1454b33aa30e17a7e79b20712c7b8a2397f30bfc97c1e3a. jcstress, java-verify, the four image builds and both controls finished as expected; lab-matrix `m07` and its rerun `m17` both failed in the PostgreSQL health-check race described in their rows, so mixed-gateways and console-e2e did not run there. They were superseded when the base advanced to 5661ca7, which includes P4-14's health-check fix. The 5661ca7 runs p01, p03, p04, p05, p06 and the controls pn1, pn2 ran on fingerprint 76772bdff7150e2ca3a4d767f2bec6bdf3e6d6f6b05d873831388b8cdd8d4aed. jcstress and the four image builds exited 0 and both controls exited 1. They were superseded when the base advanced to aaf7a14 (P4-6 changed control-api code) before java-verify started there; every combination and both controls were run again on the current tree.

## Negative controls

Each diff replaces one workflow command with `false | tee build/ci/negative.log`. Bash propagated the failure. In both logs the later artifact upload still ran and the job exited 1.

<!-- negative -->
| workflow | log | diff | run id | fingerprint | exit |
| --- | --- | --- | --- | --- | --- |
| java.yml | negative/java.log | negative/java.diff | qn1 | c03366421cc64ee4d4d58b8fe4f8f9dcd150f53c5d3f551e6b133ffd03de01ff | 1 |
| java-nightly.yml | negative/java-nightly.log | negative/java-nightly.diff | qn2 | c03366421cc64ee4d4d58b8fe4f8f9dcd150f53c5d3f551e6b133ffd03de01ff | 1 |
<!-- /negative -->

## Image scans

CRITICAL counts include findings with fixes. HIGH includes findings with and without a fix. Counts are per image and can overlap across services.

<!-- trivy -->
| service | critical | high |
| --- | --- | --- |
| control-api | 0 | 0 |
| dispatcher | 0 | 0 |
| stream-gateway | 0 | 0 |
| device-sim | 0 | 0 |
<!-- /trivy -->

Trivy 0.76.2 reports both database update times in UTC.

| run id | vulnerability database updated | Java database updated |
| --- | --- | --- |
| q03 | 2026-12-06 18:54:25.887265023 +0000 UTC | 2026-12-06 00:58:10.027673639 +0000 UTC |
| q04 | 2026-12-06 18:54:25.887265023 +0000 UTC | 2026-12-06 00:58:10.027673639 +0000 UTC |
| q05 | 2026-12-06 18:54:25.887265023 +0000 UTC | 2026-12-06 00:58:10.027673639 +0000 UTC |
| q06 | 2026-12-06 18:54:25.887265023 +0000 UTC | 2026-12-06 00:58:10.027673639 +0000 UTC |

The workflow pins the November 5 patch release, which had been available for four weeks when selected. For the Linux x86-64 archive the SHA-256 is `bc0fc726e017b8927a62b2d3531d7a84ee01769daf5c99ed866dced54089fdbf`. It comes from the release file `trivy_0.76.2_checksums.txt` (SHA-256 `802e4ac1418ed967cd3c4b901f4f71ca00b7363ede67778665a22d9f13f58c83`). Its Sigstore bundle passed cosign 2.4.1 verify-blob for the reusable-release workflow identity at tag v0.76.2. The Node 22.23.5 linux-x64 tarball checksum comes from the official release SHASUMS256.txt. The stand-in checks the pinned digest before extraction.

## Timing and reproduction

The terminal timestamps are in UTC and exclude time queued for the host lock.

Each run's exit code is in the attempts and negative-control tables above, which `check.py` recomputes from the logs.

| run id | job | matrix | started | finished | seconds |
| --- | --- | --- | --- | --- | --- |
| q01 | jcstress-quick | - | 2026-12-06T23:51:02Z | 2026-12-06T23:52:26Z | 84 |
| q03 | java-images | service=control-api | 2026-12-06T23:52:26Z | 2026-12-06T23:53:19Z | 53 |
| q04 | java-images | service=dispatcher | 2026-12-06T23:53:19Z | 2026-12-06T23:54:12Z | 53 |
| q05 | java-images | service=stream-gateway | 2026-12-06T23:54:12Z | 2026-12-06T23:55:07Z | 55 |
| q06 | java-images | service=device-sim | 2026-12-06T23:55:07Z | 2026-12-06T23:55:59Z | 52 |
| q02 | java-verify | - | 2026-12-07T00:36:02Z | 2026-12-07T01:02:50Z | 1608 |
| q07 | lab-matrix | - | 2026-12-07T01:43:30Z | 2026-12-07T02:38:13Z | 3283 |
| q08 | mixed-gateways | - | 2026-12-07T02:48:57Z | 2026-12-07T04:11:04Z | 4927 |
| q09 | console-e2e | - | 2026-12-07T04:11:04Z | 2026-12-07T04:35:45Z | 1481 |
| q19 | console-e2e | - | 2026-12-07T04:46:14Z | 2026-12-07T05:11:12Z | 1498 |
| qn1 | jcstress-quick | - | 2026-12-06T23:51:01Z | 2026-12-06T23:51:02Z | 1 |
| qn2 | lab-matrix | - | 2026-12-06T23:51:02Z | 2026-12-06T23:51:02Z | 0 |

Each local invocation held the shared host acceptance lock. Run from the repository root on an available host. Prepare the two control copies by applying their archived one-line diffs to copies of the respective workflows under `build/ci/negative/`. Use a fresh run ID for each new attempt.

```sh
mkdir -p build/ci/negative
for wf in java java-nightly; do
  cp .github/workflows/$wf.yml build/ci/negative/$wf.yml
  patch build/ci/negative/$wf.yml < docs/evidence/2026-12-03-java-ci-local/negative/$wf.diff
done
python3 java/ci/run-job .github/workflows/java.yml jcstress-quick --run-id q01 --out build/ci-runs/q01
python3 java/ci/run-job .github/workflows/java.yml java-images --matrix service=control-api --run-id q03 --out build/ci-runs/q03
python3 java/ci/run-job .github/workflows/java.yml java-images --matrix service=dispatcher --run-id q04 --out build/ci-runs/q04
python3 java/ci/run-job .github/workflows/java.yml java-images --matrix service=stream-gateway --run-id q05 --out build/ci-runs/q05
python3 java/ci/run-job .github/workflows/java.yml java-images --matrix service=device-sim --run-id q06 --out build/ci-runs/q06
python3 java/ci/run-job .github/workflows/java.yml java-verify --run-id q02 --out build/ci-runs/q02
python3 java/ci/run-job .github/workflows/java-nightly.yml lab-matrix --run-id q07 --out build/ci-runs/q07
python3 java/ci/run-job .github/workflows/java-nightly.yml mixed-gateways --run-id q08 --out build/ci-runs/q08
python3 java/ci/run-job .github/workflows/java-nightly.yml console-e2e --run-id q09 --out build/ci-runs/q09
python3 java/ci/run-job .github/workflows/java-nightly.yml console-e2e --run-id q19 --out build/ci-runs/q19
python3 java/ci/run-job build/ci/negative/java.yml jcstress-quick --run-id qn1 --out build/ci-runs/qn1
python3 java/ci/run-job build/ci/negative/java-nightly.yml lab-matrix --run-id qn2 --out build/ci-runs/qn2
python3 -B docs/evidence/2026-12-03-java-ci-local/check.py --tree .
```

## Host and toolchain

home-ubuntu x86_64 nproc 32, 13th Gen Intel(R) Core(TM) i9-13900K, Docker 29.10.1. The machine configuration and 1-, 5- and 15-minute load averages from the twelve harness snapshots are in [host-context.txt](host-context.txt). The twelve start/end pairs matched the run records and reported successful cleanup. [Lab attempts](lab-attempts.txt)

- `setup-go: added go1.26.8 ~/Desktop/fleetrelay-java-run/tools/go/bin`
- `setup-java: added JDK 25.0.5.1 <jvm>/java-25-openjdk-amd64/bin`
- `setup-node: added node v22.23.5 build/ci/tools/node-v22.23.5-linux-x64/bin`

Actionlint 1.7.12 checked both workflow files. Its command and output are in [actionlint.txt](actionlint.txt).
