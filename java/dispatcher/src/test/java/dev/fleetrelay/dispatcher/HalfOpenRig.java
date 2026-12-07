package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariDataSource;
import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.dispatcher.PgPathProxy.HeldSocket;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.runtime.DeadlineExceededException;
import dev.fleetrelay.testsupport.GoBinaries;
import dev.fleetrelay.testsupport.ManagedProcess;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.Duration;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.format.DateTimeParseException;
import java.util.ArrayList;
import java.util.Collection;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.OptionalInt;
import java.util.Set;
import java.util.UUID;
import java.util.function.BooleanSupplier;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Shared steps of the P3-3 dispatcher half-open tests: the Go or Java dispatcher as a process, outbox rows and their
 * Redis entries, the advisory-lock holder, log line times, and the timing file
 * {@code target/it-evidence/P3-3-<class>.tsv}.
 *
 * <p>{@value #JAVA_OPTS_ENV} (empty by default) is appended to the Java dispatcher's JVM options. Saved negative
 * controls use it to lower or turn off a store bound, for example {@code -Dfleetrelay.store.login-bound-ms=0}.
 */
final class HalfOpenRig {

    static final String JAVA_OPTS_ENV = "FLEETRELAY_P3_3_DISPATCHER_JAVA_OPTS";
    static final String LOST = "dispatcher leadership lost; stopping";
    /** Batch-level store failures both binaries log when a batch fails, at the latest when its 15 s context ends. */
    static final List<String> STORE_WARNINGS = List.of("process outbox", "list retry candidates");

    private static final Pattern TIME = Pattern.compile("\"time\":\"([^\"]+)\"");
    private static final HttpClient HTTP = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(1)).build();

    enum Binary {
        GO("go"), JAVA("java");

        final String label;

        Binary(String label) {
            this.label = label;
        }

        Path path() throws IOException, InterruptedException {
            return this == GO ? GoBinaries.resolve().resolve("dispatcher") : Support.launcher();
        }
    }

    @FunctionalInterface
    interface Scenario {
        void run(Binary binary) throws Exception;
    }

    private HalfOpenRig() {}

    /** Go first, then Java. A failure on one binary does not skip the other; each failure names its binary. */
    static void eachBinary(Scenario scenario) throws Exception {
        List<AssertionError> failures = new ArrayList<>();
        for (Binary binary : Binary.values()) {
            try {
                scenario.run(binary);
            } catch (InterruptedException e) {
                throw e;
            } catch (Exception | AssertionError e) {
                failures.add(new AssertionError(binary.label + ": " + e.getMessage(), e));
                if (Thread.currentThread().isInterrupted()) {
                    break;
                }
            }
        }
        if (failures.size() == 1) {
            throw failures.get(0);
        }
        if (!failures.isEmpty()) {
            AssertionError both = new AssertionError(
                    failures.get(0).getMessage() + "\n" + failures.get(1).getMessage());
            failures.forEach(both::addSuppressed);
            throw both;
        }
    }

    static ManagedProcess start(Binary binary, String dsn, String redis, int metricsPort)
            throws IOException, InterruptedException {
        Map<String, String> env = new HashMap<>();
        env.put("DATABASE_URL", dsn);
        env.put("REDIS_ADDR", redis);
        env.put("METRICS_ADDR", "127.0.0.1:" + metricsPort);
        String opts = System.getenv(JAVA_OPTS_ENV);
        env.put("FLEETRELAY_JAVA_OPTS", binary == Binary.JAVA ? Objects.requireNonNullElse(Support.withThreadOpts(opts), "") : "");
        return ManagedProcess.start(binary.path(), env);
    }

    static void stop(ManagedProcess process) {
        if (process.alive()) {
            process.stop(Duration.ofSeconds(10));
        }
        process.close();
    }

    /** The exit code when the process exits before {@code until}. A survivor keeps running. */
    static OptionalInt awaitExit(ManagedProcess process, Instant until) {
        while (process.alive() && Instant.now().isBefore(until)) {
            Support.sleep(Duration.ofMillis(10));
        }
        if (process.alive() || Instant.now().isAfter(until)) {
            return OptionalInt.empty();
        }
        process.close();
        return OptionalInt.of(process.exitCode());
    }

    /** When {@code condition} first held, polled every 50 ms until {@code until}. */
    static Optional<Instant> await(Instant until, BooleanSupplier condition) {
        Duration remaining = Duration.between(Instant.now(), until);
        if (!remaining.isPositive()) {
            return Optional.empty();
        }
        Ctx budget = Ctx.background().withTimeout(remaining);
        try {
            return budget.call(() -> {
                while (!budget.isDone() && Instant.now().isBefore(until)) {
                    boolean matched = condition.getAsBoolean();
                    Instant observed = Instant.now();
                    if (observed.isAfter(until)) {
                        break;
                    }
                    if (matched) {
                        return Optional.of(observed);
                    }
                    Thread.sleep(50);
                }
                return Optional.empty();
            });
        } catch (DeadlineExceededException expired) {
            return Optional.empty();
        } finally {
            budget.cancel();
        }
    }

    static void sleepUntil(Instant at) {
        long ms = Duration.between(Instant.now(), at).toMillis();
        if (ms > 0) {
            Support.sleep(Duration.ofMillis(ms));
        }
    }

    static long ms(Instant from, Instant to) {
        return Duration.between(from, to).toMillis();
    }

    static InetSocketAddress upstream(String dsn) {
        URI uri = URI.create(dsn);
        return new InetSocketAddress(uri.getHost(), uri.getPort());
    }

    static String viaProxy(String dsn, PgPathProxy proxy) {
        return Support.retarget(dsn, "127.0.0.1", proxy.port());
    }

    static String poolMax(String dsn, int conns) {
        return dsn + (dsn.contains("?") ? "&" : "?") + "pool_max_conns=" + conns;
    }

    static URI url(int port, String path) {
        return URI.create("http://127.0.0.1:" + port + path);
    }

    /** HTTP status, or -1 when the request fails or takes more than 2 s. */
    static int status(int port, String path) {
        HttpRequest request = HttpRequest.newBuilder(url(port, path)).timeout(Duration.ofSeconds(2)).GET().build();
        try {
            return HTTP.send(request, HttpResponse.BodyHandlers.discarding()).statusCode();
        } catch (IOException e) {
            return -1;
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException(e);
        }
    }

    /** {@code count} due {@code lease.changed} rows, inserted on the test's direct connection. Returns their ids. */
    static List<String> seed(PrivateDb db, String prefix, int count) {
        List<String> ids = new ArrayList<>();
        for (int i = 0; i < count; i++) {
            String id = UUID.randomUUID().toString();
            db.jdbc.sql("INSERT INTO outbox(outbox_id,aggregate_id,kind,payload,business_key) "
                    + "VALUES(?::uuid,?, 'lease.changed','{}',?)")
                    .param(id).param(prefix + "-" + i).param(prefix + "-" + id).update();
            ids.add(id);
        }
        return ids;
    }

    static Set<String> published(PrivateDb db, Collection<String> ids) {
        Set<String> out = new HashSet<>();
        for (String id : ids) {
            Boolean done = db.jdbc.sql("SELECT published_at IS NOT NULL FROM outbox WHERE outbox_id=?::uuid")
                    .param(id).query(Boolean.class).single();
            if (done) {
                out.add(id);
            }
        }
        return out;
    }

    /** The ids that have an entry in {@code relay:fleet:events}. */
    static Set<String> inStream(Probe probe, Collection<String> ids) {
        Set<String> seen = new HashSet<>();
        for (Map<String, String> fields : probe.fields(RedisKeys.FLEET_EVENTS)) {
            seen.add(fields.get("event_id"));
        }
        Set<String> out = new LinkedHashSet<>(ids);
        out.retainAll(seen);
        return out;
    }

    /** Outbox drained and every id in the stream. */
    static boolean delivered(PrivateDb db, PrivateRedis redis, Collection<String> ids) {
        return db.unpublished() == 0 && inStream(redis.probe, ids).size() == ids.size();
    }

    /** Waits for {@link #delivered}; throws with the log tail when the process exits or {@code until} passes. */
    static Instant awaitDelivered(PrivateDb db, PrivateRedis redis, Collection<String> ids, ManagedProcess process,
            Instant until) {
        Optional<Instant> at = await(until, () -> {
            if (!process.alive()) {
                throw new AssertionError("dispatcher exited " + process.exitCode() + "\n" + Support.tail(process));
            }
            return delivered(db, redis, ids);
        });
        return at.orElseThrow(() -> new AssertionError("not delivered by " + until + "\n"
                + Support.tail(process)));
    }

    /** Healthy, baseline rows delivered, exactly one pair marked as the leader's. Returns the lock holder. */
    static List<Integer> leading(PrivateDb db, PrivateRedis redis, PgPathProxy proxy, ManagedProcess process,
            int port) {
        process.awaitHttp200(url(port, "/healthz"), Duration.ofSeconds(30));
        List<String> baseline = seed(db, "baseline", 4);
        awaitDelivered(db, redis, baseline, process, Instant.now().plusSeconds(20));
        assertThat(proxy.markedPairs()).as("leader pairs %s", proxy.pairs()).isEqualTo(1);
        List<Integer> holders = lockHolders(db);
        assertThat(holders).hasSize(1);
        return holders;
    }

    /** The longest accept-to-client-close time among held sockets the client has closed, -1 when none has. */
    static long worstClose(List<HeldSocket> held) {
        return held.stream().filter(h -> h.closedAt() != null)
                .mapToLong(h -> ms(h.acceptedAt(), h.closedAt())).max().orElse(-1);
    }

    /** Backends holding the dispatcher's advisory lock. */
    static List<Integer> lockHolders(PrivateDb db) {
        return db.jdbc.sql("""
                SELECT pid FROM pg_locks
                WHERE locktype='advisory' AND granted AND objsubid=1
                  AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
                  AND classid = (hashtext('fleetrelay-dispatcher-v1')::bigint >> 32)::int::oid
                  AND objid = hashtext('fleetrelay-dispatcher-v1')::oid
                """).query(Integer.class).list();
    }

    /**
     * Terminates every client backend of the private database except {@code keep} and the caller's own, then
     * retires the test's own idle connections, which were among them.
     */
    static long terminateAllBut(PrivateDb db, int keep) {
        Long killed = db.jdbc.sql("""
                SELECT count(*) FILTER (WHERE pg_terminate_backend(pid)) FROM pg_stat_activity
                WHERE datname = current_database() AND backend_type = 'client backend'
                  AND pid <> pg_backend_pid() AND pid <> ?
                """).param(keep).query(Long.class).single();
        ((HikariDataSource) db.store.dataSource()).getHikariPoolMXBean().softEvictConnections();
        return killed;
    }

    static String log(ManagedProcess process) {
        try {
            return Files.readString(process.logFile());
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    /** A log position; later searches start there. */
    static int logLength(ManagedProcess process) {
        return log(process).length();
    }

    /** The first line after {@code from} whose {@code "msg"} is one of {@code msgs}. Both binaries log JSON lines. */
    static Optional<String> firstLine(ManagedProcess process, int from, Collection<String> msgs) {
        String text = log(process);
        for (String line : text.substring(Math.min(from, text.length())).split("\n")) {
            for (String msg : msgs) {
                if (line.contains("\"msg\":\"" + msg + "\"")) {
                    return Optional.of(line);
                }
            }
        }
        return Optional.empty();
    }

    /** The line's own {@code "time"} (Go: RFC 3339 with nanoseconds; Java: milliseconds and offset). */
    static Optional<Instant> lineTime(String line) {
        Matcher m = TIME.matcher(line);
        if (!m.find()) {
            return Optional.empty();
        }
        try {
            return Optional.of(OffsetDateTime.parse(m.group(1)).toInstant());
        } catch (DateTimeParseException e) {
            return Optional.empty();
        }
    }

    /**
     * Polls for {@link #firstLine} until {@code until}. Returns the line's own time, or the time it was seen when the
     * line has none, so slow polling never counts against the process.
     */
    static Optional<Instant> awaitLine(ManagedProcess process, int from, Collection<String> msgs, Instant until) {
        while (true) {
            Optional<String> line = firstLine(process, from, msgs);
            if (line.isPresent()) {
                Instant seen = Instant.now();
                Instant event = lineTime(line.get()).orElse(seen);
                return event.isAfter(until) ? Optional.empty() : Optional.of(event);
            }
            if (!Instant.now().isBefore(until)) {
                return Optional.empty();
            }
            Support.sleep(Duration.ofMillis(10));
        }
    }

    /**
     * {@code target/it-evidence/P3-3-<class>.tsv}, rewritten with its header when a class starts; each row carries the
     * UTC time it was measured. Durations are milliseconds; {@code bound} is the asserted limit, "-" when only
     * recorded.
     */
    static final class Evidence {
        private final Path file;

        Evidence(Class<?> testClass) {
            file = Path.of("target", "it-evidence", "P3-3-" + testClass.getSimpleName() + ".tsv");
            try {
                Files.createDirectories(file.getParent());
                Files.writeString(file, "utc\ttest\tbinary\tquantity\tvalue\tbound\n");
            } catch (IOException e) {
                throw new UncheckedIOException(e);
            }
        }

        void row(String test, Binary binary, String quantity, long value, Duration bound) {
            write(test, binary, quantity, value, Long.toString(bound.toMillis()));
        }

        void row(String test, Binary binary, String quantity, long value, long bound) {
            write(test, binary, quantity, value, Long.toString(bound));
        }

        void recorded(String test, Binary binary, String quantity, long value) {
            write(test, binary, quantity, value, "-");
        }

        private synchronized void write(String test, Binary binary, String quantity, long value, String bound) {
            String line = Instant.now() + "\t" + test + "\t" + binary.label + "\t" + quantity + "\t" + value + "\t"
                    + bound + "\n";
            try {
                Files.writeString(file, line, StandardOpenOption.APPEND);
            } catch (IOException e) {
                throw new UncheckedIOException(e);
            }
        }
    }
}
