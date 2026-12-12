package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.store.StoreThreads;
import dev.fleetrelay.store.ThreadModel;
import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.FreezingTcpProxy;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpResponse;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;

/**
 * P5-3 thread inventory of a platform-mode dispatcher: a child JVM serves held /readyz and /metrics requests and dumps
 * its own threads ({@link ThreadDumpHarness}). Tomcat's executor and the probe workers are the fixed platform pools,
 * no switched site is left on a virtual thread, and every virtual thread that remains is a helper or lifecycle thread
 * of the design's site table (the store and Redis I/O of {@code Ctx.call}, AM1).
 */
@Timeout(180)
class DispatcherThreadModelPlatformIT {

    /** Virtual threads that stay virtual in both modes (design section 2: D4, D5, G7, S1-S4). */
    private static final Set<String> VIRTUAL_ALLOWED = Set.of("ctx-call", "req-close", "leadership", "dispatch",
            "fleetrelay-pg-worker", "fleetrelay-store-expire", "fleetrelay-pg-close");

    private static final int HELD_READYZ = 4;
    private static final int HELD_METRICS = 4;

    @BeforeAll
    static void requirePlatformThreadModel() {
        assertThat(StoreThreads.mode()).isEqualTo(ThreadModel.PLATFORM);
    }

    @Test
    void heldProbesRunOnThePlatformPoolsAndOnlyHelpersStayVirtual(@TempDir Path dir) throws Exception {
        checkThreadModel(dir, false);
    }

    @Test
    void enabledListenerStaysVirtualWithPlatformRequestWorkers(@TempDir Path dir) throws Exception {
        checkThreadModel(dir, true);
    }

    private void checkThreadModel(Path dir, boolean listen) throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start();
                FreezingTcpProxy proxy = FreezingTcpProxy.open(upstream(db.dsn))) {
            int port = FreePort.ephemeral();
            String via = Support.retarget(db.dsn, "127.0.0.1", proxy.listenAddress().getPort());
            Process child = start(dir, via, redis.address, port, listen);
            ExecutorService clients = Executors.newVirtualThreadPerTaskExecutor();
            try {
                awaitHealthy(child, dir, port);
                if (listen) {
                    awaitSubscription(db);
                }
                proxy.freeze();
                List<CompletableFuture<HttpResponse<String>>> held = new ArrayList<>();
                for (int i = 0; i < HELD_READYZ; i++) {
                    held.add(CompletableFuture.supplyAsync(() -> Support.get(url(port, "/readyz"),
                            Duration.ofSeconds(30)), clients));
                }
                for (int i = 0; i < HELD_METRICS; i++) {
                    held.add(CompletableFuture.supplyAsync(() -> Support.get(url(port, "/metrics"),
                            Duration.ofSeconds(30)), clients));
                }
                Thread.sleep(500);
                ThreadInventory dump = requestDump(dir);
                proxy.thaw();
                for (CompletableFuture<HttpResponse<String>> reply : held) {
                    assertThat(reply.get(30, TimeUnit.SECONDS).statusCode()).isIn(200, 503);
                }

                assertThat(dump.platformCount("dispatcher-http-")).isEqualTo(StoreThreads.DISPATCHER_HTTP_THREADS);
                assertThat(dump.platformCount("dispatcher-probe-")).isEqualTo(StoreThreads.DISPATCHER_PROBE_THREADS);
                assertThat(dump.matching(t -> !t.virtual() && t.name().startsWith("dispatcher-probe-")
                        && t.stackContains("dev.fleetrelay.dispatcher.DispatcherHttp")))
                        .as("held /readyz workers on the probe pool").hasSizeGreaterThanOrEqualTo(HELD_READYZ);
                assertThat(dump.matching(t -> t.virtual() && t.name().equals("ctx-call")))
                        .as("each held store call's I/O stays on a virtual Ctx.call worker (AM1)")
                        .hasSizeGreaterThanOrEqualTo(HELD_READYZ);
                assertThat(dump.matching(t -> t.name().equals("dispatcher-listen")))
                        .hasSize(listen ? 1 : 0).allMatch(ThreadInventory.Entry::virtual);
                assertThat(dump.virtualThreads().stream().map(ThreadInventory.Entry::name)
                        .filter(name -> !VIRTUAL_ALLOWED.contains(name) && !name.startsWith("pg-connect-")
                                && !(listen && name.equals("dispatcher-listen")) && !jdkPoller(name))
                        .toList())
                        .as("virtual threads that are not helper or lifecycle threads").isEmpty();
                assertThat(dump.matching(t -> t.virtual() && t.name().isEmpty()))
                        .as("no unnamed virtual thread (the default mode's Tomcat executor)").isEmpty();
                assertThat(dump.matching(t -> t.name().equals("readyz") || t.name().equals("metrics"))).isEmpty();
                assertThat(dump.matching(t -> t.name().startsWith("tomcat-handler-") || t.name().startsWith("task-")))
                        .as("no Boot executor thread").isEmpty();
            } finally {
                clients.shutdownNow();
                proxy.thaw();
                stop(child);
            }
        }
    }

    private static void awaitSubscription(PrivateDb db) throws InterruptedException {
        // Start the challenge only after the real worker has overwritten its LISTEN with a heartbeat.
        int listenerPid = awaitListenerHeartbeat(db);
        int senderPid = db.jdbc.sql("SELECT pg_backend_pid() FROM pg_notify(?, '')")
                .param(ChildListenerWitness.CHANNEL).query(Integer.class).single();
        assertThat(HalfOpenRig.await(Instant.now().plusSeconds(10), () -> db.jdbc.sql("""
                SELECT EXISTS (SELECT 1 FROM pg_stat_activity
                    WHERE datname=current_database() AND pid=? AND application_name=?)
                """).param(listenerPid).param(ChildListenerWitness.receipt(senderPid)).query(Boolean.class).single()))
                .as("listener backend %d received the notification from backend %d", listenerPid, senderPid)
                .isPresent();
    }

    private static int awaitListenerHeartbeat(PrivateDb db) throws InterruptedException {
        long until = System.nanoTime() + Duration.ofSeconds(15).toNanos();
        do {
            List<Integer> listeners = db.jdbc.sql("""
                    SELECT pid FROM pg_stat_activity WHERE datname=current_database() AND application_name=?
                    AND state='idle' AND query='SELECT 1'
                    """).param(ChildListenerWitness.APPLICATION).query(Integer.class).list();
            if (!listeners.isEmpty()) {
                assertThat(listeners).as("one child listener after its heartbeat").hasSize(1);
                return listeners.getFirst();
            }
            Thread.sleep(50);
        } while (System.nanoTime() - until < 0);
        throw new AssertionError("child listener never completed its heartbeat");
    }

    /** The JDK's own pollers for virtual-thread socket I/O (they exist whenever a virtual thread does I/O). */
    private static boolean jdkPoller(String name) {
        return name.startsWith("SubPoller-") || name.endsWith("-Poller") || name.startsWith("Read-Poller")
                || name.startsWith("Write-Poller");
    }

    private static Process start(Path dir, String dsn, String redis, int port, boolean listen) throws Exception {
        String classpath = System.getProperty("surefire.test.class.path", System.getProperty("java.class.path"));
        List<String> command = new ArrayList<>();
        command.add(Path.of(System.getProperty("java.home"), "bin", "java").toString());
        String threads = Support.threadOpts();
        if (!threads.isEmpty()) {
            command.add(threads);
        }
        if (listen) {
            command.add("-Dfleetrelay.dispatcher.listen-notify=true");
            command.add("-Dfleetrelay.store.notify-on-create=true");
        }
        command.add("-Dfleetrelay.test.dump-dir=" + dir.toAbsolutePath());
        command.add("-Djava.io.tmpdir=" + dir.toAbsolutePath());
        command.add("-XX:ErrorFile=" + dir.toAbsolutePath().resolve("hs_err_pid%p.log"));
        command.add("-cp");
        command.add(classpath);
        command.add(ThreadDumpHarness.class.getName());
        ProcessBuilder builder = new ProcessBuilder(command);
        builder.environment().put("DATABASE_URL", dsn);
        builder.environment().put("REDIS_ADDR", redis);
        builder.environment().put("METRICS_ADDR", "127.0.0.1:" + port);
        builder.redirectErrorStream(true);
        builder.redirectOutput(dir.resolve("child.log").toFile());
        return builder.start();
    }

    private static void awaitHealthy(Process child, Path dir, int port) throws Exception {
        long end = System.nanoTime() + Duration.ofSeconds(60).toNanos();
        while (System.nanoTime() < end) {
            if (!child.isAlive()) {
                throw new AssertionError("child exited " + child.exitValue() + "\n" + log(dir));
            }
            try {
                if (Support.get(url(port, "/readyz"), Duration.ofSeconds(2)).statusCode() == 200) {
                    return;
                }
            } catch (IllegalStateException notYet) {
                // not listening yet
            }
            Thread.sleep(100);
        }
        throw new AssertionError("child not ready\n" + log(dir));
    }

    private static ThreadInventory requestDump(Path dir) throws Exception {
        Path done = dir.resolve("dump.json");
        Files.writeString(dir.resolve("dump.request"), "");
        long end = System.nanoTime() + Duration.ofSeconds(10).toNanos();
        while (!Files.exists(done)) {
            if (System.nanoTime() > end) {
                throw new AssertionError("no thread dump\n" + log(dir));
            }
            Thread.sleep(20);
        }
        return ThreadInventory.read(done);
    }

    private static void stop(Process child) throws InterruptedException {
        if (child.isAlive()) {
            child.destroy();
            if (!child.waitFor(15, TimeUnit.SECONDS)) {
                child.destroyForcibly();
                child.waitFor(10, TimeUnit.SECONDS);
            }
        }
    }

    private static String log(Path dir) {
        try {
            String text = Files.readString(dir.resolve("child.log"));
            return text.length() <= 4000 ? text : text.substring(text.length() - 4000);
        } catch (Exception e) {
            return "";
        }
    }

    private static String url(int port, String path) {
        return "http://127.0.0.1:" + port + path;
    }

    private static InetSocketAddress upstream(String dsn) {
        URI uri = URI.create(dsn);
        return new InetSocketAddress(uri.getHost(), uri.getPort());
    }
}
