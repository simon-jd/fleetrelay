Evidence for P4-9. Timings are test diagnostics, not a performance claim.
The diagnosis and the inline-close files ran on base 955426ebb9d6e34901311929f29822a82ec8ed9b, before the CloseWatch scan fix (P4-10). The files whose names start with fixed- and readyz-negative.txt ran on c24d736622ba4f5df04126b96491c4bace1cd26f, which is P4-10 on top of that base. Paths below are relative to the repository root.

- README.md: this index.
- original-readyz.txt: redacted stack from the clean-verify TimeoutException at GatewayReadyzRedisCancelIT.java:102.
- original-open-cancel.txt: redacted assertion and inline child log from OpenCancelIT.inlineCloseLeavesHikariWorkers, plus the note that the thread dump had no fleetrelay-pg-worker line.
- loaded-readyz.tsv: before the scan fix, 50 loaded runs of GatewayReadyzRedisCancelIT. Columns: run, result (pass or fail), readyz elapsed ms after client.close, ms from arming the call, direct ping-cancel elapsed ms, outcome, /proc/net/tcp line count, /proc/net/tcp6 line count.
- loaded-open.tsv: 50 loaded runs of OpenCancelIT. Columns: run, result, inline workers at join, inline workers at the post-sleep dump, inline join ms, normal-path workers at join.
- proc-scan.txt: CloseWatch-style indexOf scans of /proc/net/tcp, full table and prefixes.
- P49ProcTime.java, P49ProcScale.java: the two probes behind proc-scan.txt (full-table samples and prefixes). The commands are at the end of proc-scan.txt.
- P49Load.java: the load generator (16 busy platform threads) for every loaded run in this directory, before and after the scan fix. Same code as docs/evidence/2026-12-04-closewatch-scan/P410Load.java apart from the names.
- host.txt: machine label, kernel, CPU, memory, tool versions. No host name and no account name.
- commands.txt: the focused Maven commands and the load (16 platform threads) for the unfixed loop above.
- inline-mechanism.txt: HikariCP 7.0.2 and ThreadPoolExecutor bytecode for the first awaitTermination, the state-based release rule (left, waiting, cap), the earlier natural close and terminated-adder traces, and this round's re-run of that interleaving.
- inline-negative.txt: N-2 both variants, N-3 unfixed and fixed against the terminated adder, the fixed test with a 1 s delay between the adder stop and awaitTermination, and the previous 300 ms hold against that same delay. Command, exit code, and the failing assertion.
- inline-focused.tsv: 20 focused runs of the fixed OpenCancelIT. Columns: run, result, tests, failures, errors, workers at the dump, join ms, hold accepted, release reason, /proc/loadavg.
- inline-loaded.tsv: the next 20 runs, same columns, under 16 busy platform threads.
- inline-commands.txt: the Maven command for those 40 runs and the load.
- inline-host.txt: machine label, kernel, CPU, memory, and tool versions for that snapshot. No host name and no account name.
- fixed-loaded-readyz.tsv: after the scan fix, loaded runs of GatewayReadyzRedisCancelIT in a private copy with docs/evidence/2026-12-04-closewatch-scan/loaded-it-timing.diff applied (prints the elapsed time). Columns: run, result, readyz elapsed ms after client.close, tests, failures, errors, skipped, Maven exit code, /proc/net/tcp data rows and /proc/net/tcp6 data rows after the run, /proc/loadavg, wall seconds.
- fixed-loaded-readyz-runs.tsv: after that, loaded runs in a row of the unchanged GatewayReadyzRedisCancelIT from the tree. Columns: run, result, tests, failures, errors, skipped, Maven exit code, require-tests exit code, /proc/net/tcp and /proc/net/tcp6 data rows, /proc/loadavg, wall seconds.
- fixed-loaded-open.tsv: after that, loaded runs in a row of OpenCancelIT from the tree, same columns, plus the inline child's worker count and hold line.
- fixed-commands.txt: the commands and the load generator for the three fixed- tables.
- fixed-host.txt: java/scripts/host-state output taken during those runs, with the docker stats lines removed.
- readyz-negative.txt: N-1, two private-copy mutations that stop a departed client from cancelling the PING (CloseWatch never cancels; the servlet binds the watch to another context). Mutation diff, command, exit code, failing assertion.
