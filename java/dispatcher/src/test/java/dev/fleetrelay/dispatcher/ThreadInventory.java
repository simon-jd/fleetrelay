package dev.fleetrelay.dispatcher;

import com.sun.management.HotSpotDiagnosticMXBean;
import java.io.IOException;
import java.lang.management.ManagementFactory;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.function.Predicate;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/**
 * A JSON thread dump ({@code HotSpotDiagnosticMXBean.dumpThreads}, which lists virtual threads too) read into one
 * entry per thread over every thread container (P5-3's thread inventory).
 */
record ThreadInventory(List<Entry> threads) {

    record Entry(String name, boolean virtual, String state, List<String> stack) {
        boolean stackContains(String text) {
            return stack.stream().anyMatch(frame -> frame.contains(text));
        }
    }

    /** Dumps this JVM's threads to {@code file} (which must not exist) and reads it. */
    static ThreadInventory dumpSelf(Path file) throws IOException {
        dumpTo(file);
        return read(file);
    }

    /** Writes this JVM's thread dump as JSON; {@code file} must not exist. */
    static void dumpTo(Path file) throws IOException {
        ManagementFactory.getPlatformMXBean(HotSpotDiagnosticMXBean.class)
                .dumpThreads(file.toAbsolutePath().toString(), HotSpotDiagnosticMXBean.ThreadDumpFormat.JSON);
    }

    static ThreadInventory read(Path file) throws IOException {
        JsonNode root = JsonMapper.builder().build().readTree(Files.readString(file));
        List<Entry> threads = new ArrayList<>();
        for (JsonNode container : root.path("threadDump").path("threadContainers")) {
            for (JsonNode thread : container.path("threads")) {
                List<String> stack = new ArrayList<>();
                for (JsonNode frame : thread.path("stack")) {
                    stack.add(frame.asString());
                }
                threads.add(new Entry(text(thread.get("name")), thread.has("virtual") && thread.get("virtual").asBoolean(),
                        text(thread.get("state")), List.copyOf(stack)));
            }
        }
        return new ThreadInventory(List.copyOf(threads));
    }

    private static String text(JsonNode node) {
        return node == null || node.isNull() ? "" : node.asString();
    }

    List<Entry> matching(Predicate<Entry> filter) {
        return threads.stream().filter(filter).toList();
    }

    List<Entry> virtualThreads() {
        return matching(Entry::virtual);
    }

    long platformCount(String prefix) {
        return threads.stream().filter(t -> !t.virtual() && t.name().startsWith(prefix)).count();
    }

    long virtualCount(String prefix) {
        return threads.stream().filter(t -> t.virtual() && t.name().startsWith(prefix)).count();
    }
}
