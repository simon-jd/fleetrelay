package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;
import static org.junit.jupiter.api.Assertions.assertAll;

import dev.fleetrelay.store.PgBounds;
import dev.fleetrelay.testsupport.ManagedProcess;
import dev.fleetrelay.testsupport.PostgresFixture;
import dev.fleetrelay.testsupport.RedisFixture;
import java.io.IOException;
import java.net.URI;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.PosixFilePermissions;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.EnumMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.function.Executable;
import org.junit.jupiter.api.parallel.Execution;
import org.junit.jupiter.api.parallel.ExecutionMode;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.EnumSource;

/**
 * P4-6: the five store routes that do not look up Redis presence are bounded by the store's call bound, not by
 * {@code StoreBound}. One control-api process (call bound 4 s, read bound 15 s, {@code StoreBound} 1.5 s, pool of 4)
 * serves the lock-wait cases. The half-open cases start their own process behind {@link HalfOpenProxy}.
 *
 * <p>Timings go to {@code target/it-evidence/P4-6-ClearedRouteStoreBoundIT.tsv} with the UTC time of each measurement.
 */
@Execution(ExecutionMode.SAME_THREAD)
class ClearedRouteStoreBoundIT {

    static final long CALL_MS = 4000;
    static final long STORE_BOUND_MS = 1500;
    static final long READ_MS = 15000;
    static final long CLIENT_MS = 8000;
    static final long EPS_MS = 1500;
    static final long RECOVERY_MS = CALL_MS + 15_000;
    static final String GATEWAY = "gw-p4-6-it";
    static final String STORE_ERROR = "{\"error\":\"internal error\"}\n";
    static final String STALE = "{\"error\":\"stale device session\"}\n";
    static final String VIEW = "Authorization: Bearer dev-viewer-token";
    static final String OP = "Authorization: Bearer dev-operator-token";
    static final String INT = "X-FleetRelay-Internal-Token: dev-internal-only";
    static final String[] JSON_INT = {"Content-Type: application/json", INT};
    static final String[] JSON_OP = {"Content-Type: application/json", OP};
    static final Path TSV = Path.of("target", "it-evidence", "P4-6-ClearedRouteStoreBoundIT.tsv");

    private static Path launcher;
    private static PostgresFixture db;
    private static RedisFixture redis;
    private static ManagedProcess process;
    private static int port;
    private static World world;

    enum ClearedRoute {
        SESSIONS, LEASES, COMMAND, DISPATCHED, ACK
    }

    record Saved(String route, String method, String path, String body, String[] headers, int status, String text,
            boolean compareBody) {}

    record Outcome(int status, String text, long ms, String error) {}

    record World(EnumMap<ClearedRoute, Saved> saved, String deviceA, String deviceB, String commandA,
            String commandB) {}

    @BeforeAll
    static void up() throws Exception {
        try {
            launcher = writeLauncher();
            db = PostgresFixture.open();
            redis = RedisFixture.open();
            process = ManagedProcess.start(launcher, env(db.dsn, redis.address, 4));
            port = ControlApiProcessIT.listeningPort(process.pid());
            world = setup(port);
        } catch (Throwable failure) {
            down();
            if (failure instanceof Exception exception) {
                throw exception;
            }
            if (failure instanceof Error error) {
                throw error;
            }
            throw new IllegalStateException(failure);
        }
    }

    @AfterAll
    static void down() {
        ManagedProcess running = process;
        process = null;
        if (running != null) {
            running.close();
        }
        RedisFixture redisFixture = redis;
        redis = null;
        if (redisFixture != null) {
            redisFixture.close();
        }
        PostgresFixture postgres = db;
        db = null;
        if (postgres != null) {
            postgres.close();
        }
    }

    /**
     * A lock wait on each cleared route ends at the store's call bound: 500 {@code internal error} in
     * {@code [C', C' + 1.5 s]}, then the same request answers normally within 2 s.
     */
    @ParameterizedTest
    @EnumSource(ClearedRoute.class)
    void lockWaitOnEachClearedRouteEndsAtTheCallBound(ClearedRoute route) throws Exception {
        Saved saved = world.saved.get(route);
        try (Connection holder = openHolder(db.dsn)) {
            prepare(holder, db.schema);
            takeClearedLock(holder, route);
            AtomicReference<Outcome> box = new AtomicReference<>();
            long started = System.nanoTime();
            Thread worker = Thread.ofVirtual().start(() -> box.set(call(port, saved, (int) CLIENT_MS)));
            try {
                try {
                    confirmCleared(holder, route);
                } catch (AssertionError notConfirmed) {
                    throw new AssertionError(notConfirmed.getMessage() + "\nworkerAlive=" + worker.isAlive(),
                            notConfirmed);
                }
                long left = CLIENT_MS - millis(started);
                if (left > 0) {
                    worker.join(Duration.ofMillis(left));
                }
                if (worker.isAlive()) {
                    rollback(holder);
                    worker.join(Duration.ofSeconds(5));
                } else {
                    rollback(holder);
                }
                Outcome first = box.get();
                Outcome again = call(port, saved, 2000);
                record("lockWaitOnEachClearedRouteEndsAtTheCallBound", route.name(), "reply_ms", first.ms(),
                        CALL_MS + EPS_MS);
                record("lockWaitOnEachClearedRouteEndsAtTheCallBound", route.name(), "again_ms", again.ms(), 2000);
                assertThat(first.status()).as(route + " " + first).isEqualTo(500);
                assertThat(first.text()).as(route + " body").isEqualTo(STORE_ERROR);
                assertThat(first.ms()).as(route + " reply ms").isBetween(CALL_MS, CALL_MS + EPS_MS);
                assertNormally(route.name(), saved, again, 2000);
            } finally {
                rollback(holder);
                if (worker.isAlive()) {
                    worker.join(Duration.ofSeconds(CLIENT_MS / 1000 + 3));
                }
            }
        }
    }

    /**
     * GET /v1/devices keeps {@code StoreBound}. A lock wait on {@code devices} ends in
     * {@code [B', B' + 1 s + 1.5 s]}, then the same GET is 200 with the baseline body.
     */
    @Test
    void lockWaitOnAKeptRouteEndsAtStoreBound() throws Exception {
        Saved probe = new Saved("DEVICES", "GET", "/v1/devices", null, new String[] {VIEW}, 200, "", true);
        Outcome baseline = call(port, probe, (int) CLIENT_MS);
        assertThat(baseline.status()).as("devices baseline " + baseline).isEqualTo(200);
        Saved devices = new Saved(probe.route(), probe.method(), probe.path(), null, probe.headers(),
                baseline.status(), baseline.text(), true);
        try (Connection holder = openHolder(db.dsn)) {
            prepare(holder, db.schema);
            execute(holder, "LOCK TABLE devices IN ACCESS EXCLUSIVE MODE");
            AtomicReference<Outcome> box = new AtomicReference<>();
            long started = System.nanoTime();
            Thread worker = Thread.ofVirtual().start(() -> box.set(call(port, devices, (int) CLIENT_MS)));
            try {
                confirmRelation(holder, "devices");
                long left = CLIENT_MS - millis(started);
                if (left > 0) {
                    worker.join(Duration.ofMillis(left));
                }
                if (worker.isAlive()) {
                    rollback(holder);
                    worker.join(Duration.ofSeconds(5));
                } else {
                    rollback(holder);
                }
                Outcome first = box.get();
                Outcome again = call(port, devices, 2000);
                record("lockWaitOnAKeptRouteEndsAtStoreBound", "DEVICES", "reply_ms", first.ms(),
                        STORE_BOUND_MS + 1000 + EPS_MS);
                record("lockWaitOnAKeptRouteEndsAtStoreBound", "DEVICES", "again_ms", again.ms(), 2000);
                assertThat(first.status()).as("DEVICES " + first).isEqualTo(500);
                assertThat(first.text()).as("DEVICES body").isEqualTo(STORE_ERROR);
                assertThat(first.ms()).as("DEVICES reply ms")
                        .isBetween(STORE_BOUND_MS, STORE_BOUND_MS + 1000 + EPS_MS);
                assertNormally("DEVICES", devices, again, 2000);
            } finally {
                rollback(holder);
                if (worker.isAlive()) {
                    worker.join(Duration.ofSeconds(CLIENT_MS / 1000 + 3));
                }
            }
        }
    }

    /**
     * Half-open PostgreSQL under load. Each of the five cleared routes answers 500 within {@code C' + 1.5 s}; the
     * loaders' replies during the hole are not all 200; after the heal each route answers normally within
     * {@code C' + 15 s}.
     */
    @Test
    void halfOpenPostgresOnClearedRoutesRecovers() throws Exception {
        try (PostgresFixture fixture = PostgresFixture.open();
                RedisFixture cache = RedisFixture.open();
                HalfOpenProxy proxy = new HalfOpenProxy(HungStoreReplyIT.authority(fixture.dsn))) {
            ManagedProcess child = ManagedProcess.start(launcher, env(
                    HungStoreReplyIT.retarget(fixture.dsn, proxy.port()), cache.address, 4));
            try {
                int childPort = ControlApiProcessIT.listeningPort(child.pid());
                World local = setup(childPort);
                AtomicBoolean running = new AtomicBoolean(true);
                AtomicBoolean inHole = new AtomicBoolean(false);
                List<Integer> during = new CopyOnWriteArrayList<>();
                List<Thread> loaders = new ArrayList<>();
                Saved command = local.saved.get(ClearedRoute.COMMAND);
                for (int i = 0; i < 4; i++) {
                    loaders.add(Thread.ofVirtual().start(() -> {
                        while (running.get()) {
                            Outcome reply = call(childPort, command, 3000);
                            if (inHole.get()) {
                                during.add(reply.status());
                            }
                        }
                    }));
                }
                // Written by five sender threads at once.
                Map<ClearedRoute, Outcome> replies = new ConcurrentHashMap<>();
                EnumMap<ClearedRoute, Outcome> recovered = new EnumMap<>(ClearedRoute.class);
                try {
                    Thread.sleep(2000);
                    long holeStart = System.nanoTime();
                    proxy.blackhole();
                    inHole.set(true);
                    Thread.sleep(500);
                    List<Thread> senders = new ArrayList<>();
                    for (ClearedRoute route : ClearedRoute.values()) {
                        senders.add(Thread.ofVirtual().start(() -> replies.put(route,
                                call(childPort, local.saved.get(route), (int) CLIENT_MS))));
                    }
                    for (Thread sender : senders) {
                        sender.join(Duration.ofSeconds(12));
                    }
                    long rest = 12_000 - millis(holeStart);
                    if (rest > 0) {
                        Thread.sleep(rest);
                    }
                    inHole.set(false);
                    proxy.heal();
                    long healed = System.nanoTime();
                    running.set(false);
                    joinAll(loaders, Duration.ofSeconds(5));
                    for (ClearedRoute route : ClearedRoute.values()) {
                        recovered.put(route, pollUntil(childPort, local.saved.get(route), healed));
                    }
                } finally {
                    running.set(false);
                    inHole.set(false);
                    joinAll(loaders, Duration.ofSeconds(5));
                }
                List<Executable> checks = new ArrayList<>();
                for (ClearedRoute route : ClearedRoute.values()) {
                    Outcome reply = replies.get(route);
                    Outcome again = recovered.get(route);
                    Saved saved = local.saved.get(route);
                    record("halfOpenPostgresOnClearedRoutesRecovers", route.name(), "reply_ms",
                            reply == null ? -1 : reply.ms(), CALL_MS + EPS_MS);
                    record("halfOpenPostgresOnClearedRoutesRecovers", route.name(), "recovery_ms",
                            again == null ? -1 : again.ms(), RECOVERY_MS);
                    checks.add(() -> assertThat(reply).as(route + " reply").isNotNull());
                    checks.add(() -> assertThat(reply.status()).as(route + " " + reply).isEqualTo(500));
                    checks.add(() -> assertThat(reply.text()).as(route + " body").isEqualTo(STORE_ERROR));
                    checks.add(() -> assertThat(reply.ms()).as(route + " reply ms")
                            .isLessThanOrEqualTo(CALL_MS + EPS_MS));
                    checks.add(() -> assertThat(again).as(route + " recovery").isNotNull());
                    checks.add(() -> assertNormally(route.name(), saved, again, RECOVERY_MS));
                }
                int notOk = (int) during.stream().filter(status -> status != 200).count();
                record("halfOpenPostgresOnClearedRoutesRecovers", "COMMAND", "during_hole_replies", during.size(), 1);
                record("halfOpenPostgresOnClearedRoutesRecovers", "COMMAND", "during_hole_not_200", notOk, 1);
                checks.add(() -> assertThat(during).as("loaders during the hole").isNotEmpty());
                checks.add(() -> assertThat(during).as("loaders during the hole").anyMatch(status -> status != 200));
                assertAll(checks);
            } finally {
                child.close();
            }
        }
    }

    /**
     * One pooled connection, then a black hole. Request 1 reads into the hole, request 2 waits to borrow, request 3
     * logs in to a silent address. Each answers 500 within {@code C' + 1.5 s}. After the heal the GET and the ack
     * answer normally within {@code C' + 15 s}.
     */
    @Test
    void blackHoledCallOnAClearedRouteEndsAtTheCallBound() throws Exception {
        try (PostgresFixture fixture = PostgresFixture.open();
                RedisFixture cache = RedisFixture.open();
                HalfOpenProxy proxy = new HalfOpenProxy(HungStoreReplyIT.authority(fixture.dsn))) {
            ManagedProcess child = ManagedProcess.start(launcher, env(
                    HungStoreReplyIT.retarget(fixture.dsn, proxy.port()), cache.address, 1));
            try {
                int childPort = ControlApiProcessIT.listeningPort(child.pid());
                World local = setup(childPort);
                Saved command = local.saved.get(ClearedRoute.COMMAND);
                Saved ack = local.saved.get(ClearedRoute.ACK);
                byte[] getBytes = RawHttp.request("GET", command.path(), (byte[]) null, VIEW);
                AtomicReference<Outcome> first = new AtomicReference<>();
                AtomicReference<Outcome> second = new AtomicReference<>();
                Outcome third = null;
                Outcome recoveredGet = null;
                Outcome recoveredAck = null;
                long gap = -1;
                try (RawHttp.Conn conn = new RawHttp.Conn(childPort)) {
                    conn.socket.setSoTimeout((int) CLIENT_MS);
                    conn.send(getBytes);
                    RawHttp.Response baseline = conn.read("GET");
                    assertThat(baseline.status()).as("baseline " + baseline.text()).isEqualTo(command.status());
                    assertThat(baseline.text()).as("baseline body").isEqualTo(command.text());
                    long replied = System.nanoTime();
                    proxy.blackhole();
                    long send1 = System.nanoTime();
                    conn.send(getBytes);
                    gap = millis(replied);
                    Thread reader = Thread.ofVirtual().start(() -> first.set(readResponse(conn, "GET", send1)));
                    long pause = 500 - millis(send1);
                    if (pause > 0) {
                        Thread.sleep(pause);
                    }
                    Thread ackThread = Thread.ofVirtual().start(() -> second.set(call(childPort, ack, (int) CLIENT_MS)));
                    reader.join(Duration.ofMillis(CLIENT_MS + 2000));
                    if (first.get() == null) {
                        first.set(new Outcome(-1, "", millis(send1), "reader did not finish"));
                    }
                    third = call(childPort, command, (int) CLIENT_MS);
                    ackThread.join(Duration.ofMillis(CLIENT_MS + 2000));
                    if (second.get() == null) {
                        second.set(new Outcome(-1, "", -1, "ack did not finish"));
                    }
                }
                proxy.heal();
                long healed = System.nanoTime();
                recoveredGet = pollUntil(childPort, command, healed);
                recoveredAck = pollUntil(childPort, ack, healed);
                record("blackHoledCallOnAClearedRouteEndsAtTheCallBound", "COMMAND", "gap_ms", gap, 200);
                record("blackHoledCallOnAClearedRouteEndsAtTheCallBound", "COMMAND", "request1_ms", first.get().ms(),
                        CALL_MS + EPS_MS);
                record("blackHoledCallOnAClearedRouteEndsAtTheCallBound", "ACK", "request2_ms", second.get().ms(),
                        CALL_MS + EPS_MS);
                record("blackHoledCallOnAClearedRouteEndsAtTheCallBound", "COMMAND", "request3_ms", third.ms(),
                        CALL_MS + EPS_MS);
                record("blackHoledCallOnAClearedRouteEndsAtTheCallBound", "COMMAND", "recovery_ms", recoveredGet.ms(),
                        RECOVERY_MS);
                record("blackHoledCallOnAClearedRouteEndsAtTheCallBound", "ACK", "recovery_ms", recoveredAck.ms(),
                        RECOVERY_MS);
                Outcome request1 = first.get();
                Outcome request2 = second.get();
                Outcome request3 = third;
                Outcome getAgain = recoveredGet;
                Outcome ackAgain = recoveredAck;
                long measuredGap = gap;
                assertAll(
                        () -> assertThat(measuredGap).as("blackhole gap ms").isLessThanOrEqualTo(200),
                        () -> assert500("request 1", request1),
                        () -> assert500("request 2", request2),
                        () -> assert500("request 3", request3),
                        () -> assertNormally("COMMAND", command, getAgain, RECOVERY_MS),
                        () -> assertNormally("ACK", ack, ackAgain, RECOVERY_MS));
            } finally {
                child.close();
            }
        }
    }

    private static void assert500(String label, Outcome outcome) {
        assertThat(outcome).as(label).isNotNull();
        assertThat(outcome.status()).as(label + " " + outcome).isEqualTo(500);
        assertThat(outcome.text()).as(label + " body").isEqualTo(STORE_ERROR);
        assertThat(outcome.ms()).as(label + " ms").isLessThanOrEqualTo(CALL_MS + EPS_MS);
    }

    private static void assertNormally(String label, Saved saved, Outcome outcome, long limitMs) {
        assertThat(outcome).as(label + " again").isNotNull();
        assertThat(outcome.status()).as(label + " again " + outcome).isEqualTo(saved.status());
        assertThat(outcome.ms()).as(label + " again ms").isLessThanOrEqualTo(limitMs);
        if (saved.compareBody()) {
            assertThat(outcome.text()).as(label + " again body").isEqualTo(saved.text());
        }
    }

    private static Outcome pollUntil(int childPort, Saved saved, long healed) {
        Outcome last = new Outcome(-1, "", millis(healed), "no attempt");
        while (millis(healed) < RECOVERY_MS) {
            last = call(childPort, saved, 3000);
            last = new Outcome(last.status(), last.text(), millis(healed), last.error());
            if (last.status() == saved.status() && (!saved.compareBody() || saved.text().equals(last.text()))
                    && last.ms() <= RECOVERY_MS) {
                return last;
            }
            if (millis(healed) >= RECOVERY_MS) {
                break;
            }
            try {
                Thread.sleep(200);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                return new Outcome(last.status(), last.text(), millis(healed), "interrupted");
            }
        }
        return last;
    }

    private static Outcome readResponse(RawHttp.Conn conn, String method, long sent) {
        try {
            RawHttp.Response response = conn.read(method);
            return new Outcome(response.status(), response.text(), millis(sent), "");
        } catch (Throwable e) {
            return new Outcome(-1, "", millis(sent), e.getClass().getSimpleName() + ": " + e.getMessage());
        }
    }

    private static World setup(int childPort) throws IOException {
        String deviceA = "p46-a";
        String deviceB = "p46-b";
        Outcome sessionA = call(childPort, post("SESSIONS", "/v1/sessions", sessionBody(deviceA), JSON_INT),
                (int) CLIENT_MS);
        require(201, sessionA, "session A");
        Outcome sessionB = call(childPort, post("SESSIONS", "/v1/sessions", sessionBody(deviceB), JSON_INT),
                (int) CLIENT_MS);
        require(201, sessionB, "session B");
        Outcome leaseA = call(childPort, post("LEASES", "/v1/leases/acquire", leaseBody(deviceA), JSON_OP),
                (int) CLIENT_MS);
        require(201, leaseA, "lease A");
        Outcome leaseB = call(childPort, post("LEASES", "/v1/leases/acquire", leaseBody(deviceB), JSON_OP),
                (int) CLIENT_MS);
        require(201, leaseB, "lease B");
        String leaseAId = jsonString(leaseA.text(), "lease_id");
        String leaseBId = jsonString(leaseB.text(), "lease_id");
        Outcome commandA = call(childPort, post("COMMANDS", "/v1/commands",
                commandBody(deviceA, leaseAId, "k-a"), JSON_OP), (int) CLIENT_MS);
        require(201, commandA, "command A");
        Outcome commandB = call(childPort, post("COMMANDS", "/v1/commands",
                commandBody(deviceB, leaseBId, "k-b"), JSON_OP), (int) CLIENT_MS);
        require(201, commandB, "command B");
        String commandAId = jsonString(commandA.text(), "command_id");
        String commandBId = jsonString(commandB.text(), "command_id");
        long epoch = jsonLong(commandB.text(), "lease_epoch");
        long sequence = jsonLong(commandB.text(), "device_sequence");
        String dispatchBody = "{\"device_id\":\"" + deviceB + "\",\"gateway_id\":\"" + GATEWAY
                + "\",\"session_generation\":1}";
        String ackBody = "{\"device_id\":\"" + deviceB + "\",\"gateway_id\":\"" + GATEWAY
                + "\",\"session_generation\":1,\"lease_epoch\":" + epoch + ",\"device_sequence\":" + sequence
                + ",\"result\":\"SUCCEEDED\"}";
        Saved sessions = post("SESSIONS", "/v1/sessions", sessionBody(deviceA), JSON_INT);
        Saved leases = post("LEASES", "/v1/leases/acquire", leaseBody(deviceB), JSON_OP);
        Saved command = new Saved("COMMAND", "GET", "/v1/commands/" + commandAId, null, new String[] {VIEW}, 0, "",
                true);
        Saved dispatched = post("DISPATCHED", "/v1/commands/" + commandBId + "/dispatched", dispatchBody, JSON_INT);
        Saved ack = post("ACK", "/v1/commands/" + commandBId + "/ack", ackBody, JSON_INT);
        sessions = baseline(childPort, sessions, false);
        leases = baseline(childPort, leases, false);
        command = baseline(childPort, command, true);
        dispatched = baseline(childPort, dispatched, true);
        ack = baseline(childPort, ack, true);
        assertThat(dispatched.status()).as("DISPATCHED baseline " + dispatched.text()).isEqualTo(409);
        assertThat(dispatched.text()).as("DISPATCHED baseline body").isEqualTo(STALE);
        assertThat(ack.status()).as("ACK baseline " + ack.text()).isEqualTo(409);
        assertThat(ack.text()).as("ACK baseline body").isEqualTo(STALE);
        EnumMap<ClearedRoute, Saved> saved = new EnumMap<>(ClearedRoute.class);
        saved.put(ClearedRoute.SESSIONS, sessions);
        saved.put(ClearedRoute.LEASES, leases);
        saved.put(ClearedRoute.COMMAND, command);
        saved.put(ClearedRoute.DISPATCHED, dispatched);
        saved.put(ClearedRoute.ACK, ack);
        return new World(saved, deviceA, deviceB, commandAId, commandBId);
    }

    private static Saved baseline(int childPort, Saved saved, boolean compareBody) {
        Outcome outcome = call(childPort, saved, (int) CLIENT_MS);
        require(outcome.status() > 0 ? outcome.status() : -1, outcome, saved.route() + " baseline");
        assertThat(outcome.status()).as(saved.route() + " baseline " + outcome).isGreaterThan(0);
        return new Saved(saved.route(), saved.method(), saved.path(), saved.body(), saved.headers(), outcome.status(),
                outcome.text(), compareBody);
    }

    private static Saved post(String route, String path, String body, String[] headers) {
        return new Saved(route, "POST", path, body, headers, 0, "", false);
    }

    private static String sessionBody(String device) {
        return "{\"device\":{\"device_id\":\"" + device + "\",\"display_name\":\"n\",\"adapter_type\":\"sim\","
                + "\"capabilities\":[\"PAUSE_TASK\"]},\"gateway_id\":\"" + GATEWAY + "\"}";
    }

    private static String leaseBody(String device) {
        return "{\"device_id\":\"" + device + "\"}";
    }

    private static String commandBody(String device, String leaseId, String key) {
        return "{\"device_id\":\"" + device + "\",\"lease_id\":\"" + leaseId + "\",\"idempotency_key\":\"" + key
                + "\",\"command_type\":\"PAUSE_TASK\",\"payload\":{},\"delivery_policy\":\"QUEUE_UNTIL\","
                + "\"expires_at\":\"2030-01-01T00:00:00Z\"}";
    }

    private static void require(int status, Outcome outcome, String label) {
        if (outcome.status() != status) {
            throw new AssertionError(label + " expected " + status + " but " + outcome + "\n" + tail(process));
        }
    }

    private static void prepare(Connection holder, String schema) throws SQLException {
        assertThat(schema).matches("test_[0-9a-f]{8}");
        try (Statement st = holder.createStatement()) {
            st.execute("SET search_path TO \"" + schema + "\"");
        }
        holder.setAutoCommit(false);
        execute(holder, "SET lock_timeout = '2s'");
    }

    private static void takeClearedLock(Connection holder, ClearedRoute route) throws SQLException {
        switch (route) {
            case SESSIONS -> query(holder, "SELECT 1 FROM devices WHERE device_id=? FOR UPDATE", world.deviceA, null);
            case LEASES -> query(holder, "SELECT pg_advisory_xact_lock(hashtext(?))", world.deviceB, null);
            case COMMAND -> execute(holder, "LOCK TABLE commands IN ACCESS EXCLUSIVE MODE");
            case DISPATCHED, ACK -> query(holder, "SELECT 1 FROM commands WHERE command_id=? FOR UPDATE", null,
                    UUID.fromString(world.commandB));
            default -> throw new IllegalStateException(route.name());
        }
        execute(holder, "SET lock_timeout = 0");
    }

    private static void confirmCleared(Connection holder, ClearedRoute route) throws Exception {
        switch (route) {
            case SESSIONS -> confirm(holder, """
                    SELECT EXISTS(SELECT 1 FROM pg_stat_activity
                      WHERE pid <> pg_backend_pid() AND state = 'active'
                        AND query LIKE '%INSERT INTO devices%'
                        AND ? = ANY(pg_blocking_pids(pid)))
                    """);
            case LEASES -> confirmAdvisory(holder, world.deviceB);
            case COMMAND -> confirmRelation(holder, "commands");
            case DISPATCHED, ACK -> confirm(holder, """
                    SELECT EXISTS(SELECT 1 FROM pg_stat_activity
                      WHERE pid <> pg_backend_pid() AND state = 'active'
                        AND query LIKE '%FROM commands%' AND query LIKE '%FOR UPDATE%'
                        AND ? = ANY(pg_blocking_pids(pid)))
                    """);
            default -> throw new IllegalStateException(route.name());
        }
    }

    private static void confirmRelation(Connection holder, String relation) throws Exception {
        if (!relation.equals("commands") && !relation.equals("devices")) {
            throw new IllegalArgumentException(relation);
        }
        confirm(holder, "SELECT EXISTS(SELECT 1 FROM pg_locks WHERE relation = '" + relation
                + "'::regclass AND NOT granted AND ? = ANY(pg_blocking_pids(pid)))");
    }

    /**
     * Same advisory-lock check as {@code HungStoreReplyIT.waitForLockWaiter}. The probe runs on its own connection:
     * {@code pg_blocking_pids} on the session that holds the lock can deadlock with the waiter
     * ({@code deadlock_timeout}), which drops the wait before this check sees it.
     */
    private static void confirmAdvisory(Connection holder, String device) throws Exception {
        long holderPid = backendPid(holder);
        long until = System.nanoTime() + Duration.ofSeconds(2).toNanos();
        try (Connection observer = observer(db.schema);
                PreparedStatement query = observer.prepareStatement("""
                        SELECT EXISTS(SELECT 1 FROM pg_locks
                          WHERE database = (SELECT oid FROM pg_database WHERE datname = current_database())
                            AND locktype = 'advisory' AND objsubid = 1 AND NOT granted
                            AND classid = (hashtext(?)::bigint >> 32)::int::oid AND objid = hashtext(?)::oid
                            AND ? = ANY(pg_blocking_pids(pid)))
                        """)) {
            query.setString(1, device);
            query.setString(2, device);
            query.setLong(3, holderPid);
            query.setQueryTimeout(1);
            do {
                if (confirmed(query)) {
                    return;
                }
                Thread.sleep(10);
            } while (System.nanoTime() < until);
        }
        throw new AssertionError("no backend blocked on the device lock\n" + activity(holder));
    }

    private static void confirm(Connection holder, String sql) throws Exception {
        long holderPid = backendPid(holder);
        long until = System.nanoTime() + Duration.ofSeconds(2).toNanos();
        try (Connection observer = observer(db.schema);
                PreparedStatement query = observer.prepareStatement(sql)) {
            query.setLong(1, holderPid);
            query.setQueryTimeout(1);
            do {
                if (confirmed(query)) {
                    return;
                }
                Thread.sleep(10);
            } while (System.nanoTime() < until);
        }
        throw new AssertionError("lock wait not confirmed\n" + sql + "\n" + activity(holder));
    }

    /** A cancelled probe stays on the observer connection and leaves the holder's transaction alone. */
    private static boolean confirmed(PreparedStatement query) throws SQLException {
        try (ResultSet rs = query.executeQuery()) {
            rs.next();
            return rs.getBoolean(1);
        } catch (SQLException e) {
            String state = e.getSQLState();
            if ("57014".equals(state) || "40P01".equals(state)) {
                return false;
            }
            throw e;
        }
    }

    private static long backendPid(Connection holder) throws SQLException {
        try (Statement st = holder.createStatement();
                ResultSet rs = st.executeQuery("SELECT pg_backend_pid()")) {
            rs.next();
            return rs.getLong(1);
        }
    }

    private static Connection observer(String schema) throws SQLException {
        assertThat(schema).matches("test_[0-9a-f]{8}");
        Connection connection = openHolder(db.dsn);
        try (Statement st = connection.createStatement()) {
            st.execute("SET search_path TO \"" + schema + "\"");
        } catch (SQLException e) {
            connection.close();
            throw e;
        }
        return connection;
    }

    private static String activity(Connection holder) {
        StringBuilder out = new StringBuilder();
        try (Statement st = holder.createStatement();
                ResultSet rs = st.executeQuery("""
                        SELECT pid, state, wait_event_type, wait_event, left(query, 200)
                          FROM pg_stat_activity WHERE datname = current_database()
                        """)) {
            while (rs.next()) {
                out.append(rs.getInt(1)).append('\t').append(rs.getString(2)).append('\t')
                        .append(rs.getString(3)).append('\t').append(rs.getString(4)).append('\t')
                        .append(rs.getString(5)).append('\n');
            }
        } catch (SQLException e) {
            out.append("activity failed: ").append(e.getMessage());
        }
        return out.toString();
    }

    private static void execute(Connection holder, String sql) throws SQLException {
        try (Statement st = holder.createStatement()) {
            st.execute(sql);
        }
    }

    private static void query(Connection holder, String sql, String text, UUID id) throws SQLException {
        try (PreparedStatement ps = holder.prepareStatement(sql)) {
            if (text != null) {
                ps.setString(1, text);
            }
            if (id != null) {
                ps.setObject(1, id);
            }
            try (ResultSet rs = ps.executeQuery()) {
                if (!rs.next()) {
                    throw new SQLException("lock query returned no row: " + sql);
                }
            }
        }
    }

    private static void rollback(Connection holder) {
        try {
            if (holder != null && !holder.isClosed()) {
                holder.rollback();
            }
        } catch (SQLException ignored) {
            // the holder is closed by the caller
        }
    }

    private static Connection openHolder(String dsn) throws SQLException {
        URI u = URI.create(dsn);
        String[] userInfo = u.getUserInfo().split(":", 2);
        String user = URLDecoder.decode(userInfo[0], StandardCharsets.UTF_8);
        String password = URLDecoder.decode(userInfo[1], StandardCharsets.UTF_8);
        String url = "jdbc:postgresql://" + u.getHost() + ":" + u.getPort() + u.getPath() + "?sslmode=disable";
        return DriverManager.getConnection(url, user, password);
    }

    private static Outcome call(int childPort, Saved saved, int timeoutMs) {
        long sent = System.nanoTime();
        try (RawHttp.Conn conn = new RawHttp.Conn(childPort)) {
            conn.socket.setSoTimeout(timeoutMs);
            conn.send(RawHttp.request(saved.method(), saved.path(), saved.body(), saved.headers()));
            RawHttp.Response response = conn.read(saved.method());
            return new Outcome(response.status(), response.text(), millis(sent), "");
        } catch (Throwable e) {
            return new Outcome(-1, "", millis(sent), e.getClass().getSimpleName() + ": " + e.getMessage());
        }
    }

    private static void joinAll(List<Thread> threads, Duration bound) throws InterruptedException {
        for (Thread thread : threads) {
            if (!thread.join(bound)) {
                thread.interrupt();
                thread.join(Duration.ofSeconds(2));
            }
        }
    }

    private static Path writeLauncher() throws IOException {
        Path jar = Path.of("target", "control-api.jar").toAbsolutePath();
        assertThat(jar).as("control-api jar").exists();
        Path dir = Path.of("target", "it-bin");
        Files.createDirectories(dir);
        Path script = dir.resolve("control-api-cleared-route").toAbsolutePath();
        String java = Path.of(System.getProperty("java.home"), "bin", "java").toString();
        Files.writeString(script, "#!/bin/sh\nexec \"" + java + "\" " + TestThreads.childJvmOptions()
                + "${FLEETRELAY_JAVA_OPTS-} -jar \"" + jar + "\"\n");
        Files.setPosixFilePermissions(script, PosixFilePermissions.fromString("rwxr-xr-x"));
        return script;
    }

    private static Map<String, String> env(String dsn, String redisAddress, int pool) {
        Map<String, String> env = ControlApiProcessIT.env("127.0.0.1:0");
        env.put("DATABASE_URL", dsn + (dsn.contains("?") ? "&" : "?") + "pool_max_conns=" + pool);
        env.put("REDIS_ADDR", redisAddress);
        env.put("FLEETRELAY_JAVA_OPTS", "-D" + PgBounds.CALL_PROPERTY + "=" + CALL_MS
                + " -D" + PgBounds.READ_PROPERTY + "=" + READ_MS
                + " -D" + ControlRouter.STORE_BOUND_PROPERTY + "=" + STORE_BOUND_MS);
        return env;
    }

    private static String jsonString(String json, String key) {
        String needle = "\"" + key + "\":\"";
        int i = json.indexOf(needle);
        if (i < 0) {
            throw new AssertionError("missing " + key + " in " + json);
        }
        int start = i + needle.length();
        return json.substring(start, json.indexOf('"', start));
    }

    private static long jsonLong(String json, String key) {
        String needle = "\"" + key + "\":";
        int i = json.indexOf(needle);
        if (i < 0) {
            throw new AssertionError("missing " + key + " in " + json);
        }
        int start = i + needle.length();
        int end = start;
        while (end < json.length() && Character.isDigit(json.charAt(end))) {
            end++;
        }
        return Long.parseLong(json.substring(start, end));
    }

    private static long millis(long t0) {
        return Duration.ofNanos(System.nanoTime() - t0).toMillis();
    }

    private static String tail(ManagedProcess running) {
        if (running == null) {
            return "";
        }
        try {
            String text = Files.readString(running.logFile());
            return text.length() <= 2000 ? text : text.substring(text.length() - 2000);
        } catch (IOException e) {
            return e.toString();
        }
    }

    static synchronized void record(String test, String route, String measurement, long value, long limit)
            throws IOException {
        Files.createDirectories(TSV.getParent());
        if (!Files.exists(TSV)) {
            Files.writeString(TSV, "utc\tcase\troute\tmeasurement\tms\tlimit\n", StandardCharsets.UTF_8);
        }
        Files.writeString(TSV, Instant.now() + "\t" + test + "\t" + route + "\t" + measurement + "\t" + value + "\t"
                + limit + "\n", StandardCharsets.UTF_8, StandardOpenOption.APPEND);
    }
}
