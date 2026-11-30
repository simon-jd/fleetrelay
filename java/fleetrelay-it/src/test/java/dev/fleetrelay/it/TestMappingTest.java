package dev.fleetrelay.it;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.it.TestMapping.GoTest;
import dev.fleetrelay.it.TestMapping.JavaOnly;
import dev.fleetrelay.it.TestMapping.Row;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Set;
import java.util.stream.Collectors;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.api.Test;

/**
 * Invariant I4 of P2-10, executable. {@code docs/java-port/test-mapping.md} maps every Go test function of the
 * repository (found by {@code go test}'s naming and directory rules) to a JUnit test method that exists; every Go
 * subtest it names is a {@code t.Run} name in that Go file; every class its {@code Java-only tests} section names
 * exists in the module it is listed under; and its {@code Not yet ported} section names no Go test. Writes the
 * checked list to {@code target/test-mapping-check.tsv} (copied into the phase-2 evidence directory).
 */
class TestMappingTest {

    @Test
    void everyGoTestHasAnExistingJavaCounterpartAndNoneIsUnported() throws IOException {
        Path root = TestMapping.root();
        String doc = TestMapping.document(root);
        List<Row> rows = TestMapping.rows(doc);
        Set<GoTest> allNames = TestMapping.goTests(root);
        Set<GoTest> goTests = allNames.stream().filter(t -> !t.name().contains("/")).collect(Collectors.toSet());
        assertThat(goTests).as("Go test functions found").isNotEmpty();

        List<String> problems = TestMapping.coverageProblems(allNames, rows);
        for (GoTest go : goTests) {
            boolean mapped = rows.stream().anyMatch(r -> r.goFile().equals(go.file())
                    && r.goFunction().equals(go.name()) && !r.javaClass().isEmpty() && !r.javaMethod().isEmpty());
            if (!mapped) {
                problems.add("unmapped Go test " + go.file() + " " + go.name());
            }
        }

        StringBuilder tsv = new StringBuilder("kind\tgo_file\tgo_test\tgo_found\tjava_class\tjava_source"
                + "\tjava_method\tmethod_found\tpackage\n");
        for (Row r : rows) {
            boolean goFound = allNames.contains(new GoTest(r.goFile(), r.goTest()));
            if (!goFound) {
                problems.add("row names a Go test that does not exist: " + r.goFile() + " " + r.goTest());
            }
            List<Path> sources = TestMapping.javaSources(root, r.javaClass());
            String source = sources.size() == 1 ? root.relativize(sources.get(0)).toString() : "";
            boolean methodFound = sources.size() == 1
                    && TestMapping.declaresTestMethod(sources.get(0), r.methodName());
            if (methodFound && r.goTest().contains("/")) {
                String scenario = r.goTest().substring(r.goTest().indexOf('/') + 1);
                methodFound = r.javaMethod().equals(r.methodName() + "[" + scenario + "]")
                        && TestMapping.scenarioNames(sources.get(0), r.methodName()).contains(scenario);
            }
            if (sources.size() != 1) {
                problems.add("Java class " + r.javaClass() + " has " + sources.size() + " test sources");
            } else if (!methodFound) {
                problems.add("no JUnit test method " + r.methodName() + " declared in " + source);
            }
            if (!r.status().startsWith("pass")) {
                problems.add("status of " + r.goTest() + " is not pass: " + r.status());
            }
            tsv.append(String.join("\t", "table", r.goFile(), r.goTest(), Boolean.toString(goFound), r.javaClass(),
                    source, r.javaMethod(), Boolean.toString(methodFound), r.pkg())).append('\n');
        }

        List<JavaOnly> javaOnly = TestMapping.javaOnly(doc);
        assertThat(javaOnly).as("classes in the Java-only section").hasSizeGreaterThan(50);
        for (JavaOnly j : javaOnly) {
            List<Path> found = TestMapping.findClass(root, j.module(), j.className());
            String source = found.size() == 1 ? root.relativize(found.get(0)).toString() : "";
            boolean methodFound = j.method() == null
                    || (found.size() == 1 && TestMapping.declaresTestMethod(found.get(0), j.method()));
            if (found.size() != 1) {
                problems.add("Java-only class " + j.className() + " has " + found.size() + " sources in java/"
                        + j.module());
            } else if (!methodFound) {
                problems.add("Java-only method " + j.className() + "." + j.method() + " not declared in " + source);
            }
            tsv.append(String.join("\t", "java-only", "", "", "", j.className(), source,
                    j.method() == null ? "" : j.method(), Boolean.toString(methodFound), j.module())).append('\n');
        }

        String notYetPorted = TestMapping.notYetPorted(doc);
        if (notYetPorted == null) {
            problems.add("no '" + TestMapping.NOT_YET_PORTED + "' section");
        } else {
            if (notYetPorted.contains("_test.go")) {
                problems.add("'" + TestMapping.NOT_YET_PORTED + "' still names a _test.go file");
            }
            for (GoTest go : goTests) {
                if (notYetPorted.matches("(?s).*\\b" + go.name() + "\\b.*")) {
                    problems.add("'" + TestMapping.NOT_YET_PORTED + "' still names " + go.name());
                }
            }
        }

        Path out = Path.of("target", "test-mapping-check.tsv");
        Files.createDirectories(out.getParent());
        Files.writeString(out, tsv.toString());
        assertThat(problems).isEmpty();
        assertThat(rows.stream().map(Row::goFunction).distinct().count()).isEqualTo(goTests.size());
    }

    @Test
    void parserReadsTheTableAndTheSections() {
        String doc = String.join("\n",
                "# x", "",
                TestMapping.HEADER,
                "|---|---|---|---|---|---|",
                "| a/b_test.go | TestX/sub | dev.fleetrelay.it.GoWireTest | `emptyBodyIsEof[1]` | P2-10 | pass |",
                "", "## Java-only tests", "",
                "- `fleetrelay-it` (P2-10): GoWireTest (`go-fixtures/x`), TestMappingTest.parserReadsTheTableAndTheSections,",
                "  `TestMappingReportsIT`.",
                "", TestMapping.NOT_YET_PORTED, "", "None.", "");
        List<Row> rows = TestMapping.rows(doc);
        assertThat(rows).singleElement().satisfies(r -> {
            assertThat(r.goFunction()).isEqualTo("TestX");
            assertThat(r.methodName()).isEqualTo("emptyBodyIsEof");
        });
        assertThat(TestMapping.javaOnly(doc)).containsExactly(
                new JavaOnly("fleetrelay-it", "GoWireTest", null),
                new JavaOnly("fleetrelay-it", "TestMappingTest", "parserReadsTheTableAndTheSections"),
                new JavaOnly("fleetrelay-it", "TestMappingReportsIT", null));
        assertThat(TestMapping.notYetPorted(doc)).startsWith(TestMapping.NOT_YET_PORTED).doesNotContain("_test.go");
    }

    @Test
    void discoversUnnamedParametersAndOnlySubtestsOfTheirOwnParent(@TempDir Path root) throws IOException {
        Files.writeString(root.resolve("sample_test.go"), """
                package sample
                import "testing"
                func TestA(t *testing.T) { t.Run("only_here", func(t *testing.T) {}) }
                func TestB( tt  *testing.T ) {}
                func Test_c(x *testing.T) {}
                func Test(t *testing.T) {}
                func TestUnmapped(*testing.T) {}
                func Testlower(t *testing.T) {}
                func TestMain(m *testing.M) {}
                func BenchmarkD(b *testing.B) {}
                """);
        assertThat(TestMapping.goTests(root)).extracting(GoTest::name)
                .containsExactlyInAnyOrder("TestA", "TestA/only_here", "TestB", "Test_c", "Test", "TestUnmapped");
    }

    @Test
    void unmappedConstantSubtestIsReportedAndDynamicNameRequiresInspection(@TempDir Path root) throws IOException {
        Path source = root.resolve("extra_test.go");
        String sample = """
                package sample
                import "testing"
                func TestExtra(t *testing.T) {
                    const additional = "constant_case"
                    t.Run(additional, func(t *testing.T) {})
                }
                """;
        Files.writeString(source, sample);
        assertThat(TestMapping.coverageProblems(TestMapping.goTests(root), List.of()))
                .anySatisfy(problem -> assertThat(problem).contains("extra_test.go", "TestExtra/constant_case"));
        Files.writeString(source, sample.replace("t.Run(additional", "t.Run(t.Name() + additional"));
        assertThatThrownBy(() -> TestMapping.goTests(root)).isInstanceOf(IOException.class)
                .hasMessageContaining("extra_test.go:5:").hasMessageContaining("unresolved t.Run name in TestExtra");
    }

    @Test
    void onlyAnnotatedDeclarationsCountAsTestMethods() {
        String java = String.join("\n",
                "class X {",
                "    @Test",
                "    void declared() {}",
                "    @ParameterizedTest(name = \"[{0}] (x)\")",
                "    @EnumSource(Set.class)",
                "    public void parameterized(Set s) throws Exception {}",
                "    void helper() { notDeclared(); }",
                "    // void inComment() {}",
                "    /* @Test void inBlockComment() {} */",
                "    String s = \"@Test void inString() {\";",
                "    String t = \"\"\"",
                "        @Test",
                "        void inTextBlock() {}",
                "        \"\"\";",
                "    @Test @Timeout(5) static void staticTest() {}",
                "}");
        assertThat(TestMapping.declaresTestMethod(java, "declared")).isTrue();
        assertThat(TestMapping.declaresTestMethod(java, "parameterized")).isTrue();
        assertThat(TestMapping.declaresTestMethod(java, "staticTest")).isTrue();
        for (String absent : List.of("helper", "notDeclared", "inComment", "inBlockComment", "inString",
                "inTextBlock", "noSuchMethod")) {
            assertThat(TestMapping.declaresTestMethod(java, absent)).as(absent).isFalse();
        }
    }

    @Test
    void raceCheckIsAByteSearch() {
        byte[] log = new byte[] {(byte) 0xFF, 'x', '\n', (byte) 0xC0};
        assertThat(RealServicesDeliverCommandToSimulatorIT.raceReported(log)).isFalse();
        byte[] race = ("ÿþ==================\nWARNING: DATA RACE\nRead at").getBytes(
                java.nio.charset.StandardCharsets.ISO_8859_1);
        assertThat(RealServicesDeliverCommandToSimulatorIT.raceReported(race)).isTrue();
        assertThat(RealServicesDeliverCommandToSimulatorIT.raceReported("WARNING: DATA RAC".getBytes(
                java.nio.charset.StandardCharsets.US_ASCII))).isFalse();
    }
}
