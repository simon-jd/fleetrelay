# Phase-3 verify (P3-9)

The evidence for the [phase-3 verification report](../../java-port/phase3/verification-report.md): the clean verify
of the final phase-3 tree, the pin of the test-mapping inputs, and the check that ties the report to the package
evidence. Run from the repository root:

```
python3 -B docs/evidence/2026-12-03-phase3-verify/check.py
sha256sum --quiet -c docs/evidence/2026-12-03-phase3-verify/tested-sources.sha256
```

## Tree and machine

- Tree: java-track `9794461bc2e0f7bad17b5f82a5bc1704eaf7edd3` with P3-9's uncommitted documentation changes (`git status --short` in
  `verify-summary.txt`). Code fingerprint `4dec8c48ea2e976f7bc2af753e143b2638e50415a62e0980851ac09a503b138c`, taken before and after the build: the fingerprint of the
  counted runs of P3-6, P3-7 and P3-8. P3-9 changes only `docs/` and the root `README.md`, which the fingerprint
  excludes.
- `environment.txt` is `java/scripts/host-state` taken right after the build (machine label, tool versions, load).
  The build ran through `java/scripts/mvn` (the Maven wrapper and the JDK it selects).

## Results

| Command | Exit | Result | File |
|---|---|---|---|
| `FLEETRELAY_REQUIRE_INTEGRATION=1 java/scripts/mvn -B clean verify` | 0 | BUILD SUCCESS; 155 test classes, 1228 tests, 0 failures, 0 errors, 0 skipped (surefire and failsafe XML reports, one row per class) | `verify-summary.txt` |
| `java/scripts/require-tests fleetrelay-it RealServicesDeliverCommandToSimulatorIT TestMappingTest TestMappingReportsIT` | 0 | each class ran in this build with no failure, error or skip | `require-tests.txt` |
| `TestMappingTest` (in the build above) | 0 | the checked rows of `docs/java-port/test-mapping.md` | `test-mapping-check.tsv` |
| `TestMappingReportsIT` (in the build above) | 0 | every mapped method checked against the reports of the same build | `test-mapping-reports.tsv` |
| `python3 -B docs/evidence/2026-12-03-phase3-verify/check.py` | 0 | see below | `check.py` |

`RealServicesDeliverCommandToSimulatorIT` is the integration test port of phase 2
([`2026-11-28-phase2-verify/`](../2026-11-28-phase2-verify/README.md)): it runs the same steps against the four Java
services and against the four Go services built with the race detector, in the same build.

## The pin

`tested-sources.sha256` pins the inputs of the mapping tests, the same file set as the phase-2 pin: every tracked file
of `java/fleetrelay-it`, `docs/java-port/test-mapping.md` and `java/pom.xml`. The phase-2 pin
(`docs/evidence/2026-11-28-phase2-verify/tested-sources.sha256`) is unchanged and describes its own commit.

## What check.py checks

- Every deviation id a phase-3 package doc names has a row in
  [inventory §16](../../java-port/contract-inventory.md#16-java-port-recorded-deviations-phases-2-and-3), and every
  §16 row of a phase-3 package is named by that package's doc; the §1-§15 cross-references name §16 rows.
- §2.1 states Go's 307 for `//` paths (with the Go golden and P3-10's Go captures), §1.1 has P3-5's payload
  conversion wording, and §3.1 and §4 cross-reference §16 D-24.
- Every link and `docs/` path in the report, the phase-3 index and ADR-020 resolves to a tracked file (or a directory
  of tracked files), and every `#fragment` to a heading of its target; ADR-020 links each phase-3 package doc it names
  and `docs/java-port/commit-ids.md`; the index links the report and every phase-3 package doc.
- For P3-6, P3-7 and P3-8: the one evidence directory's `check.py --summary-json` exits 0 with `ok`; the three carry
  one fingerprint, equal to this tree's and stated in the report; each `### P3-n results` table of the report equals
  the rows formatted from that summary, every number written in digits in the section's prose is a summary value, and
  the prose writes no number from zero to twenty as a word.
- The report's item table quotes, in digits, exactly the counts derived from those summaries (P3-6: the scenarios of
  the `java` lab cell and the Java image checks; the race-built runtime-matrix combinations and the Go image checks;
  P3-7: the lab cells and the failover runs), writes none of them as a word, and says "Passed" exactly when every
  cell, scenario and check of the row passed; "passed on its first attempt" holds only when every cell has one passed
  attempt and nothing is superseded.
- Every §16 row whose package or status names a phase-3 package appears in the report's behaviour-difference
  sections, every id heading a row of those tables is a §16 id (or named in a §16 status), and every test class and
  method they name is a tracked test source that declares or inherits the method; every package doc with residual
  risks is named in the report's residual-risk list.
- `verify-summary.txt` records exit 0, BUILD SUCCESS and this tree's fingerprint, its totals are the sum of its class
  rows with no failure, error or skip, the three fleetrelay-it classes ran, and the report quotes its tree, test count
  and class count; `tested-sources.sha256` lists exactly the mapping inputs.
- No `TODO(` is left in the report, the index, the inventory, the test mapping, ADR-020 or the README.

Acceptance also runs `java/scripts/evidence-complete` on the three verification evidence directories, which checks
that every counted run was published and carries this tree's fingerprint.
