package dev.fleetrelay.it;

import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.time.Duration;
import java.util.Arrays;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Stream;

/**
 * Reads {@code docs/java-port/test-mapping.md} and the Go test sources. The table this parses has the header
 * {@code | Go file | Go test | Java class | Java method | Package | Status |}; the Java class is a fully qualified
 * name and the Java method may end in a {@code [invocation]} suffix.
 */
final class TestMapping {

    static final String HEADER = "| Go file | Go test | Java class | Java method | Package | Status |";
    static final String NOT_YET_PORTED = "## Not yet ported";

    /** One table row, plus where its Java class lives. */
    record Row(String goFile, String goTest, String javaClass, String javaMethod, String pkg, String status) {

        /** The Go function name (the part before a {@code /subtest}). */
        String goFunction() {
            int slash = goTest.indexOf('/');
            return slash < 0 ? goTest : goTest.substring(0, slash);
        }

        /** The method name without a {@code [invocation]} suffix. */
        String methodName() {
            int bracket = javaMethod.indexOf('[');
            return bracket < 0 ? javaMethod : javaMethod.substring(0, bracket);
        }
    }

    /** A Go test function in a {@code _test.go} file. */
    record GoTest(String file, String name) {
    }

    /** JUnit 5 annotations that make a method a test. */
    private static final String TEST_ANNOTATION = "@(?:org\\.junit\\.jupiter\\.api\\.|org\\.junit\\.jupiter\\.params\\.)?"
            + "(?:Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate)\\b";

    /** An annotation with optional arguments (one level of nested parentheses, strings already blanked). */
    private static final String ANNOTATION = "@[\\w.]+(?:\\s*\\((?:[^()]|\\([^()]*\\))*\\))?";

    private TestMapping() {
    }

    static Path root() {
        return RealServicesDeliverCommandToSimulatorIT.repoRoot();
    }

    static String document(Path root) {
        try {
            return Files.readString(root.resolve("docs/java-port/test-mapping.md"));
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    static List<Row> rows(String doc) {
        List<Row> rows = new ArrayList<>();
        String[] lines = doc.split("\n", -1);
        int header = -1;
        for (int i = 0; i < lines.length; i++) {
            if (lines[i].strip().equals(HEADER)) {
                if (header >= 0) {
                    throw new IllegalStateException("two mapping tables");
                }
                header = i;
            }
        }
        if (header < 0) {
            throw new IllegalStateException("mapping table header not found: " + HEADER);
        }
        for (int i = header + 2; i < lines.length && lines[i].strip().startsWith("|"); i++) {
            String line = lines[i].strip();
            String[] cells = line.substring(1, line.length() - 1).split("\\|", -1);
            if (cells.length != 6) {
                throw new IllegalStateException("row " + (i + 1) + " has " + cells.length + " cells: " + line);
            }
            rows.add(new Row(clean(cells[0]), clean(cells[1]), clean(cells[2]), clean(cells[3]), clean(cells[4]),
                    clean(cells[5])));
        }
        return rows;
    }

    /** Compare all Go subtests in both directions, retaining multiplicity on the documentation side. */
    static List<String> coverageProblems(Set<GoTest> discovered, List<Row> rows) {
        List<String> problems = new ArrayList<>();
        Set<GoTest> expected = new LinkedHashSet<>();
        for (GoTest test : discovered) {
            if (test.name().contains("/")) {
                expected.add(test);
            }
        }
        Set<GoTest> documented = new LinkedHashSet<>();
        List<String> serviceMethods = new ArrayList<>();
        String serviceClass = RealServicesDeliverCommandToSimulatorIT.class.getName();
        for (Row row : rows) {
            List<String> scenarios = new ArrayList<>();
            if (row.goTest().contains("/")) {
                scenarios.add(row.goTest());
            }
            Matcher combined = Pattern.compile("Go subtests \\[([^]]+)\\]").matcher(row.status());
            if (combined.find()) {
                for (String name : combined.group(1).split(", ")) {
                    scenarios.add(row.goFunction() + "/" + name);
                }
            }
            for (String scenario : scenarios) {
                GoTest test = new GoTest(row.goFile(), scenario);
                if (!documented.add(test)) {
                    problems.add("duplicate Go subtest mapping " + test);
                }
            }
            boolean runtimeTest = row.goFile().equals("tests/integration/runtime_test.go")
                    && row.goTest().equals("TestRealServicesDeliverCommandToSimulator");
            if (runtimeTest || row.javaClass().equals(serviceClass)) {
                if (runtimeTest && row.javaClass().equals(serviceClass)) {
                    serviceMethods.add(row.javaMethod());
                } else {
                    problems.add("unexpected real-services mapping " + row);
                }
            }
        }
        if (!expected.equals(documented)) {
            problems.add("Go subtests discovered " + expected + " differ from mapped " + documented);
        }
        if (!serviceMethods.stream().sorted().toList().equals(List.of(
                "realServicesDeliverCommandToSimulator[go]", "realServicesDeliverCommandToSimulator[java]"))) {
            problems.add("expected exactly one [java] and one [go] real-services row, found " + serviceMethods);
        }
        return problems;
    }

    /** The text from {@code ## Not yet ported} to the end of the document, or {@code null}. */
    static String notYetPorted(String doc) {
        int at = doc.indexOf("\n" + NOT_YET_PORTED);
        return at < 0 ? null : doc.substring(at + 1);
    }

    private static String clean(String cell) {
        String s = cell.strip();
        if (s.length() >= 2 && s.startsWith("`") && s.endsWith("`")) {
            s = s.substring(1, s.length() - 1);
        }
        return s;
    }

    /** Use the Go parser to bind function names to files and t.Run calls to their enclosing test. */
    static Set<GoTest> goTests(Path root) throws IOException {
        Path target = Path.of("target").toAbsolutePath();
        Files.createDirectories(target);
        Path helper = Files.createTempFile(target, "discover-", ".go");
        Path output = Files.createTempFile(target, "go-tests-", ".tsv");
        try (var in = TestMapping.class.getResourceAsStream("/mapping/discover.go.txt")) {
            Files.copy(in, helper, StandardCopyOption.REPLACE_EXISTING);
            GoRaceBinaries.run(List.of("go", "run", helper.toString(), root.toString()), root, output,
                    Duration.ofMinutes(2));
            Set<GoTest> found = new LinkedHashSet<>();
            for (String line : Files.readAllLines(output)) {
                String[] fields = line.split("\t", 2);
                found.add(new GoTest(fields[0], fields[1]));
            }
            return found;
        } finally {
            Files.deleteIfExists(helper);
            Files.deleteIfExists(output);
        }
    }

    /** The test source files of {@code fqn} under {@code java/<module>/src/test/java}. */
    static List<Path> javaSources(Path root, String fqn) {
        String relative = fqn.replace('.', '/') + ".java";
        List<Path> found = new ArrayList<>();
        try (Stream<Path> modules = Files.list(root.resolve("java"))) {
            for (Path module : modules.sorted().toList()) {
                Path candidate = module.resolve("src/test/java").resolve(relative);
                if (Files.isRegularFile(candidate)) {
                    found.add(candidate);
                }
            }
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
        return found;
    }

    /**
     * Whether {@code source} declares a JUnit test method {@code name}: a {@code @Test}, {@code @ParameterizedTest},
     * {@code @RepeatedTest}, {@code @TestFactory} or {@code @TestTemplate} annotation, then only annotations and
     * modifiers, then a return type and the name. Comments, string literals and text blocks are blanked first, so a
     * call, a comment or a string that names the method does not count.
     */
    static boolean declaresTestMethod(Path source, String name) {
        try {
            return declaresTestMethod(Files.readString(source), name);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    static boolean declaresTestMethod(String text, String name) {
        String code = blankCommentsAndStrings(text);
        Pattern p = Pattern.compile(TEST_ANNOTATION + "(?:\\s*\\((?:[^()]|\\([^()]*\\))*\\))?"
                + "(?:\\s+" + ANNOTATION + ")*"
                + "\\s+(?:(?:public|protected|private|static|final|synchronized|abstract)\\s+)*"
                + "(?:<[^>]*>\\s*)?[\\w.<>\\[\\]?, ]+?\\s+" + Pattern.quote(name) + "\\s*\\(");
        return p.matcher(code).find();
    }

    /** The ValueSource of the named method, tied to its declaration via the masked source offsets. */
    static List<String> scenarioNames(Path source, String method) throws IOException {
        String text = Files.readString(source);
        String masked = blankCommentsAndStrings(text);
        Matcher declaration = Pattern.compile("@ValueSource\\s*\\(\\s*strings\\s*=\\s*\\{([^}]*)\\}\\s*\\)"
                + "\\s*(?:(?:public|protected|private|final)\\s+)*void\\s+" + Pattern.quote(method)
                + "\\s*\\(").matcher(masked);
        if (!declaration.find()) {
            return List.of();
        }
        String values = text.substring(declaration.start(1), declaration.end(1));
        return Arrays.stream(values.split(",")).map(String::strip)
                .filter(value -> value.matches("\"[a-zA-Z0-9_]+\""))
                .map(value -> value.substring(1, value.length() - 1)).toList();
    }

    /**
     * Java source with every comment, string literal, text block and char literal replaced by spaces (line breaks
     * kept), so a regex sees declarations only.
     */
    static String blankCommentsAndStrings(String src) {
        StringBuilder out = new StringBuilder(src.length());
        int i = 0;
        int n = src.length();
        while (i < n) {
            char c = src.charAt(i);
            if (c == '/' && i + 1 < n && src.charAt(i + 1) == '/') {
                while (i < n && src.charAt(i) != '\n') {
                    out.append(' ');
                    i++;
                }
            } else if (c == '/' && i + 1 < n && src.charAt(i + 1) == '*') {
                int end = src.indexOf("*/", i + 2);
                end = end < 0 ? n : end + 2;
                blank(src, i, end, out);
                i = end;
            } else if (src.startsWith("\"\"\"", i)) {
                int end = src.indexOf("\"\"\"", i + 3);
                while (end > 0 && src.charAt(end - 1) == '\\') {
                    end = src.indexOf("\"\"\"", end + 1);
                }
                end = end < 0 ? n : end + 3;
                out.append('"');
                blank(src, i + 1, end - 1, out);
                out.append('"');
                i = end;
            } else if (c == '"' || c == '\'') {
                int j = i + 1;
                while (j < n && src.charAt(j) != c && src.charAt(j) != '\n') {
                    j += src.charAt(j) == '\\' ? 2 : 1;
                }
                int end = Math.min(n, j + 1);
                out.append(c);
                blank(src, i + 1, end - 1, out);
                out.append(c);
                i = end;
            } else {
                out.append(c);
                i++;
            }
        }
        return out.toString();
    }

    private static void blank(String src, int from, int to, StringBuilder out) {
        for (int k = from; k < to; k++) {
            out.append(src.charAt(k) == '\n' ? '\n' : ' ');
        }
    }

    /** One Java class named in the {@code Java-only tests} section, with its module and optional method. */
    record JavaOnly(String module, String className, String method) {
    }

    private static final Pattern MODULE_BULLET = Pattern.compile("^- `([\\w-]+)`");
    private static final Pattern CLASS_TOKEN = Pattern.compile("\\b([A-Z][A-Za-z0-9]*(?:Test|IT|Tests|Stress))\\b"
            + "(?:\\.([a-z]\\w*))?");

    /**
     * The classes named in the bullets of the {@code ## Java-only tests} section: each bullet starts with a
     * backticked module name; every word ending in Test, IT, Tests or Stress is a class of that
     * module, and {@code Class.method} names a method.
     */
    static List<JavaOnly> javaOnly(String doc) {
        int start = doc.indexOf("\n## Java-only tests");
        if (start < 0) {
            throw new IllegalStateException("no '## Java-only tests' section");
        }
        int end = doc.indexOf("\n## ", start + 1);
        String section = doc.substring(start, end < 0 ? doc.length() : end);
        List<String> bullets = new ArrayList<>();
        for (String line : section.split("\n", -1)) {
            if (line.startsWith("- ")) {
                bullets.add(line);
            } else if (!bullets.isEmpty() && line.startsWith("  ") && !line.isBlank()) {
                bullets.set(bullets.size() - 1, bullets.get(bullets.size() - 1) + " " + line.strip());
            }
        }
        List<JavaOnly> found = new ArrayList<>();
        for (String bullet : bullets) {
            Matcher m = MODULE_BULLET.matcher(bullet);
            if (!m.find()) {
                throw new IllegalStateException("Java-only bullet without a `module`: " + bullet);
            }
            String module = m.group(1);
            String prose = bullet.substring(m.end()).replace("`", "");
            Matcher c = CLASS_TOKEN.matcher(prose);
            while (c.find()) {
                found.add(new JavaOnly(module, c.group(1), c.group(2)));
            }
        }
        return found;
    }

    /** {@code java/<module>/src/{test,main}/java/**}/{@code <simpleName>.java}. */
    static List<Path> findClass(Path root, String module, String simpleName) {
        List<Path> found = new ArrayList<>();
        for (String kind : List.of("src/test/java", "src/main/java")) {
            Path base = root.resolve("java").resolve(module).resolve(kind);
            if (!Files.isDirectory(base)) {
                continue;
            }
            try (Stream<Path> files = Files.walk(base)) {
                files.filter(f -> f.getFileName().toString().equals(simpleName + ".java")).forEach(found::add);
            } catch (IOException e) {
                throw new UncheckedIOException(e);
            }
        }
        return found;
    }

    /** {@code java/<module>/...} to the module directory name. */
    static String module(Path root, Path source) {
        return root.relativize(source).getName(1).toString();
    }
}
