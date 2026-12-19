# Durable device journal

Across eight concurrent devices, encoding each immutable result once cut heap allocation per fresh ACK by **99.6%** and replay p99 by **48.9%**. The fresh ACK rate stayed near 177/s. The simulator still writes a complete, synced journal before acknowledging a new effect.

## Scope and method

The Go simulator commits the effect counter and idempotency result before returning an ACK. Review of the command benchmarks, recovery tests and Git history found that the older control-plane timings included the dispatcher, while this component rewrote the complete JSON map for each new command. The repository issue query returned no items. This experiment isolates simulator execution from gRPC, PostgreSQL and Redis. The Java checks below verify journal compatibility. The throughput figures apply only to the Go simulator.

| Arm | Source |
| --- | --- |
| A, original | `3daf1f8c1cff48509d8a5c8bdd52bdf75ffec720` |
| B, incremental serialization | `1fcc93ef6ffc876baf00567f48d921bb06c4a256` |
| Shared measured workload | `17c1e7e5ed058bda925f108c94cadd7f7d255ff1` |
| Adversarial trace and summary | `2ee99c06916e1d488cd007feb68e400b7f17f1d9` |

Eight concurrent simulators each open a v1 journal with 2,048 previous effects, warm up with eight new commands and two duplicates, and then wait for a forced GC. The timed phase has 192 new commands and 48 duplicates per simulator, 1,536 new and 384 duplicates total. Every fresh command pays the configured 25 ms delay. Four fresh commands and one replay per device cool down afterward. Each run closes and reopens every journal, replays the entire sequence and compares effect counts and canonical snapshots. Every timed response is checked, including its session, lease, sequence and result.

The host was an Apple M3 Pro with six performance and six efficiency cores, 36 GB RAM, local APFS, macOS 27.0.1 (26A434) and Go 1.27.1 arm64. Both revisions used `go test -c -trimpath` and GOMAXPROCS=6. Each pair ran in fresh processes on the same machine. Pairs alternated AB and BA three times. A machine-wide lock serialized the main measurements with other participating benchmarks. Background builds and tests could still run.

## Results

[All 12 runs](docs/evidence/journal-perf/mac/runs.jsonl) are included. Values are medians of six run-level measurements per arm. Quantiles use nearest ranks within a run. The last percentile is the second slowest fresh ACK and the slowest replay, so interpret both cautiously. The rate includes time spent handling duplicates. Allocations cover both delivery types divided by fresh ACKs. CV is sample standard deviation divided by the mean.

| Arm | Fresh P50 / P95 / P99 / P99.9, ms | Replay P50 / P95 / P99 / P99.9, µs | Fresh ACK/s | CV | B/fresh | Allocs/fresh | GC cycles |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| A | 44.129 / 54.936 / 61.227 / 72.717 | 16.604 / 44.104 / 123.437 / 3772.583 | 177.45 | 0.79% | 1,762,087 | 2,222.8 | 280.5 |
| B | 44.501 / 53.089 / 58.347 / 68.973 | 16.084 / 40.708 / 63.062 / 125.979 | 177.68 | 1.72% | 6,985 | 49.1 | 1 |

Both allocation volume and replay p99 fell in all six pairs. Each gives a two-sided exact sign-test p = 0.03125 under independent equiprobable signs, without adjustment across endpoints. Replay p99 had high variability, with CVs of 192% in A and 46% in B. GC pause time accumulated across each run fell from 1,769 to 8.49 ms. Fresh ACK throughput rose by just 0.13%, improving in two pairs. Fresh p50 rose 0.84% and p99 fell 4.7% in the medians. The evidence supports reduced allocation pressure more strongly than faster fresh command delivery.

## What changed

- In the original [allocation profile](docs/evidence/journal-perf/mac/pprof.txt), JSON marshaling accounted for 79.15% of sampled bytes. Direct allocations in `execute`, including the copy of the result map, accounted for another 18.99%. Allocation sampling includes setup. Only the timed counters above exclude setup, warmup and cooldown. [Both profile passes](docs/evidence/journal-perf/mac/profiles.jsonl) were excluded from timings.
- Each command ID permanently identifies one accepted result. The hypothesis was that preserving encoded entries would remove the repeated map copy and serialization cost. The simulator can encode them once per open and append each new encoded member. It still writes the complete v1 document through a synced temporary file, atomic rename and parent directory sync. It publishes the in-memory update under the existing mutex only after durable success. An ambiguous write blocks execution until restart. JSON key order can differ.
- Lower heap traffic costs a retained byte slice proportional to encoded history. Reopening defers rebuilding that slice to the first fresh command. Each snapshot still writes O(history) bytes. Under B, persistence consumed 93.65% of CPU samples. The simulator delay alone caps eight serial actors at 320 fresh ACK/s before storage or scheduling.

## Recovery and reproduction

The [ordered trace](docs/evidence/journal-perf/mac/trace.txt) covers 96 rounds and 768 responses with unusual IDs, rerouting, conflicts, invalid and expired commands, stale sessions, sequence and lease fences, and ten restarts. It matched across revisions. A separate regression showed a valid prefix with trailing data beyond the old 16 MiB reader could be accepted. The reader now checks one extra byte and the writer enforces the same bound.

The [first cross-runtime run](https://github.com/simon-jd/fleetrelay/actions/runs/50544764379/job/155960439676) exposed three mismatches. Java still accepted garbage or a NUL byte beyond the 16 MiB boundary. Revision `8c49141f8e82f8838adc0a2b26c1efe86d60abf4` checks for one excess byte before the Java JSON parser can truncate input. It also rejects oversized writes before creating a temporary file. A [targeted Linux run](https://github.com/simon-jd/fleetrelay/actions/runs/50550765584) checked all 165 original inputs and three new cases covering exact-length payloads, whitespace and overflow. The comparison retains canonical re-encoding checks on accepted rows, ownership release on failure and the documented stricter Java Unicode checks. Two additional regressions cover bounded reads and preservation of a prior snapshot on write refusal.

The [Java parity tests](java/device-sim/src/test/java/dev/fleetrelay/devicesim/JournalParityTest.java) at `4282afe1bbb4b59f8654b94845af649b88e179b5` independently replayed all eight devices, including 2,048 initial entries per device, 25 ms of work, duplicate delivery, durable restart and full replay. Their combined canonical snapshot digest matched every Go run. The [Linux check](https://github.com/simon-jd/fleetrelay/actions/runs/50551265827) also covered the 96-round rejection trace, 70 escaped IDs, and the [Go-to-Java mappings](docs/java-port/test-mapping.md). These are correctness checks. All performance comparisons above use Go.

The [Go race suite](docs/evidence/journal-perf/checks.txt), vet and command builds passed on Linux. The simulator package also passed three race runs on macOS with Go 1.26.8. Fifteen integration tests passed against disposable PostgreSQL 17.6 and Redis 8.2, including real service delivery to the simulator. The test suite includes cancellation, concurrent duplicates, corruption and persistence failure.

Use a full clone, Go, Git, tar and Python 3. The first command runs the paired workload and trace into a new directory. The final integration check requires Docker Compose, psql and unused loopback ports 15439 and 16389.

~~~bash
bash scripts/journal-perf.sh 1fcc93ef6ffc876baf00567f48d921bb06c4a256 journal-results
python3 scripts/summarize-journal.py docs/evidence/journal-perf/mac/runs.jsonl
go vet ./... && go test -race -count=1 ./... && go build ./cmd/...
COMPOSE_PROJECT_NAME=fleetrelay-journal-check sh scripts/test-integration.sh
~~~

The Go/Java comparison requires Linux amd64 for the simulator's POSIX file locks, JDK 25, Go and the Maven wrapper. The targeted command uses both implementations and the full differential table.

~~~bash
go test -race -count=1 ./cmd/device-sim
FLEETRELAY_REQUIRE_INTEGRATION=1 java/scripts/mvn -B -pl device-sim,loadgen,fleetrelay-it -am '-Dtest=Journal*Test,PythonChecksTest,TestMappingTest' -Dsurefire.failIfNoSpecifiedTests=false test
~~~

## Java PostgreSQL connection ownership

A separate [cold-pool study](docs/evidence/jdbc-cold/REPORT.md) investigated a CI timeout with idle creator threads and an unserved borrower. The Java store now rechecks pending demand on successful checkout when the pool has spare capacity. The original 1,500 ms borrow deadline, pool limits and shutdown behavior remain in force.

In six paired runs across both store thread models, 5 of 19,200 natural checkouts timed out before the change and 0 of 19,200 after it. Only two machines observed a failure. Natural timing differences were mixed. In a separate test that delayed Hikari notifications, timeouts fell from 179 to 0 in 1,536 attempts per arm, with fewer misses on all six runners. The [full store test run](https://github.com/simon-jd/fleetrelay/actions/runs/50553493553/job/155987606322) passed all 284 store cases.
