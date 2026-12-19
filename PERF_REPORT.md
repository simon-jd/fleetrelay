# Durable device journal

Across eight concurrent devices, encoding each immutable result once cut heap allocation per fresh ACK by **99.6%** and replay p99 by **48.9%**. The fresh ACK rate stayed near 177/s. The simulator still writes a complete, synced journal before acknowledging a new effect.

## Scope and method

The Go simulator commits the effect counter and idempotency result before returning an ACK. Review of the command benchmarks, recovery tests and Git history found that the older control-plane timings included the dispatcher, while this component rewrote the complete JSON map for each new command. The repository issue query returned no items. This experiment isolates simulator execution from gRPC, PostgreSQL and Redis. The Java migration and physical hardware are outside the measurement.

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

The [Go race suite](docs/evidence/journal-perf/checks.txt), vet and command builds passed on Linux. The simulator package also passed three race runs on macOS with Go 1.26.8. Fifteen integration tests passed against disposable PostgreSQL 17.6 and Redis 8.2, including real service delivery to the simulator. The test suite includes cancellation, concurrent duplicates, corruption and persistence failure.

Use a full clone, Go, Git, tar and Python 3. The first command runs the paired workload and trace into a new directory. The final integration check requires Docker Compose, psql and unused loopback ports 15439 and 16389.

~~~bash
bash scripts/journal-perf.sh 1fcc93ef6ffc876baf00567f48d921bb06c4a256 journal-results
python3 scripts/summarize-journal.py docs/evidence/journal-perf/mac/runs.jsonl
go vet ./... && go test -race -count=1 ./... && go build ./cmd/...
COMPOSE_PROJECT_NAME=fleetrelay-journal-check sh scripts/test-integration.sh
~~~
