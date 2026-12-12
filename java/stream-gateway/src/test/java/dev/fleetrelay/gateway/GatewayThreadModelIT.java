package dev.fleetrelay.gateway;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.gateway.support.DeviceStream;
import dev.fleetrelay.gateway.support.FreezingTcpProxy;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.HttpStub;
import dev.fleetrelay.gateway.support.RawWs;
import dev.fleetrelay.gateway.support.ThreadModelOpts;
import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.RedisFixture;
import fleetrelay.v1.Relay;
import io.grpc.ManagedChannel;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Stream;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import tools.jackson.databind.json.JsonMapper;

/**
 * P5-3 thread inventory of the gateway (design §5.3). The gateway runs in a child JVM ({@link GatewayThreadDumpHarness})
 * with the lab's CPU and memory ergonomics ({@code -XX:ActiveProcessorCount=1 -XX:MaxRAM=256m}, the compose file's
 * {@code cpus: 1} and {@code mem_limit: 256m}) and the image's {@code JAVA_TOOL_OPTIONS}, read from the Java Dockerfile,
 * with its temporary directory and error file moved into this test's directory. Under load (3 open Connect streams,
 * one console session with 50 watched commands, 20 {@code /readyz} calls held by a frozen control-api and a few
 * {@code /metrics} calls) the child dumps its own threads, and the test reads the child's task count from
 * {@code /proc/<pid>/task} while idle and every 10 ms under the load.
 *
 * <p>Default mode (this class, property unset): every switched site still runs on virtual threads, and no platform
 * pool of the platform mode exists. Platform mode ({@link GatewayThreadModelPlatformIT}): no switched site runs on a
 * virtual thread, the pools have the lab sizes (16 {@code grpc-pt}, 24 {@code http-pt}, 1 {@code connect-heartbeat},
 * 1 {@code ws-watch-tick}, 8 {@code ws-watch-get}), one platform {@code connect-N} per open stream, every remaining
 * virtual thread is a helper or lifecycle thread, the measured baseline B = idle tasks − 50 prestarted pool threads is
 * at most 40, and the peak under the load stays within idle + units in use + 8.
 */
@Timeout(240)
class GatewayThreadModelIT {

    static final int STREAMS = 3;
    static final int WATCHED = 50;
    static final int HELD_READYZ = 20;
    static final int METRICS = 4;

    /** Platform threads the platform mode prestarts: 16 grpc-pt + 24 http-pt + 1 heartbeat + 1 watch tick + 8 GETs. */
    static final int PRESTARTED = 16 + 24 + 1 + 1 + 8;

    /** Design §3.1: the baseline the fixed part of the pids budget assumes. */
    static final int BASELINE_B = 40;

    /** Design §3.1: the margin of the fixed part. */
    static final int MARGIN = 8;

    /**
     * Virtual threads the gateway keeps in both modes (design §2): G6 {@code ctx-call} (Ctx.call I/O workers, AM1),
     * G7 {@code req-close} (CloseWatch), G8 {@code delivery-<id>} and {@code liveness-<id>} (one loop each).
     */
    static final List<String> VIRTUAL_ALLOWED = List.of("ctx-call", "req-close", "delivery-", "liveness-");

    /** grpc-java's server container thread and its Netty boss and worker event loops (not switched sites). */
    static final Pattern NETTY_OR_CONTAINER =
            Pattern.compile("grpc-server-container-\\d+|grpc-default-(boss|worker)-ELG-\\d+-\\d+");

    /** Names of switched sites (design §2: G1–G5) and Boot's virtual Tomcat executor. */
    static final List<String> SWITCHED_PREFIXES = List.of("grpc-", "connect-", "ws-", "tomcat-handler-");

    /** Forwarded to the child gateway when the test JVM has it. */
    private static final String RECLAIM_OFF_READ_PATH = "fleetrelay.gateway.reclaim-off-read-path";

    private static RedisFixture redis;

    @BeforeAll
    static void startRedis() {
        redis = RedisFixture.open();
    }

    @AfterAll
    static void stopRedis() {
        if (redis != null) {
            redis.close();
        }
    }

    @Test
    void inventoryUnderLabLoad() throws Exception {
        inventory(false);
    }

    @Test
    void inventoryWithPooledDeviceCallbacks() throws Exception {
        inventory(true);
    }

    private void inventory(boolean pooled) throws Exception {
        boolean platform = GatewayThreads.mode() == ThreadModel.PLATFORM;
        String mode = platform ? "platform" : "virtual";
        String label = "gateway-" + mode + (pooled ? "-callback" : "");
        Path dir = Files.createDirectories(Path.of("target", "thread-model-it", label)).toAbsolutePath();
        Path trigger = dir.resolve("gateway.trigger");
        Path dump = dir.resolve("gateway-threads.json");
        Path done = Path.of(dump + ".done");
        for (Path stale : List.of(trigger, dump, done)) {
            Files.deleteIfExists(stale);
        }
        String id = "gwt" + UUID.randomUUID().toString().replace("-", "").substring(0, 10);
        int http = FreePort.ephemeral();
        int grpc = FreePort.ephemeral();
        Console console = new Console();
        List<Socket> held = new ArrayList<>();
        List<DeviceStream> streams = new ArrayList<>();
        Process child = null;
        ManagedChannel channel = null;
        RawWs ws = null;
        TaskSampler sampler = null;
        var callbacks = new CallbackLoad();
        try (HttpStub control = new HttpStub()) {
            if (pooled) control.callbacks = callbacks::received;
            control.console = console;
            control.start();
            try (FreezingTcpProxy proxy = new FreezingTcpProxy("127.0.0.1", control.port())) {
                proxy.start();
                child = startChild(dir, trigger, dump, id, http, grpc, "http://127.0.0.1:" + proxy.port(), pooled);
                long pid = child.pid();
                awaitStatus(child, http, "/readyz", 200, Duration.ofSeconds(90), dir);

                if (pooled) callbacks.warmUp(grpc, id + "-warm");

                // Idle: the gateway is ready and nothing is connected. Settle, then take the largest count of 1 s.
                Thread.sleep(3000);
                long idle = 0;
                for (int i = 0; i < 100; i++) {
                    idle = Math.max(idle, tasks(pid));
                    Thread.sleep(10);
                }
                sampler = new TaskSampler(pid);
                sampler.start();

                channel = DeviceStream.netty(grpc);
                long firstGeneration = 0;
                for (int i = 0; i < STREAMS; i++) {
                    DeviceStream stream = DeviceStream.open(channel);
                    stream.hello(id + "-dev" + i);
                    var hello = stream.awaitHello(20);
                    assertThat(hello).as("hello on stream " + i).isNotNull();
                    if (i == 0) firstGeneration = hello.getSessionGeneration();
                    streams.add(stream);
                }

                ws = RawWs.open(http);
                ws.sendText("{\"schema_version\":1,\"type\":\"authenticate\",\"payload\":{\"token\":\"dev-operator-token\"}}");
                assertThat(ws.message(10_000).opcode()).as("authenticated").isEqualTo(1);
                for (int i = 0; i < WATCHED; i++) {
                    ws.sendText("{\"schema_version\":1,\"type\":\"command.request\",\"device_id\":\"vac-1\","
                            + "\"payload\":{\"command_type\":\"PAUSE_TASK\",\"idempotency_key\":\"k-" + i + "\"}}");
                    RawWs.Message reply = ws.message(10_000);
                    assertThat(reply.opcode()).as("reply to command " + i).isEqualTo(1);
                }
                GatewayLab.waitUntil(Duration.ofSeconds(20), () -> console.watched() >= WATCHED,
                        "50 watchers polling control-api");

                proxy.arm("GET", "/readyz");
                byte[] readyz = "GET /readyz HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
                        .getBytes(StandardCharsets.US_ASCII);
                for (int i = 0; i < HELD_READYZ; i++) {
                    Socket socket = new Socket();
                    socket.connect(new InetSocketAddress("127.0.0.1", http), 3000);
                    socket.getOutputStream().write(readyz);
                    socket.getOutputStream().flush();
                    held.add(socket);
                }
                // The held calls reach the proxy within milliseconds when the child is not starved; the progress
                // is kept for the failure message.
                long heldStart = System.nanoTime();
                long heldBy = heldStart + Duration.ofSeconds(15).toNanos();
                List<String> progress = new ArrayList<>();
                int lastHeld = -1;
                while (proxy.heldCount() < HELD_READYZ && System.nanoTime() < heldBy) {
                    int now = proxy.heldCount();
                    if (now != lastHeld) {
                        progress.add(now + "@" + (System.nanoTime() - heldStart) / 1_000_000 + "ms");
                        lastHeld = now;
                    }
                    Thread.sleep(20);
                }
                long heldMs = (System.nanoTime() - heldStart) / 1_000_000;
                if (proxy.heldCount() < HELD_READYZ) {
                    String stacks;
                    try {
                        stacks = stackSummary(dumpThreads(trigger, dump, done));
                    } catch (Throwable dumpFailed) {
                        stacks = "(no dump: " + dumpFailed + ")";
                    }
                    String diag = "readyz calls held downstream: " + proxy.heldCount() + " of " + HELD_READYZ
                            + " after " + heldMs + " ms; progress " + progress + "; host TCP table lines "
                            + tcpTableLines() + "; clients got " + answers(held) + "; child stacks:\n" + stacks;
                    Files.writeString(dir.resolve("held-failure.txt"), diag);
                    throw new AssertionError(diag + "\nchild log " + dir.resolve("gateway-child.log"));
                }
                for (int i = 0; i < METRICS; i++) {
                    assertThat(httpStatus(http, "/metrics")).as("/metrics").isEqualTo(200);
                }

                if (pooled) {
                    callbacks.send(streams.getFirst(), "held", id + "-dev0", firstGeneration);
                    callbacks.receipt("held").get(3, TimeUnit.SECONDS);
                }
                List<Map<String, Object>> threads = dumpThreads(trigger, dump, done);
                Thread.sleep(200);
                sampler.stop();
                long peak = sampler.peak();
                if (pooled) {
                    assertThat(threads).as("G6 waiting for the held device callback").anyMatch(t ->
                            isVirtual(t) && name(t).equals("ctx-call")
                                    && String.valueOf(t.get("stack")).contains("gateway.connect.CallbackPool"));
                    assertThat(named(threads, "callback-io")).as("gateway HTTP/1.1 event loop")
                            .hasSize(1).noneMatch(GatewayThreadModelIT::isVirtual);
                    callbacks.release.complete(null);
                    callbacks.send(streams.getFirst(), "after", id + "-dev0", firstGeneration);
                    callbacks.receipt("after").get(3, TimeUnit.SECONDS);
                }
                String summary = summarize(mode, threads, idle, peak) + "readyz_held_after_ms=" + heldMs
                        + " progress=" + progress + "\nhost_tcp_table_lines=" + tcpTableLines() + "\n"
                        + (pooled ? callbacks.summary() : "");
                Files.writeString(dir.resolve("gateway-inventory.txt"), summary);
                System.out.print(summary);

                assertThat(console.watched()).as("watched commands").isGreaterThanOrEqualTo(WATCHED);
                assertThat(threads).as("format check: the dump marks the delivery loop virtual")
                        .anyMatch(t -> name(t).startsWith("delivery-") && isVirtual(t));
                assertThat(named(threads, "delivery-reclaim-" + id)).as("one claim thread, with its property only")
                        .hasSize(Boolean.getBoolean(RECLAIM_OFF_READ_PATH) ? 1 : 0)
                        .allMatch(GatewayThreadModelIT::isVirtual);
                if (platform) {
                    assertPlatform(threads, idle, peak);
                } else {
                    assertDefault(threads);
                }
            }
        } finally {
            callbacks.release.complete(null);
            for (Socket socket : held) {
                closeQuietly(socket);
            }
            if (ws != null) {
                try {
                    ws.close();
                } catch (IOException ignored) {
                    // Closing anyway.
                }
            }
            for (DeviceStream stream : streams) {
                stream.cancel();
            }
            if (channel != null) {
                channel.shutdownNow();
                channel.awaitTermination(5, TimeUnit.SECONDS);
            }
            if (sampler != null) {
                sampler.stop();
            }
            if (child != null) {
                child.destroy();
                if (!child.waitFor(20, TimeUnit.SECONDS)) {
                    child.destroyForcibly();
                    child.waitFor(10, TimeUnit.SECONDS);
                }
            }
        }
    }

    private static final class CallbackLoad {
        private final Map<String, CompletableFuture<Socket>> received = new ConcurrentHashMap<>();
        final CompletableFuture<Void> release = new CompletableFuture<>();

        CompletableFuture<Socket> receipt(String id) {
            return received.computeIfAbsent("/v1/commands/" + id + "/ack", key -> new CompletableFuture<>());
        }

        void received(String path, Socket peer) throws IOException {
            if (!received.computeIfAbsent(path, key -> new CompletableFuture<>()).complete(peer)) {
                throw new IOException("duplicate callback: " + path);
            }
            if (path.equals("/v1/commands/held/ack")) {
                try {
                    release.get(5, TimeUnit.SECONDS);
                } catch (Exception failure) {
                    throw new IOException("held callback was not released", failure);
                }
            }
        }

        void send(DeviceStream stream, String id, String device, long generation) {
            stream.send(DeviceStream.ack(id, device, Relay.AckResult.ACK_RESULT_SUCCEEDED, generation));
        }

        void warmUp(int grpc, String device) throws Exception {
            ManagedChannel channel = DeviceStream.netty(grpc);
            DeviceStream stream = DeviceStream.open(channel);
            try {
                stream.hello(device);
                long generation = stream.awaitHello(20).getSessionGeneration();
                send(stream, "warm-a", device, generation);
                Socket first = receipt("warm-a").get(3, TimeUnit.SECONDS);
                send(stream, "warm-b", device, generation);
                assertThat(receipt("warm-b").get(3, TimeUnit.SECONDS)).isSameAs(first);
                stream.halfClose();
                var status = stream.awaitStatus(5);
                assertThat(status).isNotNull();
                assertThat(status.getCode()).isEqualTo(io.grpc.Status.Code.UNKNOWN);
                assertThat(status.getDescription()).isEqualTo("EOF");
            } finally {
                stream.cancel();
                channel.shutdownNow();
                channel.awaitTermination(5, TimeUnit.SECONDS);
            }
        }

        String summary() {
            return "warm_callbacks=2 warm_peer=" + receipt("warm-a").join().getRemoteSocketAddress()
                    + " held_callback_in_dump=true held_callback_followed_by_ack=true\n";
        }
    }

    private static void assertDefault(List<Map<String, Object>> threads) {
        assertThat(named(threads, "connect-heartbeat")).as("one virtual heartbeat per stream")
                .hasSize(STREAMS).allMatch(GatewayThreadModelIT::isVirtual);
        assertThat(threads.stream().filter(t -> name(t).matches("connect-\\d+")).toList())
                .as("one virtual session thread per stream").hasSize(STREAMS)
                .allMatch(GatewayThreadModelIT::isVirtual);
        assertThat(threads.stream().filter(t -> name(t).startsWith("ws-writer-")).toList())
                .as("one virtual console writer").hasSize(1).allMatch(GatewayThreadModelIT::isVirtual);
        assertThat(threads.stream().filter(t -> name(t).startsWith("ws-watch-")).toList())
                .as("one virtual watcher thread per watched command").hasSize(WATCHED)
                .allMatch(GatewayThreadModelIT::isVirtual);
        assertThat(threads.stream().filter(t -> name(t).startsWith("tomcat-handler-")).toList())
                .as("the held /readyz calls run on Boot's virtual Tomcat threads")
                .hasSizeGreaterThanOrEqualTo(HELD_READYZ).allMatch(GatewayThreadModelIT::isVirtual);
        assertThat(threads).as("gRPC callback threads (G1's grpc-vt-N), when present, are virtual")
                .filteredOn(t -> name(t).startsWith("grpc-vt-")).allMatch(GatewayThreadModelIT::isVirtual);
        assertThat(threads).as("every other grpc-* thread is grpc-java's server container or a Netty event loop,"
                        + " platform in both modes (design §2)")
                .filteredOn(t -> name(t).startsWith("grpc-") && !name(t).startsWith("grpc-vt-"))
                .allMatch(t -> !isVirtual(t) && NETTY_OR_CONTAINER.matcher(name(t)).matches());
        assertThat(threads).as("no pool of the platform mode exists")
                .noneMatch(t -> name(t).startsWith("grpc-pt-") || name(t).startsWith("http-pt-")
                        || name(t).equals("ws-watch-tick") || name(t).startsWith("ws-watch-get-"))
                .noneMatch(t -> name(t).equals("connect-heartbeat") && !isVirtual(t));
    }

    private static void assertPlatform(List<Map<String, Object>> threads, long idle, long peak) {
        List<String> virtual = threads.stream().filter(GatewayThreadModelIT::isVirtual)
                .filter(t -> !isJdkPoller(t)).map(GatewayThreadModelIT::name).toList();
        assertThat(virtual).as("virtual threads in platform mode (the JDK's own I/O sub-pollers left out)")
                .noneMatch(String::isEmpty)
                .noneMatch(n -> SWITCHED_PREFIXES.stream().anyMatch(n::startsWith))
                .allMatch(n -> VIRTUAL_ALLOWED.stream().anyMatch(n::startsWith));
        assertPool(threads, "grpc-pt-", 16);
        assertPool(threads, "http-pt-", 24);
        assertPool(threads, "ws-watch-get-", 8);
        assertThat(named(threads, "connect-heartbeat")).as("one shared heartbeat scheduler").hasSize(1)
                .noneMatch(GatewayThreadModelIT::isVirtual);
        assertThat(named(threads, "ws-watch-tick")).as("one shared watch tick scheduler").hasSize(1)
                .noneMatch(GatewayThreadModelIT::isVirtual);
        assertThat(threads.stream().filter(t -> name(t).matches("connect-\\d+")).toList())
                .as("one platform session thread per open stream").hasSize(STREAMS)
                .noneMatch(GatewayThreadModelIT::isVirtual);
        assertThat(threads.stream().filter(t -> name(t).startsWith("ws-writer-")).toList())
                .as("one platform console writer").hasSize(1).noneMatch(GatewayThreadModelIT::isVirtual);
        assertThat(threads).as("no thread per watcher")
                .noneMatch(t -> name(t).startsWith("ws-watch-") && !name(t).equals("ws-watch-tick")
                        && !name(t).startsWith("ws-watch-get-"));
        long measuredB = idle - PRESTARTED;
        assertThat(measuredB).as("measured baseline B = idle tasks %d - %d prestarted", idle, PRESTARTED)
                .isLessThanOrEqualTo(BASELINE_B);
        int units = STREAMS + 1;
        assertThat(peak).as("peak tasks under load (idle %d + %d units in use + margin %d)", idle, units, MARGIN)
                .isLessThanOrEqualTo(idle + units + MARGIN);
    }

    private static void assertPool(List<Map<String, Object>> threads, String prefix, int size) {
        assertThat(threads.stream().filter(t -> name(t).startsWith(prefix)).toList())
                .as(prefix + "* platform threads").hasSize(size).noneMatch(GatewayThreadModelIT::isVirtual);
    }

    private static List<Map<String, Object>> named(List<Map<String, Object>> threads, String name) {
        return threads.stream().filter(t -> name(t).equals(name)).toList();
    }

    private static String summarize(String mode, List<Map<String, Object>> threads, long idle, long peak) {
        long virtual = threads.stream().filter(GatewayThreadModelIT::isVirtual).count();
        Map<String, Long> virtualByName = new java.util.TreeMap<>();
        Map<String, Long> platformByName = new java.util.TreeMap<>();
        for (Map<String, Object> t : threads) {
            String key = name(t).replaceAll("\\d+$", "N").replaceAll("-[0-9a-f]{8,}.*$", "-ID");
            (isVirtual(t) ? virtualByName : platformByName).merge(key, 1L, Long::sum);
        }
        return "mode=" + mode + "\n"
                + "idle_tasks=" + idle + "\n"
                + "measured_B=" + (idle - PRESTARTED) + " (idle - " + PRESTARTED + "; meaningful in platform mode)\n"
                + "peak_tasks=" + peak + "\n"
                + "threads_in_dump=" + threads.size() + " virtual=" + virtual + "\n"
                + "platform_by_name=" + platformByName + "\n"
                + "virtual_by_name=" + virtualByName + "\n";
    }

    /** The same load and budgets with the claims on their own thread. */
    @Test
    void inventoryWithClaimsOffTheReadPath() throws Exception {
        String previous = System.getProperty(RECLAIM_OFF_READ_PATH);
        System.setProperty(RECLAIM_OFF_READ_PATH, "true");
        try {
            inventoryUnderLabLoad();
        } finally {
            if (previous == null) {
                System.clearProperty(RECLAIM_OFF_READ_PATH);
            } else {
                System.setProperty(RECLAIM_OFF_READ_PATH, previous);
            }
        }
    }

    // ------------------------------------------------------------------ child JVM

    private static Process startChild(Path dir, Path trigger, Path dump, String id, int http, int grpc,
            String controlUrl, boolean pooled) throws IOException {
        String java = Path.of(System.getProperty("java.home"), "bin", "java").toString();
        List<String> command = new ArrayList<>(List.of(java, "-XX:ActiveProcessorCount=1", "-XX:MaxRAM=256m"));
        if (pooled) command.add("-Dfleetrelay.gateway.callback-keepalive=true");
        String option = ThreadModelOpts.option();
        if (!option.isEmpty()) {
            command.add(option);
        }
        if (Boolean.getBoolean(RECLAIM_OFF_READ_PATH)) {
            command.add("-D" + RECLAIM_OFF_READ_PATH + "=true");
        }
        command.addAll(List.of("-Dharness.trigger=" + trigger, "-Dharness.dump=" + dump,
                "-cp", System.getProperty("java.class.path"), GatewayThreadDumpHarness.class.getName()));
        ProcessBuilder builder = new ProcessBuilder(command);
        Map<String, String> env = builder.environment();
        env.clear();
        env.put("LC_ALL", "C.UTF-8");
        env.put("JAVA_TOOL_OPTIONS", imageToolOptions(dir));
        env.put("GATEWAY_ID", id);
        env.put("REDIS_ADDR", redis.address);
        env.put("HTTP_ADDR", "127.0.0.1:" + http);
        env.put("GRPC_ADDR", "127.0.0.1:" + grpc);
        env.put("CONTROL_API_URL", controlUrl);
        env.put("INTERNAL_SHARED_TOKEN", "dev-internal-only");
        env.put("DEV_OPERATOR_TOKEN", "dev-operator-token");
        env.put("DEV_VIEWER_TOKEN", "dev-viewer-token");
        builder.redirectErrorStream(true);
        builder.redirectOutput(dir.resolve("gateway-child.log").toFile());
        return builder.start();
    }

    /**
     * The image's {@code JAVA_TOOL_OPTIONS} (the one {@code ENV} line of the Java Dockerfile that defines it), with
     * {@code -XX:ErrorFile} and {@code -Djava.io.tmpdir} pointed at {@code dir}, so a crash leaves no file outside this
     * test's directory.
     *
     * <p>Exactly one {@code ENV JAVA_TOOL_OPTIONS="..."} line has a value without {@code ${}: that is the image's
     * options. The variant targets may add more {@code ENV JAVA_TOOL_OPTIONS} lines, but each must be in the same quoted
     * form and start its value with {@code ${JAVA_TOOL_OPTIONS}} (an append, not a second definition); any other line
     * fails.
     */
    static String imageToolOptions(Path dir) throws IOException {
        Path dockerfile = Path.of("..", "..", "deploy", "docker", "java-service.Dockerfile");
        return imageToolOptions(Files.readString(dockerfile), dockerfile.toString(), dir);
    }

    static String imageToolOptions(String dockerfileText, String name, Path dir) {
        Pattern quoted = Pattern.compile("ENV JAVA_TOOL_OPTIONS=\"([^\"]*)\"");
        Matcher lines = Pattern.compile("(?mi)^[ \\t]*ENV[ \\t]+JAVA_TOOL_OPTIONS\\b.*$").matcher(dockerfileText);
        List<String> literal = new ArrayList<>();
        while (lines.find()) {
            String line = lines.group();
            Matcher m = quoted.matcher(line);
            assertThat(m.matches()).as("ENV JAVA_TOOL_OPTIONS line in quoted form in " + name + ": " + line).isTrue();
            String value = m.group(1);
            if (value.contains("${")) {
                assertThat(value).as("ENV JAVA_TOOL_OPTIONS line that appends in " + name + ": " + line)
                        .startsWith("${JAVA_TOOL_OPTIONS}");
            } else {
                literal.add(value);
            }
        }
        assertThat(literal).as("one JAVA_TOOL_OPTIONS line without ${ in " + name).hasSize(1);
        String options = literal.get(0);
        List<String> out = new ArrayList<>();
        boolean errorFile = false;
        boolean tmpdir = false;
        for (String token : options.trim().split("\\s+")) {
            if (token.startsWith("-XX:ErrorFile=")) {
                out.add("-XX:ErrorFile=" + dir.resolve("hs_err_pid%p.log"));
                errorFile = true;
            } else if (token.startsWith("-Djava.io.tmpdir=")) {
                out.add("-Djava.io.tmpdir=" + dir);
                tmpdir = true;
            } else {
                out.add(token);
            }
        }
        assertThat(errorFile && tmpdir).as("the image's options name an error file and a tmpdir").isTrue();
        return String.join(" ", out);
    }

    private static long tasks(long pid) {
        try (Stream<Path> entries = Files.list(Path.of("/proc", Long.toString(pid), "task"))) {
            return entries.count();
        } catch (IOException | RuntimeException gone) {
            return -1;
        }
    }

    /** Reads {@code /proc/<pid>/task} every 10 ms on a platform thread of the test JVM and keeps the largest count. */
    private static final class TaskSampler {
        private final long pid;
        private final AtomicLong peak = new AtomicLong();
        private final AtomicBoolean stop = new AtomicBoolean();
        private Thread thread;

        TaskSampler(long pid) {
            this.pid = pid;
        }

        void start() {
            thread = Thread.ofPlatform().daemon().name("task-sampler").start(() -> {
                while (!stop.get()) {
                    long n = tasks(pid);
                    peak.accumulateAndGet(n, Math::max);
                    try {
                        Thread.sleep(10);
                    } catch (InterruptedException interrupted) {
                        return;
                    }
                }
            });
        }

        void stop() throws InterruptedException {
            stop.set(true);
            if (thread != null) {
                thread.join(2000);
            }
        }

        long peak() {
            return peak.get();
        }
    }

    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> dumpThreads(Path trigger, Path dump, Path done) throws Exception {
        Files.deleteIfExists(done);
        Files.writeString(trigger, "");
        long until = System.nanoTime() + Duration.ofSeconds(30).toNanos();
        while (!Files.exists(done)) {
            assertThat(System.nanoTime() < until).as("thread dump written").isTrue();
            Thread.sleep(20);
        }
        Map<String, Object> root = (Map<String, Object>) JsonMapper.builder().build()
                .readValue(Files.readString(dump), Map.class).get("threadDump");
        List<Map<String, Object>> all = new ArrayList<>();
        for (Object container : (List<Object>) root.get("threadContainers")) {
            all.addAll((List<Map<String, Object>>) ((Map<String, Object>) container).get("threads"));
        }
        return all;
    }

    private static String name(Map<String, Object> thread) {
        Object name = thread.get("name");
        return name == null ? "" : name.toString();
    }

    /**
     * The JDK's own virtual I/O sub-poller threads ({@code SubPoller-N}, started by {@code sun.nio.ch.Poller} for
     * virtual-thread socket I/O): not service code and the same in both modes. Recognised by name and by the JDK's
     * sub-poller loop in the stack, so a service thread that merely takes the name is not excused.
     */
    @SuppressWarnings("unchecked")
    static boolean isJdkPoller(Map<String, Object> thread) {
        Object stack = thread.get("stack");
        List<Object> frames = stack instanceof List<?> list ? (List<Object>) list : List.of();
        return isVirtual(thread) && name(thread).matches("SubPoller-\\d+")
                && frames.stream().map(String::valueOf)
                        .anyMatch(f -> f.startsWith("java.base/sun.nio.ch.Poller.subPollerLoop("));
    }

    static boolean isVirtual(Map<String, Object> thread) {
        Object virtual = thread.get("virtual");
        return Boolean.TRUE.equals(virtual) || "true".equals(virtual);
    }

    // ------------------------------------------------------------------ HTTP

    private static void awaitStatus(Process child, int port, String path, int status, Duration bound, Path dir)
            throws Exception {
        long until = System.nanoTime() + bound.toNanos();
        int last = -1;
        while (System.nanoTime() < until) {
            assertThat(child.isAlive()).as("child alive; log " + dir.resolve("gateway-child.log")).isTrue();
            try {
                last = httpStatus(port, path);
                if (last == status) {
                    return;
                }
            } catch (IOException notYet) {
                // Not listening yet.
            }
            Thread.sleep(100);
        }
        throw new AssertionError(path + " did not answer " + status + " (last " + last + ")");
    }

    private static int httpStatus(int port, String path) throws IOException {
        try (Socket socket = new Socket()) {
            socket.connect(new InetSocketAddress("127.0.0.1", port), 2000);
            socket.setSoTimeout(5000);
            socket.getOutputStream().write(("GET " + path + " HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
                    .getBytes(StandardCharsets.US_ASCII));
            socket.getOutputStream().flush();
            InputStream in = socket.getInputStream();
            byte[] head = in.readNBytes(12);
            String line = new String(head, StandardCharsets.US_ASCII);
            if (!line.startsWith("HTTP/1.1 ")) {
                throw new IOException("bad status line " + line);
            }
            in.readAllBytes();
            return Integer.parseInt(line.substring(9, 12));
        }
    }

    /** What each held client has received so far (diagnostics for a readyz call that was not held). */
    private static List<String> answers(List<Socket> sockets) {
        List<String> out = new ArrayList<>();
        for (Socket socket : sockets) {
            try {
                socket.setSoTimeout(50);
                byte[] buffer = new byte[200];
                int n = socket.getInputStream().read(buffer);
                out.add(n < 0 ? "EOF" : new String(buffer, 0, n, StandardCharsets.ISO_8859_1).replace("\r\n", " | "));
            } catch (java.net.SocketTimeoutException waiting) {
                out.add("(nothing)");
            } catch (IOException failure) {
                out.add(failure.toString());
            }
        }
        return out;
    }

    /** Lines of the kernel TCP tables a CloseWatch in this network namespace reads on every poll. */
    private static long tcpTableLines() {
        long lines = 0;
        for (String table : List.of("/proc/net/tcp", "/proc/net/tcp6")) {
            try (Stream<String> all = Files.lines(Path.of(table))) {
                lines += all.count();
            } catch (IOException | RuntimeException unreadable) {
                // Not on Linux, or not readable: leave it out.
            }
        }
        return lines;
    }

    /** Thread count per name pattern and, for request-path threads, the top frames with how many threads share them. */
    @SuppressWarnings("unchecked")
    private static String stackSummary(List<Map<String, Object>> threads) {
        Map<String, Long> byName = new java.util.TreeMap<>();
        Map<String, Long> tops = new java.util.TreeMap<>();
        for (Map<String, Object> t : threads) {
            String key = name(t).replaceAll("\\d+$", "N") + (isVirtual(t) ? "(v)" : "");
            byName.merge(key, 1L, Long::sum);
            String n = name(t);
            if (n.startsWith("tomcat-handler-") || n.startsWith("http-pt-") || n.equals("req-close")
                    || n.equals("ctx-call")) {
                Object stack = t.get("stack");
                List<Object> frames = stack instanceof List<?> list ? (List<Object>) list : List.of();
                String top = String.join(" < ", frames.stream().limit(4).map(String::valueOf).toList());
                tops.merge(n.replaceAll("\\d+$", "N") + ": " + top, 1L, Long::sum);
            }
        }
        StringBuilder out = new StringBuilder("threads by name ").append(byName).append('\n');
        tops.forEach((top, count) -> out.append(count).append(" x ").append(top).append('\n'));
        return out.toString();
    }

    private static void closeQuietly(Socket socket) {
        try {
            socket.close();
        } catch (IOException ignored) {
            // Already closed.
        }
    }

    // ------------------------------------------------------------------ control-api stub

    /** Commands are created PENDING_TRANSPORT and stay so, far from expiry: every watcher keeps polling. */
    private static final class Console
            implements java.util.function.Function<HttpStub.ConsoleRequest, HttpStub.ConsoleResponse> {
        private final AtomicInteger commands = new AtomicInteger();
        private final Map<String, AtomicInteger> gets = new ConcurrentHashMap<>();

        int watched() {
            return gets.size();
        }

        @Override
        public HttpStub.ConsoleResponse apply(HttpStub.ConsoleRequest request) {
            String path = request.path();
            if ("POST".equals(request.method()) && path.equals("/v1/commands")) {
                return HttpStub.ConsoleResponse.ok(201, command("cmd-" + commands.incrementAndGet()));
            }
            if ("GET".equals(request.method()) && path.startsWith("/v1/commands/")) {
                String id = path.substring("/v1/commands/".length());
                gets.computeIfAbsent(id, k -> new AtomicInteger()).incrementAndGet();
                return HttpStub.ConsoleResponse.ok(200, command(id));
            }
            return null;
        }

        private static String command(String id) {
            String far = "2031-01-01T00:00:00Z";
            return "{\"command_id\":\"" + id + "\",\"idempotency_key\":\"k-" + id + "\",\"operator_id\":\"dev-operator\","
                    + "\"device_id\":\"vac-1\",\"device_sequence\":1,\"lease_id\":\"lease-1\",\"lease_epoch\":1,"
                    + "\"command_type\":\"PAUSE_TASK\",\"payload\":{},\"delivery_policy\":\"QUEUE_UNTIL\","
                    + "\"expires_at\":\"" + far + "\",\"status\":\"PENDING_TRANSPORT\",\"created_at\":\"" + far
                    + "\",\"updated_at\":\"" + far + "\"}";
        }
    }
}
