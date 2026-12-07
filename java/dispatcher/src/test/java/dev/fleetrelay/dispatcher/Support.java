package dev.fleetrelay.dispatcher;

import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandAttempt;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.DeadlineResolution;
import dev.fleetrelay.core.model.Delivery;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.core.model.Lease;
import dev.fleetrelay.core.model.OutboxItem;
import dev.fleetrelay.core.model.PrepareResult;
import dev.fleetrelay.core.model.RetryCandidate;
import dev.fleetrelay.core.model.Role;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.store.OutboxStats;
import dev.fleetrelay.store.PostgresStore;
import dev.fleetrelay.testsupport.ManagedProcess;
import dev.fleetrelay.testsupport.PostgresFixture;
import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.regex.Pattern;

/** Shared fixtures for the dispatcher tests. Package-visible on purpose. */
final class Support {

    private Support() {}

    static Path repoRoot() {
        return PostgresFixture.migrationsDir().getParent();
    }

    /** Boot-jar launcher written by {@code java/scripts/java-bin}. The package phase has already built the jar. */
    static Path launcher() throws IOException, InterruptedException {
        Path root = repoRoot();
        Path out = root.resolve("build/p24-java-bin");
        Files.createDirectories(out);
        Process process = new ProcessBuilder(root.resolve("java/scripts/java-bin").toString(), "--out",
                out.toString())
                .directory(root.toFile())
                .redirectErrorStream(true)
                .redirectOutput(out.resolve("java-bin.out").toFile())
                .start();
        if (process.waitFor() != 0) {
            throw new IllegalStateException("java-bin exited " + process.exitValue());
        }
        return out.resolve("dispatcher");
    }

    /**
     * The test JVM's {@code -Dfleetrelay.threads} as a child JVM option, or {@code ""} when the test JVM does not have
     * it, so a Java child runs in the thread model of the execution that started it (P5-3).
     */
    static String threadOpts() {
        String value = System.getProperty("fleetrelay.threads");
        return value == null ? "" : "-Dfleetrelay.threads=" + value;
    }

    /** {@code opts} (may be {@code null} or empty) followed by {@link #threadOpts()}; {@code null} stays {@code null} when there is nothing to forward. */
    static String withThreadOpts(String opts) {
        String threads = threadOpts();
        if (threads.isEmpty()) {
            return opts;
        }
        return opts == null || opts.isEmpty() ? threads : opts + " " + threads;
    }

    /** Adds {@link #threadOpts()} to a Java child's {@code FLEETRELAY_JAVA_OPTS} when the test JVM has the property. */
    static Map<String, String> forwardThreads(Map<String, String> env) {
        String merged = withThreadOpts(env.get("FLEETRELAY_JAVA_OPTS"));
        if (merged != null) {
            env.put("FLEETRELAY_JAVA_OPTS", merged);
        }
        return env;
    }

    static void sleep(Duration d) {
        try {
            Thread.sleep(d.toMillis());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException(e);
        }
    }

    static String tail(ManagedProcess process) {
        try {
            String text = Files.readString(process.logFile());
            return text.length() <= 4000 ? text : text.substring(text.length() - 4000);
        } catch (IOException e) {
            return "";
        }
    }

    /** Waits until the process has exited. A survivor is stopped and the call throws. */
    static int awaitExit(ManagedProcess process, Duration bound) {
        long end = System.nanoTime() + bound.toNanos();
        while (process.alive() && System.nanoTime() < end) {
            sleep(Duration.ofMillis(30));
        }
        if (process.alive()) {
            process.stop(Duration.ofSeconds(2));
            throw new IllegalStateException("process still alive\n" + tail(process));
        }
        process.close();
        return process.exitCode();
    }

    static HttpResponse<String> get(String url, Duration timeout) {
        HttpClient client = HttpClient.newBuilder().connectTimeout(Duration.ofMillis(500)).build();
        HttpRequest request = HttpRequest.newBuilder(URI.create(url)).timeout(timeout).GET().build();
        try {
            return client.send(request, HttpResponse.BodyHandlers.ofString());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException(e);
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
    }

    /** Rewrites the host and port of a {@code postgres://} URL and keeps the user, path and query. */
    static String retarget(String dsn, String host, int port) {
        URI uri = URI.create(dsn);
        try {
            return new URI(uri.getScheme(), uri.getUserInfo(), host, port, uri.getPath(), uri.getRawQuery(), null)
                    .toASCIIString();
        } catch (java.net.URISyntaxException e) {
            throw new IllegalArgumentException(dsn, e);
        }
    }

    static String presenceJson(String gateway, String instance, long generation) {
        return "{\"gateway_id\":\"" + gateway + "\",\"gateway_instance\":\"" + instance
                + "\",\"session_id\":\"s\",\"generation\":" + generation + "}";
    }

    /**
     * A registered device, an hour lease and one command. {@code command.created} is still unpublished.
     * The first session is on {@code gw-a}, matching {@code testutil.Command}.
     */
    static Command seedCommand(PostgresStore store, Instant now, Duration expiresIn) {
        DeviceSession first = store.registerSession(
                new Device(UUID.randomUUID().toString(), "", "sim", List.of("PAUSE_TASK"), null, null), "gw-a", now);
        Lease lease = store.acquireLease(first.deviceId(), "alice", Duration.ofHours(1), now);
        return store.createCommand(new CreateCommandRequest("alice", Role.OPERATOR, first.deviceId(), lease.id(),
                UUID.randomUUID().toString(), "PAUSE_TASK", "{}", DeliveryPolicy.REQUIRE_ONLINE,
                now.plus(expiresIn)), now).command();
    }

    static DeviceSession registerGateway(PostgresStore store, Command command, String gateway, Instant now) {
        return store.registerSession(
                new Device(command.deviceId(), "", "sim", List.of("PAUSE_TASK"), null, null), gateway, now);
    }

    static final class NoopRedis implements RedisOps {
        @Override
        public String get(String key) {
            return null;
        }

        @Override
        public String xadd(String stream, long maxLen, Map<String, String> fields) {
            return "0-0";
        }

        @Override
        public void ping() {}

        @Override
        public void close() {}
    }

    static final class NoopLead implements Leadership {
        @Override
        public void check() {}

        @Override
        public void close() {}
    }

    /** Delegates every call. Tests override the one method they want to break. */
    static class ForwardingStore implements DispatchStore {
        final DispatchStore real;

        ForwardingStore(DispatchStore real) {
            this.real = real;
        }

        ForwardingStore() {
            this.real = null;
        }

        private DispatchStore real() {
            if (real == null) {
                throw new UnsupportedOperationException();
            }
            return real;
        }

        @Override
        public void ping() {
            real().ping();
        }

        @Override
        public List<OutboxItem> claimOutbox(int limit) {
            return real().claimOutbox(limit);
        }

        @Override
        public void markOutboxPublished(String id, Instant now) {
            real().markOutboxPublished(id, now);
        }

        @Override
        public boolean deliveryCurrent(Delivery delivery, Instant now) {
            return real().deliveryCurrent(delivery, now);
        }

        @Override
        public PrepareResult prepareOutboxCommand(String id, Instant now) {
            return real().prepareOutboxCommand(id, now);
        }

        @Override
        public CommandAttempt createAttempt(String id, String gateway, long generation, Instant routed,
                Instant deadline) {
            return real().createAttempt(id, gateway, generation, routed, deadline);
        }

        @Override
        public List<RetryCandidate> listRetryCandidates(Instant now, int limit) {
            return real().listRetryCandidates(now, limit);
        }

        @Override
        public DeadlineResolution resolveAttemptDeadline(String id, int maxAttempts, Instant now) {
            return real().resolveAttemptDeadline(id, maxAttempts, now);
        }

        @Override
        public boolean deferOutbox(OutboxItem item, Duration delay) {
            return real().deferOutbox(item, delay);
        }

        @Override
        public OutboxStats outboxStats() {
            return real().outboxStats();
        }
    }

    /**
     * Whole-body {@code /metrics} pattern. The age is {@code [0-9]+\.[0-9]{6}} and every other byte is the golden
     * template for these counts.
     */
    static String metricsAgePattern(long pending, long waiting) {
        String template = MetricsText.exposition(new OutboxStats(pending, waiting, 0.0));
        String age = "0.000000";
        int at = template.lastIndexOf(age);
        return Pattern.quote(template.substring(0, at)) + "[0-9]+\\.[0-9]{6}"
                + Pattern.quote(template.substring(at + age.length()));
    }

    /** Runs {@code run} on a virtual thread and cancels {@code signal} when the caller closes it. */
    static final class Loop implements AutoCloseable {
        /** A child of background. {@link Ctx#background()} itself never becomes done. */
        final Ctx signal = Ctx.background().withCancel();
        private final Thread thread;

        Loop(DispatchStore store, Leadership lead, RedisOps redis, int maxAttempts, Runnable beforeShutdown) {
            thread = Thread.ofVirtual().name("dispatcher-loop").start(() -> DispatcherLoop.run(signal, store, lead,
                    redis, DispatcherClock.INSTANCE, maxAttempts, beforeShutdown));
        }

        @Override
        public void close() {
            signal.cancel();
            long end = System.nanoTime() + Duration.ofSeconds(20).toNanos();
            while (thread.isAlive() && System.nanoTime() < end) {
                thread.interrupt();
                try {
                    thread.join(Duration.ofMillis(200));
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    break;
                }
            }
            if (thread.isAlive()) {
                throw new IllegalStateException("dispatcher loop did not stop");
            }
        }
    }
}
