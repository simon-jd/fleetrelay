package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.store.PgBounds;
import dev.fleetrelay.testsupport.FreezingTcpProxy;
import dev.fleetrelay.testsupport.ManagedProcess;
import dev.fleetrelay.testsupport.PostgresFixture;
import dev.fleetrelay.testsupport.RedisFixture;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.PosixFilePermissions;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.Statement;
import java.time.Duration;
import java.time.Instant;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

/**
 * FU-4 at the process level: the control-api jar with the store's call bound lowered to 3 s, the socket read timeout
 * set to 15 s and control-api's own per-request {@code StoreBound} (D-30) turned off, so only the store can end a
 * hung call. It answers 500 {@code {"error":"internal error"}} within the bound plus 1.5 s, other requests keep
 * working, and the service answers again once the path heals. In production both bounds are 35 s and
 * {@code StoreBound}, armed earlier, fires first ({@code StoreBoundTest}, {@code ControlApiProcessIT}); the store's
 * bound is the inner one ({@code StoreHalfOpenIT}).
 *
 * <p>Tomcat ends the keep-alive connection after any 500 ({@code Http11Processor.statusDropsConnection}: the reply
 * carries {@code Connection: close}); Go's server keeps it open. That difference predates FU-4, is not caused by the
 * store bound, and is pinned here and recorded in the package doc.
 *
 * <ul>
 *   <li>{@code lockWaitFailsAtTheBoundWhileOtherRequestsSucceed} proves the store's watchdog in the process: the
 *       pooled connection is healthy and the server waits on a lock, so nothing but the watchdog ends the call at
 *       3 s.
 *   <li>{@code frozenRequestFailsAndTheServiceAnswersAfterTheThaw} checks the frozen-path reply. Its request
 *       may borrow a connection that Hikari validates first, and that borrow ends within the pool's budget (1.5 s
 *       here) before the watchdog would fire; either way the reply is the 500 within the bound.
 * </ul>
 * Timings go to {@code target/it-evidence/P3-3-HungStoreReplyIT.tsv} with the UTC time of each measurement.
 */
class HungStoreReplyIT {

    static final long BOUND_MS = 3000;
    static final long EPSILON_MS = 1500;
    static final String STORE_ERROR = "{\"error\":\"internal error\"}\n";
    static final String VIEW = "Authorization: Bearer dev-viewer-token";
    static final String OPERATE = "Authorization: Bearer dev-operator-token";
    static final String INTERNAL = "X-FleetRelay-Internal-Token: dev-internal-only";
    static final Path TSV = Path.of("target", "it-evidence", "P3-3-HungStoreReplyIT.tsv");

    private static Path launcher;

    @BeforeAll
    static void launcher() throws IOException {
        Path jar = Path.of("target", "control-api.jar").toAbsolutePath();
        assertThat(jar).exists();
        Path dir = Path.of("target", "it-bin");
        Files.createDirectories(dir);
        launcher = dir.resolve("control-api-hung-store").toAbsolutePath();
        String java = Path.of(System.getProperty("java.home"), "bin", "java").toString();
        Files.writeString(launcher, "#!/bin/sh\nexec \"" + java + "\" " + TestThreads.childJvmOptions()
                + "${FLEETRELAY_JAVA_OPTS-} -jar \"" + jar
                + "\"\n");
        Files.setPosixFilePermissions(launcher, PosixFilePermissions.fromString("rwxr-xr-x"));
    }

    private static Map<String, String> env(String dsn, String redis) {
        Map<String, String> env = ControlApiProcessIT.env("127.0.0.1:0");
        env.put("DATABASE_URL", dsn + (dsn.contains("?") ? "&" : "?") + "pool_max_conns=4");
        env.put("REDIS_ADDR", redis);
        env.put("FLEETRELAY_JAVA_OPTS", "-D" + PgBounds.CALL_PROPERTY + "=" + BOUND_MS
                + " -D" + PgBounds.READ_PROPERTY + "=15000 -D" + ControlRouter.STORE_BOUND_PROPERTY + "=0");
        return env;
    }

    @Test
    void frozenRequestFailsAndTheServiceAnswersAfterTheThaw() throws Exception {
        try (PostgresFixture db = PostgresFixture.open();
                RedisFixture redis = RedisFixture.open();
                FreezingTcpProxy proxy = FreezingTcpProxy.open(authority(db.dsn));
                ManagedProcess p = ManagedProcess.start(launcher,
                        env(retarget(db.dsn, proxy.listenAddress().getPort()), redis.address))) {
            int port = ControlApiProcessIT.listeningPort(p.pid());
            try (RawHttp.Conn conn = new RawHttp.Conn(port)) {
                RawHttp.Response baseline = exchange(conn, "GET", "/v1/devices", null, VIEW);
                assertThat(baseline.status()).as("baseline").isEqualTo(200);
                proxy.freeze();
                long t0 = System.nanoTime();
                RawHttp.Response frozen = exchange(conn, "GET", "/v1/devices", null, VIEW);
                long ms = millisSince(t0);
                assertThat(frozen.status()).as("frozen request").isEqualTo(500);
                assertThat(frozen.text()).isEqualTo(STORE_ERROR);
                assertThat(ms).as("reply time").isLessThanOrEqualTo(BOUND_MS + EPSILON_MS);
                assertThat(frozen.close()).as("Tomcat closes the connection after a 500 (Go keeps it)").isTrue();
                record("frozenRequestFailsAndTheServiceAnswersAfterTheThaw", "reply_ms", ms,
                        BOUND_MS + EPSILON_MS);
            }
            proxy.thaw();
            long healed = System.nanoTime();
            int status = -1;
            long deadline = System.nanoTime() + Duration.ofSeconds(10).toNanos();
            while (status != 200 && System.nanoTime() < deadline) {
                try (RawHttp.Conn conn = new RawHttp.Conn(port)) {
                    status = exchange(conn, "GET", "/v1/devices", null, VIEW).status();
                }
                if (status != 200) {
                    Thread.sleep(200);
                }
            }
            assertThat(status).as("GET /v1/devices after the thaw").isEqualTo(200);
            record("frozenRequestFailsAndTheServiceAnswersAfterTheThaw", "recovered_ms", millisSince(healed),
                    10_000);
        }
    }

    @Test
    void lockWaitFailsAtTheBoundWhileOtherRequestsSucceed() throws Exception {
        try (PostgresFixture db = PostgresFixture.open();
                RedisFixture redis = RedisFixture.open();
                ManagedProcess p = ManagedProcess.start(launcher, env(db.dsn, redis.address))) {
            int port = ControlApiProcessIT.listeningPort(p.pid());
            String device = registerDevice(port);
            String secondDevice = registerDevice(port);
            URI u = URI.create(db.dsn);
            String[] userInfo = u.getUserInfo().split(":", 2);
            try (var requests = Executors.newVirtualThreadPerTaskExecutor();
                    Connection holder = DriverManager.getConnection("jdbc:postgresql://" + u.getHost() + ":"
                            + u.getPort() + u.getPath() + "?sslmode=disable", userInfo[0], userInfo[1]);
                    Statement st = holder.createStatement()) {
                st.execute("SELECT pg_advisory_lock(hashtext('" + device + "'))");
                st.execute("SELECT pg_advisory_lock(hashtext('" + secondDevice + "'))");
                long firstStart = System.nanoTime();
                var first = requests.submit(() -> acquire(port, device));
                waitForLockWaiter(holder, device);
                Thread.sleep(1000);
                long otherStart = System.nanoTime();
                try (RawHttp.Conn conn = new RawHttp.Conn(port)) {
                    assertThat(exchange(conn, "GET", "/v1/devices", null, VIEW).status()).isEqualTo(200);
                }
                long otherMs = millisSince(otherStart);
                assertThat(otherMs).as("other request time").isLessThanOrEqualTo(1000);
                var second = requests.submit(() -> acquire(port, secondDevice));
                long secondWaiting = waitForLockWaiter(holder, secondDevice);
                Reply reply;
                try {
                    reply = first.get(BOUND_MS + EPSILON_MS, TimeUnit.MILLISECONDS);
                } catch (TimeoutException e) {
                    throw new AssertionError("first acquire did not reply at its watchdog deadline", e);
                }
                long firstMs = Duration.ofNanos(reply.at - firstStart).toMillis();
                assertThat(reply.response.status()).as("acquire waiting on the lock").isEqualTo(500);
                assertThat(reply.response.text()).isEqualTo(STORE_ERROR);
                assertThat(firstMs).as("acquire reply time").isBetween(BOUND_MS, BOUND_MS + EPSILON_MS);
                assertThat(secondWaiting).as("second backend waiting before first reply").isLessThan(reply.at);
                st.execute("SELECT pg_advisory_unlock(hashtext('" + secondDevice + "'))");
                var survivor = second.get(BOUND_MS + EPSILON_MS, TimeUnit.MILLISECONDS);
                assertThat(survivor.response.status()).as("independently blocked acquire survives").isEqualTo(201);
                assertThat(survivor.at).isGreaterThan(reply.at);
                record("lockWaitFailsAtTheBoundWhileOtherRequestsSucceed", "lock_wait_reply_ms", firstMs,
                        BOUND_MS + EPSILON_MS);
                record("lockWaitFailsAtTheBoundWhileOtherRequestsSucceed", "other_request_ms", otherMs, 1000);
                st.execute("SELECT pg_advisory_unlock_all()");
                assertThat(acquire(port, device).response.status()).as("acquire after the lock is released")
                        .isEqualTo(201);
            }
        }
    }

    private record Reply(RawHttp.Response response, long at) {}

    private static Reply acquire(int port, String device) throws IOException {
        try (RawHttp.Conn conn = new RawHttp.Conn(port)) {
            var response = exchange(conn, "POST", "/v1/leases/acquire", "{\"device_id\":\"" + device + "\"}",
                    OPERATE, "Content-Type: application/json");
            return new Reply(response, System.nanoTime());
        }
    }

    private static String registerDevice(int port) throws IOException {
        String device = "hung-" + UUID.randomUUID();
        try (RawHttp.Conn conn = new RawHttp.Conn(port)) {
            var session = exchange(conn, "POST", "/v1/sessions", "{\"device\":{\"device_id\":\"" + device
                    + "\",\"display_name\":\"h\",\"adapter_type\":\"sim\",\"capabilities\":[]},\"gateway_id\":\"gw-h\"}",
                    INTERNAL, "Content-Type: application/json");
            assertThat(session.status()).as("session").isEqualTo(201);
        }
        return device;
    }

    private static long waitForLockWaiter(Connection holder, String device) throws Exception {
        long until = System.nanoTime() + Duration.ofSeconds(2).toNanos();
        try (PreparedStatement query = holder.prepareStatement("""
                SELECT EXISTS(SELECT 1 FROM pg_locks
                  WHERE database = (SELECT oid FROM pg_database WHERE datname = current_database())
                    AND locktype = 'advisory' AND objsubid = 1 AND NOT granted
                    AND classid = (hashtext(?)::bigint >> 32)::int::oid AND objid = hashtext(?)::oid
                    AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))
                """)) {
            query.setString(1, device);
            query.setString(2, device);
            query.setQueryTimeout(1);
            do {
                try (ResultSet rs = query.executeQuery()) {
                    rs.next();
                    if (rs.getBoolean(1)) {
                        return System.nanoTime();
                    }
                }
                Thread.sleep(10);
            } while (System.nanoTime() < until);
        }
        throw new AssertionError("no backend blocked on the device lock");
    }

    private static RawHttp.Response exchange(RawHttp.Conn conn, String method, String path, String body,
            String... headers) throws IOException {
        conn.send(RawHttp.request(method, path, body, headers));
        return conn.read(method);
    }

    static InetSocketAddress authority(String dsn) {
        URI u = URI.create(dsn);
        return new InetSocketAddress(u.getHost(), u.getPort());
    }

    static String retarget(String dsn, int port) {
        URI u = URI.create(dsn);
        return dsn.replaceFirst("@" + java.util.regex.Pattern.quote(u.getHost() + ":" + u.getPort()),
                "@127.0.0.1:" + port);
    }

    static long millisSince(long t0) {
        return Duration.ofNanos(System.nanoTime() - t0).toMillis();
    }

    static synchronized void record(String test, String quantity, long value, long bound) throws IOException {
        Files.createDirectories(TSV.getParent());
        if (!Files.exists(TSV)) {
            Files.writeString(TSV, "utc\tclass\ttest\tquantity\tvalue_ms\tbound_ms\n", StandardCharsets.UTF_8);
        }
        Files.writeString(TSV, Instant.now() + "\tHungStoreReplyIT\t" + test + "\t" + quantity + "\t" + value + "\t"
                + bound + "\n", StandardCharsets.UTF_8, StandardOpenOption.APPEND);
    }
}
