# GoWire cancel on interrupt and timeout (P3-12)

Results are described in [P3-12](../../java-port/phase3/P3-12.md).

Plain text files only. No symbolic links. `python3 -B docs/evidence/2026-12-02-phase3-gowire-cancel/check.py` recomputes the results below from these files and checks them against the package doc.

| File | Content |
|---|---|
| [`original-failure-excerpt.txt`](original-failure-excerpt.txt) | Redacted Surefire excerpt of the failing acceptance run: `hangingResponseIsClosedOnTimeoutOrInterrupt` row `[2]`, `SocketTimeoutException` at line 117. Class totals: tests 14, failures 0, errors 1, skipped 0 |
| [`base-copy.diff`](base-copy.diff) | The base copy: a unified diff against the base `GoWire.java` (afb5619). It removes one line, the `HTTP.send` call, and writes that call out as JDK 25.0.5 `HttpClientImpl.send` runs it (early interrupt check, `sendAsync`, `get`, cancel and rethrow on `InterruptedException`, the same exception wrappers), with the fix's three hold points. The caller's catch blocks stay the base ones (`exchange.cancel(true)` only) |
| [`base-reproduction.txt`](base-reproduction.txt) | The three hold tests on the base copy. Exit 1. Tests 12, failures 0, errors 12, skipped 0. Every row is `SocketTimeoutException: Read timed out` at the EOF assertion, `HarnessLifecycleTest.java:218` |
| [`window-control.txt`](window-control.txt) | The window test on the base copy, changed to release the hold at once and send no response (the change is in the file). Exit 0. Tests 4, failures 0, errors 0, skipped 0 |
| [`fix-reproduction.txt`](fix-reproduction.txt) | `HarnessLifecycleTest` and `GoWireTest` on the fix. Exit 0. `HarnessLifecycleTest`: tests 26, failures 0, errors 0, skipped 0. Both classes: tests 32, failures 0, errors 0, skipped 0. Case times of the hold tests and the original hanging-response test |
| [`mutant-m1.diff`](mutant-m1.diff), [`mutant-m2.diff`](mutant-m2.diff), [`mutant-m3.diff`](mutant-m3.diff), [`mutant-m23.diff`](mutant-m23.diff), [`mutant-w.diff`](mutant-w.diff) | Five mutants of the fixed `GoWire.java`, as diffs against it |
| [`mutant-runs.txt`](mutant-runs.txt) | `HarnessLifecycleTest` on each mutant: exit, class totals, every failing row, cause and location. m1 and m2 fail the hold-before-the-read rows, m3 the hold-before-the-headers rows, m23 all twelve hold rows, w the window and hold-before-the-headers rows |
| [`rst-failure-excerpt.txt`](rst-failure-excerpt.txt) | Redacted Surefire excerpt of focused run 26 of an earlier acceptance attempt, made on the previous version of the test (before `awaitClientRead`): `hangingResponseIsClosedOnTimeoutOrInterrupt` row `[4]` (`JSON, true`) read `java.net.SocketException: Connection reset` at line 118. Class totals: tests 26, failures 0, errors 1, skipped 0 |
| [`RstChild.java`](RstChild.java), [`RegParent.java`](RegParent.java) | The reset probe (not tests of the module). `RegParent` runs `RstChild` under JDWP and stops the HTTP client's selector thread so that the client's read registration is not applied when the server writes and the caller aborts |
| [`rst-probe.txt`](rst-probe.txt) | The probe's output for the base `GoWire.java` (afb5619, no base copy) and the fix, rows `ALL` and `JSON`. Registration not applied, interrupt at once: `Connection reset` on both. Control (nothing stopped): EOF. Registration not applied, interrupt after the client has read the bytes: 42 bytes unread after 1 s, then EOF on both. One more attempt (fix, `JSON`, the last case) stopped the selector before the request went out and is kept |
| [`focused-runs.txt`](focused-runs.txt) | One line per focused run of the acceptance, `N tests=26 failures=0 errors=0 skipped=0`, for runs 1 to 30 |
| [`clean-verify.txt`](clean-verify.txt) | The strict `clean verify` of the acceptance (exit 0): one line per JUnit report with its tests, failures, errors and skips, then the totals line |
| [`host-state.txt`](host-state.txt) | `java/scripts/host-state p3-12`, with any home-directory prefix rewritten as `~` |
| [`commands.txt`](commands.txt) | The commands: base copy, reproductions, control, mutants, reset probe, focused runs, clean verify, host-state |
| [`check.py`](check.py) | Recomputes the totals and the failing rows, checks the shape of `base-copy.diff` and of each mutant diff, and checks the package doc |
| [`README.md`](README.md) | This list |

The strict `clean verify` ran on the same sources as the focused runs, the fix reproduction and the mutants' starting point: `reports=113 tests=1008 failures=0 errors=0 skipped=0` ([`clean-verify.txt`](clean-verify.txt)).
