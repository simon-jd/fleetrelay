package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.Role;
import dev.fleetrelay.store.PgBounds;
import dev.fleetrelay.store.PostgresStore;
import dev.fleetrelay.store.StoreThreads;
import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.FreezingTcpProxy;
import dev.fleetrelay.testsupport.PostgresFixture;
import dev.fleetrelay.testsupport.RedisFixture;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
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
            "fleetrelay-store-expire", "fleetrelay-pg-close", "fleetrelay-pg-worker", "pg-connect-",
            "SubPoller-", "Read-Poller", "Write-Poller"); // the JDK's own pollers for virtual-thread socket I/O

    @BeforeAll
    static void requirePlatformThreadModel() {
        TestThreads.requirePlatform();
    }

    @Test
    void platformModeInventory() throws Exception {
        Path dir = Files.createDirectories(Path.of("target", "thread-model-it")).toAbsolutePath();
        int port = FreePort.ephemeral();
        Process child = startChild(dir, port, Map.of(), List.of());
        try {
            assertThat(ControlApiProcessIT.listeningPort(child.pid())).isEqualTo(port);
            checkInventory(dir, port);
        } finally {
            stopChild(child);
        }
    }

    @Test
    void durableCacheUsesPlatformHandlersAndServesWarmRowAfterDatabaseDisconnect() throws Exception {
        Path dir = Files.createDirectories(Path.of("target", "thread-model-it", "terminal-cache")).toAbsolutePath();
        try (PostgresFixture pg = PostgresFixture.open(); RedisFixture redis = RedisFixture.open();
                PostgresStore observer = PostgresStore.open(pg.dsn)) {
            String warm = seedCancelled(observer, "inventory-warm");
            String cold = seedCancelled(observer, "inventory-cold");
            assertThat(cold).isNotEqualTo(warm);
            URI db = URI.create(pg.dsn);
            var upstream = new InetSocketAddress(db.getHost() == null ? "localhost" : db.getHost(),
                    db.getPort() < 0 ? 5432 : db.getPort());
            try (FreezingTcpProxy proxy = FreezingTcpProxy.open(upstream)) {
                int port = FreePort.ephemeral();
                var env = Map.of("DATABASE_URL", TerminalCacheIT.proxyDsn(db, proxy.listenAddress().getPort()),
                        "REDIS_ADDR", redis.address);
                var flags = List.of("-D" + TerminalCommandCache.ENABLE_PROPERTY + "=true",
                        "-D" + TerminalCommandCache.SIZE_PROPERTY + "=8",
                        "-D" + DeviceListCache.TTL_PROPERTY + "=500", "-D" + PgBounds.CALL_PROPERTY + "=3000");
                Process child = startChild(dir, port, env, flags);
                try {
                    assertThat(ControlApiProcessIT.listeningPort(child.pid())).isEqualTo(port);
                    proxy.awaitClient(Duration.ofSeconds(5));
                    assertThat(RawHttp.get(port, "/readyz").status()).isEqualTo(200);
                    var before = getCommand(port, warm);
                    assertThat(before.status()).as(before.text()).isEqualTo(200);
                    assertThat(RawHttp.json("status", before)).isEqualTo("CANCELLED");
                    assertThat(RawHttp.json("command_id", before)).isEqualTo(warm);
                    assertThat(DevicesTtlCacheTest.devices(port, ControlHttpContractTest.VIEW))
                            .contains("\"device_id\":\"inventory-warm\"");
                    checkInventory(dir, port);

                    proxy.close();
                    assertThat(RedisFixture.ping(redis.address)).isEqualTo("PONG");
                    assertThat(observer.getCommand(cold).status()).isEqualTo(CommandStatus.CANCELLED);
                    assertThat(observer.getCommand(warm).status()).isEqualTo(CommandStatus.CANCELLED);
                    var ready = RawHttp.get(port, "/readyz");
                    assertThat(ready.status()).isEqualTo(503);
                    assertThat(RawHttp.json("status", ready)).isEqualTo("unavailable");
                    var miss = getCommand(port, cold);
                    assertThat(miss.status()).as(miss.text()).isEqualTo(500);
                    assertThat(miss.text()).isEqualTo(HungStoreReplyIT.STORE_ERROR);
                    var hit = getCommand(port, warm);
                    assertThat(hit.status()).as(hit.text()).isEqualTo(200);
                    assertThat(hit.body()).isEqualTo(before.body());
                    assertThat(child.isAlive()).isTrue();
                } finally {
                    stopChild(child);
                }
            }
        }
    }

    private static String seedCancelled(PostgresStore store, String device) {
        Instant now = Instant.now();
        store.registerSession(new Device(device, device, "sim", List.of("PAUSE_TASK"), null, null), "gw-a", now);
        var lease = store.acquireLease(device, "operator", Duration.ofHours(1), now);
        var request = new CreateCommandRequest("operator", Role.OPERATOR, device, lease.id(), "key-" + device,
                "PAUSE_TASK", "{}", DeliveryPolicy.QUEUE_UNTIL, now.plusSeconds(3600));
        var command = store.createCommand(request, now).command();
        store.transitionCommand(command.id(), CommandStatus.CANCELLED, device, now.plusMillis(1));
        return command.id();
    }

    private static RawHttp.Response getCommand(int port, String id) throws IOException {
        return RawHttp.get(port, "/v1/commands/" + id, ControlHttpContractTest.VIEW);
    }

    private static void stopChild(Process child) throws InterruptedException {
        child.destroy();
        if (!child.waitFor(10, TimeUnit.SECONDS)) {
            child.destroyForcibly();
            assertThat(child.waitFor(5, TimeUnit.SECONDS)).as("child stopped").isTrue();
        }
    }

    private static Process startChild(Path dir, int port, Map<String, String> environment, List<String> flags)
            throws Exception {
        Path trigger = dir.resolve("control-api.trigger");
        Path dump = dir.resolve("control-api-threads.json");
        Path done = Path.of(dump + ".done");
        Files.deleteIfExists(trigger);
        Files.deleteIfExists(dump);
        Files.deleteIfExists(done);
        Files.deleteIfExists(dir.resolve("control-api-inventory.txt"));
        String java = Path.of(System.getProperty("java.home"), "bin", "java").toString();
        List<String> command = new ArrayList<>(List.of(java));
        command.addAll(TestThreads.childJvmArgs());
        command.addAll(flags);
        command.addAll(List.of("-Dharness.trigger=" + trigger, "-Dharness.dump=" + dump,
                "-Djava.io.tmpdir=" + dir, "-cp", System.getProperty("java.class.path"),
                ThreadDumpHarness.class.getName()));
        ProcessBuilder builder = new ProcessBuilder(command);
        Map<String, String> env = builder.environment();
        env.putAll(ControlApiProcessIT.env("127.0.0.1:" + port));
        env.putAll(environment);
        env.remove("FLEETRELAY_JAVA_OPTS");
        builder.redirectErrorStream(true);
        builder.redirectOutput(dir.resolve("control-api-child.log").toFile());
        return builder.start();
    }

    private static void checkInventory(Path dir, int port) throws Exception {
        Path trigger = dir.resolve("control-api.trigger");
        Path dump = dir.resolve("control-api-threads.json");
        Path done = Path.of(dump + ".done");
        List<Socket> held = new ArrayList<>();
        try {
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
                while ((!Files.exists(done) || Files.exists(trigger)) && System.nanoTime() < until) {
                    Thread.sleep(20);
                }
                assertThat(done).as("completed thread dump").exists();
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
