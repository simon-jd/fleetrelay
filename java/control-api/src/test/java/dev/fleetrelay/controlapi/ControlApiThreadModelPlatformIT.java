package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.store.StoreThreads;
import dev.fleetrelay.testsupport.FreePort;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.json.JsonMapper;

/**
 * P5-3 thread inventory of control-api in platform mode: the service runs in a child JVM ({@link ThreadDumpHarness})
 * with 20 requests held inside their handlers (each blocked reading a body that never completes), and the child dumps
 * its own threads. No virtual Tomcat thread exists, Tomcat's pool is exactly
 * {@value StoreThreads#CONTROL_API_TOMCAT_THREADS} platform daemon threads {@code http-pt-N}, the held requests run on
 * them, and every remaining virtual thread is a helper or lifecycle thread of the design's site table.
 */
class ControlApiThreadModelPlatformIT {

    static final int HELD = 20;

    /** Virtual threads control-api keeps in both modes (design §2: C2, C3, Ctx.call, CloseWatch, store helpers). */
    static final List<String> VIRTUAL_ALLOWED = List.of("readyz", "redis-trydial", "ctx-call", "req-close",
            "fleetrelay-store-expire", "fleetrelay-pg-close", "fleetrelay-pg-worker", "pg-connect-");

    @BeforeAll
    static void requirePlatformThreadModel() {
        TestThreads.requirePlatform();
    }

    @Test
    void platformModeInventory() throws Exception {
        Path dir = Files.createDirectories(Path.of("target", "thread-model-it")).toAbsolutePath();
        Path trigger = dir.resolve("control-api.trigger");
        Path dump = dir.resolve("control-api-threads.json");
        Path done = Path.of(dump + ".done");
        Files.deleteIfExists(trigger);
        Files.deleteIfExists(dump);
        Files.deleteIfExists(done);
        int port = FreePort.ephemeral();
        String java = Path.of(System.getProperty("java.home"), "bin", "java").toString();
        List<String> command = new ArrayList<>(List.of(java));
        command.addAll(TestThreads.childJvmArgs());
        command.addAll(List.of("-Dharness.trigger=" + trigger, "-Dharness.dump=" + dump,
                "-Djava.io.tmpdir=" + dir, "-cp", System.getProperty("java.class.path"),
                ThreadDumpHarness.class.getName()));
        ProcessBuilder builder = new ProcessBuilder(command);
        Map<String, String> env = builder.environment();
        env.putAll(ControlApiProcessIT.env("127.0.0.1:" + port));
        env.remove("FLEETRELAY_JAVA_OPTS");
        builder.redirectErrorStream(true);
        builder.redirectOutput(dir.resolve("control-api-child.log").toFile());
        Process child = builder.start();
        List<Socket> held = new ArrayList<>();
        try {
            assertThat(ControlApiProcessIT.listeningPort(child.pid())).isEqualTo(port);
            for (int i = 0; i < HELD; i++) {
                Socket socket = new Socket(InetAddress.getByName("127.0.0.1"), port);
                held.add(socket);
                OutputStream out = socket.getOutputStream();
                out.write(("POST /v1/sessions HTTP/1.1\r\nHost: x\r\n"
                        + "X-FleetRelay-Internal-Token: dev-internal-only\r\nContent-Type: application/json\r\n"
                        + "Content-Length: 100\r\n\r\n{\"device\":")
                        .getBytes(StandardCharsets.US_ASCII));
                out.flush();
            }
            Map<String, Object> threadDump = null;
            long until = System.nanoTime() + Duration.ofSeconds(30).toNanos();
            while (System.nanoTime() < until) {
                Files.deleteIfExists(done);
                Files.writeString(trigger, "");
                while (!Files.exists(done) && System.nanoTime() < until) {
                    Thread.sleep(20);
                }
                threadDump = JsonMapper.builder().build().readValue(Files.readString(dump), Map.class);
                if (heldInHandlers(threads(threadDump)) >= HELD) {
                    break;
                }
                Thread.sleep(200);
            }
            List<Map<String, Object>> threads = threads(threadDump);
            assertThat(heldInHandlers(threads)).as("held requests running in a handler on http-pt threads")
                    .isEqualTo(HELD);
            List<String> virtual = threads.stream().filter(ControlApiThreadModelPlatformIT::isVirtual)
                    .map(t -> (String) t.get("name")).toList();
            assertThat(virtual).as("virtual threads").noneMatch(n -> n.startsWith("tomcat-handler-"))
                    .noneMatch(String::isEmpty)
                    .allMatch(n -> VIRTUAL_ALLOWED.stream().anyMatch(n::startsWith));
            List<Map<String, Object>> pool = threads.stream()
                    .filter(t -> ((String) t.get("name")).startsWith("http-pt-")).toList();
            assertThat(pool).as("Tomcat pool threads").hasSize(StoreThreads.CONTROL_API_TOMCAT_THREADS)
                    .noneMatch(ControlApiThreadModelPlatformIT::isVirtual);
            Files.writeString(dir.resolve("control-api-inventory.txt"), "held=" + heldInHandlers(threads)
                    + " http-pt=" + pool.size() + " virtual=" + virtual + " threads=" + threads.size() + "\n");
        } finally {
            for (Socket socket : held) {
                socket.close();
            }
            child.destroy();
            if (!child.waitFor(10, TimeUnit.SECONDS)) {
                child.destroyForcibly();
                child.waitFor(5, TimeUnit.SECONDS);
            }
        }
    }

    @SuppressWarnings("unchecked")
    static List<Map<String, Object>> threads(Map<String, Object> threadDump) {
        List<Map<String, Object>> all = new ArrayList<>();
        Map<String, Object> root = (Map<String, Object>) threadDump.get("threadDump");
        for (Object container : (List<Object>) root.get("threadContainers")) {
            all.addAll((List<Map<String, Object>>) ((Map<String, Object>) container).get("threads"));
        }
        return all;
    }

    static boolean isVirtual(Map<String, Object> thread) {
        return Boolean.TRUE.equals(thread.get("virtual"));
    }

    @SuppressWarnings("unchecked")
    static long heldInHandlers(List<Map<String, Object>> threads) {
        Set<String> marker = Set.of("dev.fleetrelay.controlapi.ControlRouter",
                "dev.fleetrelay.controlapi.ControlFilter");
        return threads.stream()
                .filter(t -> ((String) t.get("name")).startsWith("http-pt-"))
                .filter(t -> ((List<String>) t.getOrDefault("stack", List.of())).stream()
                        .anyMatch(frame -> marker.stream().anyMatch(frame::contains)))
                .count();
    }
}
