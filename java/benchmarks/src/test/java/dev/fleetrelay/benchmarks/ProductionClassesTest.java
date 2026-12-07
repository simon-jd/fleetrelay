package dev.fleetrelay.benchmarks;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.relay.Outbound;
import dev.fleetrelay.runtime.GoHttp;
import dev.fleetrelay.runtime.GoMux;
import dev.fleetrelay.runtime.GoMuxFilter;
import java.io.IOException;
import java.net.URISyntaxException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Enumeration;
import java.util.List;
import java.util.Map;
import java.util.SortedMap;
import java.util.SortedSet;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.stream.Stream;
import java.util.zip.ZipEntry;
import java.util.zip.ZipFile;
import org.junit.jupiter.api.Test;

/**
 * The benchmarks measure the production classes, not copies (P5-4 invariant I2).
 * <ul>
 *   <li>The classes from the two application modules are loaded from this module's output directory, where the build
 *       unpacked them, and each class file there, nested classes included, is byte for byte the entry under
 *       BOOT-INF/classes of the module's executable jar (the jar the image ships). The set of unpacked files equals
 *       the set of jar entries.</li>
 *   <li>No benchmark source declares one of those classes, and every other class file in their packages was compiled
 *       from a benchmark source.</li>
 *   <li>The library classes (Outbound, GoMuxFilter and the runtime classes it calls) load from their own modules,
 *       and this module's output holds nothing in their packages.</li>
 * </ul>
 */
class ProductionClassesTest {

    /** Module, then the binary names (with slashes) of the classes the benchmarks call. */
    static final Map<String, List<String>> APPLICATION = Map.of(
            "stream-gateway", List.of("dev/fleetrelay/gateway/delivery/GoPayloadStruct",
                    "dev/fleetrelay/gateway/connect/GoStructText"),
            "device-sim", List.of("dev/fleetrelay/devicesim/CommandDigest"));

    static Path output() {
        return Path.of(System.getProperty("benchmarks.outputDirectory"));
    }

    static Path sources() {
        return Path.of(System.getProperty("benchmarks.sourceDirectory"));
    }

    static Path location(Class<?> type) throws URISyntaxException {
        return Path.of(type.getProtectionDomain().getCodeSource().getLocation().toURI());
    }

    /** {@code base}.class and {@code base}$*.class among the jar entries under BOOT-INF/classes/, by relative path. */
    static SortedMap<String, byte[]> jarClasses(ZipFile zip, String base) throws IOException {
        SortedMap<String, byte[]> found = new TreeMap<>();
        String prefix = "BOOT-INF/classes/";
        Enumeration<? extends ZipEntry> entries = zip.entries();
        while (entries.hasMoreElements()) {
            ZipEntry entry = entries.nextElement();
            String name = entry.getName();
            if (!name.startsWith(prefix)) {
                continue;
            }
            String rel = name.substring(prefix.length());
            if (rel.equals(base + ".class") || (rel.startsWith(base + "$") && rel.endsWith(".class"))) {
                found.put(rel, zip.getInputStream(entry).readAllBytes());
            }
        }
        return found;
    }

    /** The same set among the files of the output directory. */
    static SortedSet<String> outputClasses(String base) throws IOException {
        Path dir = output().resolve(base).getParent();
        String simple = base.substring(base.lastIndexOf('/') + 1);
        String pkg = base.substring(0, base.lastIndexOf('/') + 1);
        SortedSet<String> found = new TreeSet<>();
        try (Stream<Path> files = Files.list(dir)) {
            files.map(p -> p.getFileName().toString())
                    .filter(n -> n.equals(simple + ".class") || (n.startsWith(simple + "$") && n.endsWith(".class")))
                    .forEach(n -> found.add(pkg + n));
        }
        return found;
    }

    @Test
    void applicationClassesAreTheBootJarClasses() throws Exception {
        for (Map.Entry<String, List<String>> module : APPLICATION.entrySet()) {
            Path jar = Path.of(System.getProperty("benchmarks.jar." + module.getKey()));
            assertTrue(Files.isRegularFile(jar), "missing " + jar);
            try (ZipFile zip = new ZipFile(jar.toFile())) {
                for (String base : module.getValue()) {
                    SortedMap<String, byte[]> inJar = jarClasses(zip, base);
                    assertFalse(inJar.isEmpty(), base + " is not in " + jar);
                    assertEquals(inJar.keySet(), outputClasses(base), base + ": unpacked set");
                    for (Map.Entry<String, byte[]> entry : inJar.entrySet()) {
                        assertArrayEquals(entry.getValue(), Files.readAllBytes(output().resolve(entry.getKey())),
                                entry.getKey() + " differs from the jar entry");
                    }
                    Class<?> loaded = Class.forName(base.replace('/', '.'), false, getClass().getClassLoader());
                    assertEquals(output().toRealPath(), location(loaded).toRealPath(), base + " loads from elsewhere");
                }
            }
        }
    }

    @Test
    void benchmarkSourcesDeclareNoProductionClass() throws Exception {
        for (List<String> bases : APPLICATION.values()) {
            for (String base : bases) {
                assertFalse(Files.exists(sources().resolve(base + ".java")), base + " has a benchmark source");
                String pkg = base.substring(0, base.lastIndexOf('/'));
                SortedSet<String> production = new TreeSet<>();
                for (String other : bases) {
                    production.addAll(outputClasses(other));
                }
                try (Stream<Path> files = Files.list(output().resolve(pkg))) {
                    for (Path file : (Iterable<Path>) files.filter(Files::isRegularFile)::iterator) {
                        String name = file.getFileName().toString();
                        if (!name.endsWith(".class") || production.contains(pkg + "/" + name)) {
                            continue;
                        }
                        int cut = name.indexOf('$');
                        String outer = (cut < 0 ? name.substring(0, name.length() - ".class".length())
                                : name.substring(0, cut));
                        assertTrue(Files.exists(sources().resolve(pkg).resolve(outer + ".java")),
                                pkg + "/" + name + " is neither unpacked nor compiled from a benchmark source");
                    }
                }
            }
        }
    }

    @Test
    void libraryClassesLoadFromTheirModules() throws Exception {
        Path out = output().toRealPath();
        for (Class<?> type : List.of(Outbound.class, GoMuxFilter.class, GoMux.class, GoHttp.class)) {
            Path from = location(type).toRealPath();
            assertFalse(from.equals(out), type.getName() + " loads from the benchmark module");
            String module = type == Outbound.class ? "fleetrelay-relay" : "fleetrelay-runtime";
            assertTrue(from.toString().contains(module), type.getName() + " loads from " + from);
        }
        assertFalse(Files.exists(output().resolve("dev/fleetrelay/relay")), "benchmark output holds relay classes");
        assertFalse(Files.exists(output().resolve("dev/fleetrelay/runtime")), "benchmark output holds runtime classes");
    }
}
