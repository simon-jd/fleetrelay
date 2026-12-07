# CloseWatch shared poller evidence, 2026-12-07

Diagnostics of the shared `CloseWatch` poller (P5-14). Not a Go-versus-Java comparison and not a phase-5 measurement. Base `b644d3c62b67f7893e4d0d4eb03dcd6f8e8e71c5`. The write-up is `docs/java-port/phase5/P5-14.md`.

| File | What it is |
|---|---|
| `sha.txt` | Base commit of these runs. |
| `sources.sha256` | sha256 of the base and the new `CloseWatch.java` the cost runs were compiled from. |
| `versions.txt` | Java, strace and kernel versions, Maven, and `net.ipv4.tcp_child_ehash_entries`. |
| `commands.txt` | Compile, probe and trace commands, with paths relative to the repository root. |
| `host-state-run1-before.txt`, `host-state-run1-after.txt`, `host-state-run2-before.txt`, `host-state-run2-after.txt` | `java/scripts/host-state` before and after each set of cost runs. No host name and no account name. |
| `cost-run1-cpu.txt`, `cost-run2-cpu.txt` | `CloseWatchCostProbe` output, three base/new pairs per set: JVM CPU time over a 10 s window with 20 watched loopback connections and `-XX:ActiveProcessorCount=1`. |
| `cost-run1-reads.txt`, `cost-run2-reads.txt` | Opens of `/proc/net/tcp` and `/proc/net/tcp6` inside the probe's window, per version. Set 1 traced without `--seccomp-bpf` (strace stopped the JVM at every system call), set 2 with it. |
| `cost-run<n>-strace-base.txt.gz`, `cost-run<n>-strace-new.txt.gz` | The traced `openat` lines of `/proc/net/tcp*` (pid, epoch timestamp, call), other lines removed. |
| `cost-run<n>-strace-probe-base.txt`, `cost-run<n>-strace-probe-new.txt` | The probe's own output in the traced runs (window bounds used for the count). |
| `negative-controls.txt` | N-0 (unmutated copy), N-1 to N-5 and the extra controls N-3a, N-3b, N-5b and N-T: mutation, command, exit code, failing assertion. A third set adds N-5c, N-5d, N-5e and runs of N-5 and N-0 limited to one or two processors. |

The probe is `java/fleetrelay-runtime/src/test/java/dev/fleetrelay/runtime/CloseWatchCostProbe.java`. The tests are `CloseWatchPollerTest` in the same directory.
