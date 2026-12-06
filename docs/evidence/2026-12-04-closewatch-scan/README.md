# CloseWatch scan evidence, 2026-12-04

Diagnostics of the kernel TCP table scan in `CloseWatch`. Not a Go-versus-Java comparison. Base `955426ebb9d6e34901311929f29822a82ec8ed9b`. The result write-up is `docs/java-port/phase4/P4-10.md`. Live `/proc/net/tcp` and `/proc/net/tcp6` are not stored; the files below record line counts only.

| File | What it is |
|---|---|
| `sha.txt` | `git rev-parse HEAD` for these runs. |
| `versions.txt` | Java, Maven and kernel versions used for the runs. |
| `host-state.txt` | `java/scripts/host-state`. No host name and no account name. |
| `commands.txt` | The commands, with paths relative to the repository root, and the exit codes. |
| `scan-timings.txt` | Output of `CloseWatchScanTest` runs (column-exact scan and unbounded scan on the 20,000-row table, live-table checks), the loaded `ScanBench-v1.java` run, and the bounded live-table checks on synthetic tables of 5,000 and 40,000 data rows. |
| `ScanBench.java` | Scan timing tool: the committed `CloseWatch.findState` (by reflection), the unbounded scan from the base commit, and that scan bounded to the line; synthetic tables of the given row counts and the live tables, plus the time to read each live table. |
| `scan-bench-unloaded.txt` | `ScanBench.java 13917 20000` with no load generator. The host was not idle: other work put the load average at 40.68 when it started (first line). |
| `scan-bench-loaded.txt` | The same command while `P410Load.java` kept 16 platform threads busy. |
| `ScanBench-v1.java` | The earlier timing tool (a copy of the new scan, no line-bounded scan, 20,000 rows) that printed the loaded block in `scan-timings.txt`. |
| `P410Load.java` | CPU load generator: busy platform threads (at least 16). |
| `loaded-it-timing.diff` | The change to the private copy of `GatewayReadyzRedisCancelIT` used for the loaded runs (prints `readyz-elapsed-ms`, waits up to 5 s). |
| `loaded-readyz.tsv` | Thirty loaded runs of `GatewayReadyzRedisCancelIT` after the fix. |
| `loaded-readyz-summary.txt` | min, median, p99, max of those runs. |
| `p49-unfixed-loaded-readyz.tsv` | The fifty loaded runs from the P4-9 diagnosis, before this fix. |
| `p49-unfixed-note.txt` | Where that table comes from. |
| `p49-proc-scan.txt` | The P4-9 diagnosis scan timings (capped unbounded scans). |
| `negative-controls.txt` | N-1, N-2, N-3, N-3b and N-4, and N-1 again after review round 1: command, exit code, failing assertion. |

Percentiles in `loaded-readyz-summary.txt` and in the P4-9 summary use one index: on the sorted sample, `round((p/100)·(n−1))`. For n=30 and n=50 the p99 index is the last element, so p99 equals the maximum.
