package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.fleetrelay.core.Store;
import dev.fleetrelay.core.memory.MemoryStore;
import dev.fleetrelay.store.PostgresStore;
import dev.fleetrelay.testsupport.PostgresFixture;
import java.io.IOException;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Proxy;
import java.net.URI;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.time.Duration;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

/**
 * P5-3 (I4): stopping control-api while a request is inside its store call interrupts nothing, in both thread
 * models. Tomcat's executor is external in both (Boot's virtual executor by default, the platform pool otherwise),
 * so the web server's stop neither interrupts the request thread nor logs Tomcat's executor-shutdown warning, and
 * the platform pool's {@code shutdown()} at bean destruction does not interrupt either. With PostgreSQL the request's
 * statement keeps waiting through the stop (neither the stop nor the platform-mode interrupt bridge cancels it) and
 * commits once its lock is released.
 */
class ControlApiStopInFlightIT {

    static final String VIEW = "Authorization: Bearer dev-viewer-token";
    static final String INT = "X-FleetRelay-Internal-Token: dev-internal-only";
    static final String UNKNOWN_COMMAND = "/v1/commands/00000000-0000-0000-0000-000000000000";

    @Test
    void stopWithARequestInItsStoreCallInterruptsNothing() throws Exception {
        MemoryStore memory = new MemoryStore();
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        CountDownLatch returned = new CountDownLatch(1);
        AtomicReference<Thread> requestThread = new AtomicReference<>();
        AtomicBoolean interruptedInCall = new AtomicBoolean();
        AtomicBoolean interruptedAtReturn = new AtomicBoolean();
        Store store = (Store) Proxy.newProxyInstance(Store.class.getClassLoader(), new Class<?>[] {Store.class},
                (proxy, method, args) -> {
                    if (method.getName().equals("getCommand")) {
                        requestThread.set(Thread.currentThread());
                        entered.countDown();
                        try {
                            while (!release.await(10, TimeUnit.MILLISECONDS)) {
                                if (Thread.currentThread().isInterrupted()) {
                                    interruptedInCall.set(true);
                                }
                            }
                        } catch (InterruptedException e) {
                            interruptedInCall.set(true);
                        }
                        interruptedAtReturn.set(Thread.currentThread().isInterrupted());
                        returned.countDown();
                    }
                    try {
                        return method.invoke(memory, args);
                    } catch (InvocationTargetException e) {
                        throw e.getCause();
                    }
                });
        Logger root = (Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
        ListAppender<ILoggingEvent> captured = new ListAppender<>();
        captured.start();
        root.addAppender(captured);
        ControlApiApplication.Running app = RawHttp.start(store, null);
        Thread closer = null;
        try {
            int port = app.port();
            Thread client = Thread.ofPlatform().daemon().start(() -> {
                try {
                    RawHttp.get(port, UNKNOWN_COMMAND, VIEW);
                } catch (IOException ignored) {
                    // the stop may close the connection; the store call's own outcome is what is asserted
                }
            });
            assertThat(entered.await(10, TimeUnit.SECONDS)).as("request reached the store").isTrue();
            Thread blocked = requestThread.get();
            assertThat(blocked.isVirtual()).as("request thread is virtual exactly in the default mode")
                    .isEqualTo(TestThreads.childJvmArgs().isEmpty());
            if (!TestThreads.childJvmArgs().isEmpty()) {
                // The external platform pool, not a Tomcat-owned pool, whose stop would shut it down under the request.
                assertThat(blocked.getName()).as("platform mode: request thread from the external pool")
                        .startsWith("http-pt-");
            }
            closer = Thread.ofPlatform().daemon().start(app::close);
            closer.join(Duration.ofSeconds(2));
            assertThat(blocked.isInterrupted()).as("request thread interrupted by the stop").isFalse();
            assertThat(interruptedInCall).as("request thread interrupted inside the store call").isFalse();
            release.countDown();
            assertThat(returned.await(10, TimeUnit.SECONDS)).as("store call returned after release").isTrue();
            assertThat(interruptedAtReturn).as("interrupt flag when the store call returned").isFalse();
            closer.join(Duration.ofSeconds(40));
            assertThat(closer.isAlive()).as("stop finished").isFalse();
            client.join(Duration.ofSeconds(10));
        } finally {
            release.countDown();
            if (closer == null) {
                app.close();
            }
            root.detachAppender(captured);
        }
        assertThat(captured.list).as("no Tomcat executor-shutdown warning")
                .noneMatch(e -> e.getFormattedMessage().contains("has not fully shutdown"));
        assertThat(captured.list).as("no WARN or above from Tomcat during the stop")
                .noneMatch(e -> e.getLevel().isGreaterOrEqual(ch.qos.logback.classic.Level.WARN)
                        && e.getLoggerName().startsWith("org.apache."));
    }

    @Test
    void stopWithAStatementInALockWaitDoesNotCancelIt() throws Exception {
        try (PostgresFixture db = PostgresFixture.open()) {
            PostgresStore store = PostgresStore.open(db.dsn);
            ControlApiApplication.Running app = RawHttp.start(store, null);
            Thread closer = null;
            try {
                int port = app.port();
                String device = "stop-in-flight";
                assertThat(RawHttp.post(port, "/v1/sessions", sessionBody(device), INT).status()).isEqualTo(201);
                try (Connection holder = open(db.dsn, db.schema)) {
                    holder.setAutoCommit(false);
                    try (PreparedStatement ps = holder.prepareStatement(
                            "SELECT 1 FROM devices WHERE device_id=? FOR UPDATE")) {
                        ps.setString(1, device);
                        ps.executeQuery().close();
                    }
                    AtomicReference<RawHttp.Response> reply = new AtomicReference<>();
                    Thread client = Thread.ofPlatform().daemon().start(() -> {
                        try {
                            reply.set(RawHttp.post(port, "/v1/sessions", sessionBody(device), INT));
                        } catch (IOException ignored) {
                            // the stop may close the connection; the committed row is what is asserted
                        }
                    });
                    try (Connection observer = open(db.dsn, db.schema)) {
                        long holderPid = backendPid(holder);
                        assertThat(waiting(observer, holderPid, Duration.ofSeconds(10)))
                                .as("the second POST /v1/sessions waits on the device row").isTrue();
                        closer = Thread.ofPlatform().daemon().start(app::close);
                        closer.join(Duration.ofSeconds(2));
                        assertThat(waiting(observer, holderPid, Duration.ofSeconds(1)))
                                .as("the statement still waits 2 s into the stop (not cancelled)").isTrue();
                    }
                    holder.commit();
                    client.join(Duration.ofSeconds(40));
                    closer.join(Duration.ofSeconds(40));
                    assertThat(closer.isAlive()).as("stop finished").isFalse();
                    if (reply.get() != null) {
                        assertThat(reply.get().status()).as("reply when the connection survived the stop")
                                .isEqualTo(201);
                    }
                }
                assertThat(db.jdbc.sql("SELECT count(*) FROM device_sessions WHERE device_id = ?").param(device)
                        .query(Long.class).single()).as("the waiting request committed its session").isEqualTo(2L);
            } finally {
                if (closer == null) {
                    app.close();
                }
                store.close();
            }
        }
    }

    private static String sessionBody(String device) {
        return "{\"device\":{\"device_id\":\"" + device + "\",\"display_name\":\"n\",\"adapter_type\":\"sim\","
                + "\"capabilities\":[\"PAUSE_TASK\"]},\"gateway_id\":\"gw-stop\"}";
    }

    private static Connection open(String dsn, String schema) throws SQLException {
        assertThat(schema).matches("test_[0-9a-f]{8}");
        URI u = URI.create(dsn);
        String[] userInfo = u.getUserInfo().split(":", 2);
        String user = URLDecoder.decode(userInfo[0], StandardCharsets.UTF_8);
        String password = URLDecoder.decode(userInfo[1], StandardCharsets.UTF_8);
        String url = "jdbc:postgresql://" + u.getHost() + ":" + u.getPort() + u.getPath() + "?sslmode=disable";
        Connection connection = DriverManager.getConnection(url, user, password);
        try (Statement st = connection.createStatement()) {
            st.execute("SET search_path TO \"" + schema + "\"");
        }
        return connection;
    }

    private static long backendPid(Connection connection) throws SQLException {
        try (Statement st = connection.createStatement(); ResultSet rs = st.executeQuery("SELECT pg_backend_pid()")) {
            rs.next();
            return rs.getLong(1);
        }
    }

    /** True once some backend is blocked by {@code holderPid} (polled every 10 ms until {@code within}). */
    private static boolean waiting(Connection observer, long holderPid, Duration within) throws Exception {
        long until = System.nanoTime() + within.toNanos();
        try (PreparedStatement query = observer.prepareStatement(
                "SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE pid <> pg_backend_pid() AND state = 'active'"
                        + " AND ? = ANY(pg_blocking_pids(pid)))")) {
            query.setLong(1, holderPid);
            do {
                try (ResultSet rs = query.executeQuery()) {
                    rs.next();
                    if (rs.getBoolean(1)) {
                        return true;
                    }
                }
                Thread.sleep(10);
            } while (System.nanoTime() < until);
        }
        return false;
    }
}
