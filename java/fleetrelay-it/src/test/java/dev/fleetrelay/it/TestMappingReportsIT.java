package dev.fleetrelay.it;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.it.TestMapping.Row;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import javax.xml.parsers.DocumentBuilderFactory;
import org.junit.jupiter.api.Test;
import org.w3c.dom.Element;
import org.w3c.dom.NodeList;

/**
 * Backs the {@code pass} status of every row of {@code docs/java-port/test-mapping.md} with results of the current
 * Maven session. {@code fleetrelay.build.start} is the session start ({@code maven.build.timestamp}, set by this
 * module's Failsafe configuration); a report or evidence file older than that is rejected, so stale output from an
 * earlier or partial build never counts.
 *
 * <ul>
 *   <li>Rows of other modules: {@code java/<module>/target/{surefire,failsafe}-reports/TEST-<class>.xml} must have
 *       test cases of the method, none failed, errored or skipped. A method listed with {@code [invocation]}
 *       suffixes must have at least as many cases as it has rows (the reports number invocations, they do not name
 *       them). The reactor reaches this module after every module the table names: they are dependencies of the
 *       four services this module depends on.</li>
 *   <li>This module's rows ({@code RealServicesDeliverCommandToSimulatorIT [java]} and {@code [go]}): Failsafe
 *       runs the classes of this module in alphabetical order, so that test has finished in this JVM before this
 *       class starts. Its per-invocation file {@code target/it-evidence/RealServicesDeliverCommandToSimulatorIT-
 *       <invocation>.tsv} must be from this session and say {@code passed true}. The JUnit report itself is checked
 *       by {@code java/scripts/require-tests fleetrelay-it RealServicesDeliverCommandToSimulatorIT}.</li>
 * </ul>
 * Writes {@code target/test-mapping-reports.tsv}.
 */
class TestMappingReportsIT {

    @Test
    void everyMappedJavaTestPassedInThisMavenSession() throws Exception {
        String start = System.getProperty("fleetrelay.build.start");
        assertThat(start).as("fleetrelay.build.start (set by Failsafe; run through Maven)").isNotBlank();
        Instant buildStart = Instant.parse(start);
        Path root = TestMapping.root();
        List<Row> rows = TestMapping.rows(TestMapping.document(root));
        Map<String, Integer> rowsPerMethod = new LinkedHashMap<>();
        for (Row r : rows) {
            rowsPerMethod.merge(r.javaClass() + "#" + r.methodName(), 1, Integer::sum);
        }
        List<String> problems = TestMapping.coverageProblems(TestMapping.goTests(root), rows);
        StringBuilder tsv = new StringBuilder("java_class\tjava_method\tsource_of_result\tcases\trows\tall_passed\n");
        for (Row r : rows) {
            List<Path> sources = TestMapping.javaSources(root, r.javaClass());
            if (sources.size() != 1) {
                problems.add("no single source for " + r.javaClass());
                continue;
            }
            String module = TestMapping.module(root, sources.get(0));
            if (module.equals("fleetrelay-it")) {
                checkOwnRow(root, r, buildStart, problems, tsv);
                continue;
            }
            Path report = null;
            for (String kind : List.of("surefire-reports", "failsafe-reports")) {
                Path candidate = root.resolve("java").resolve(module).resolve("target").resolve(kind)
                        .resolve("TEST-" + r.javaClass() + ".xml");
                if (Files.isRegularFile(candidate)) {
                    report = candidate;
                }
            }
            if (report == null) {
                problems.add("no report for " + r.javaClass() + " in java/" + module + "/target (run the reactor)");
                continue;
            }
            if (olderThan(report, buildStart)) {
                problems.add("stale report " + root.relativize(report) + " (older than " + buildStart + ")");
                continue;
            }
            int cases = 0;
            boolean passed = true;
            NodeList testcases = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(report.toFile())
                    .getElementsByTagName("testcase");
            String method = r.methodName();
            for (int i = 0; i < testcases.getLength(); i++) {
                Element testcase = (Element) testcases.item(i);
                String name = testcase.getAttribute("name");
                if (!(name.equals(method) || name.startsWith(method + "(") || name.startsWith(method + "["))) {
                    continue;
                }
                cases++;
                for (String bad : List.of("failure", "error", "skipped")) {
                    if (testcase.getElementsByTagName(bad).getLength() > 0) {
                        passed = false;
                    }
                }
            }
            if (r.javaMethod().contains("[")) {
                List<String> expected = rows.stream()
                        .filter(row -> row.javaClass().equals(r.javaClass()) && row.methodName().equals(method))
                        .map(Row::javaMethod).toList();
                List<String> declared = TestMapping.scenarioNames(sources.get(0), method).stream()
                        .map(name -> method + "[" + name + "]").toList();
                if (declared.isEmpty() || !expected.stream().sorted().toList().equals(declared.stream().sorted().toList())
                        || cases != declared.size()) {
                    passed = false;
                }
            }
            int needed = rowsPerMethod.get(r.javaClass() + "#" + method);
            if (cases == 0 || !passed || cases < needed) {
                problems.add(r.javaClass() + "." + method + ": " + cases + " cases for " + needed + " rows, passed="
                        + passed);
            }
            tsv.append(String.join("\t", r.javaClass(), r.javaMethod(), root.relativize(report).toString(),
                    Integer.toString(cases), Integer.toString(needed), Boolean.toString(passed))).append('\n');
        }
        Path out = Path.of("target", "test-mapping-reports.tsv");
        Files.createDirectories(out.getParent());
        Files.writeString(out, tsv.toString());
        assertThat(problems).isEmpty();
    }

    private static void checkOwnRow(Path root, Row r, Instant buildStart, List<String> problems, StringBuilder tsv)
            throws Exception {
        String m = r.javaMethod();
        int open = m.indexOf('[');
        if (!r.javaClass().equals(RealServicesDeliverCommandToSimulatorIT.class.getName()) || open < 0
                || !m.endsWith("]")) {
            problems.add("unexpected fleetrelay-it row " + r.javaClass() + "." + m);
            return;
        }
        String invocation = m.substring(open + 1, m.length() - 1);
        Path file = Path.of("target", "it-evidence", "RealServicesDeliverCommandToSimulatorIT-" + invocation + ".tsv")
                .toAbsolutePath();
        boolean passed = false;
        if (!Files.isRegularFile(file)) {
            problems.add("no evidence for " + m + " at " + file);
        } else if (olderThan(file, buildStart)) {
            problems.add("stale evidence for " + m + " (older than " + buildStart + ")");
        } else {
            List<String> lines = Files.readAllLines(file);
            passed = lines.contains("set\t" + invocation) && lines.contains("passed\ttrue");
            if (!passed) {
                problems.add(m + " did not pass in this session: " + file);
            }
        }
        tsv.append(String.join("\t", r.javaClass(), m, root.relativize(file).toString(), passed ? "1" : "0", "1",
                Boolean.toString(passed))).append('\n');
    }

    /** Whether the file was last written before the build started, compared at whole seconds. */
    private static boolean olderThan(Path file, Instant buildStart) throws java.io.IOException {
        long modified = Files.getLastModifiedTime(file).toInstant().getEpochSecond();
        return modified < buildStart.getEpochSecond();
    }
}
