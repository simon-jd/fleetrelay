package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.sql.SQLException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.concurrent.CopyOnWriteArrayList;
import org.junit.jupiter.api.Test;
import org.postgresql.Driver;
import org.postgresql.util.PSQLException;

/**
 * I4 in the store (FU-4, AM17 moved from control-api): the login bound and the virtual-thread connect executor are
 * on every connection the store opens, pooled or leadership, and a timed-out login leaves no thread or socket. The
 * assertions and numbers of {@code timedOutLoginsLeaveNoThreadOrSocket} are control-api's former
 * {@code PgConnectExecutorTest}'s. A local listener accepts and never answers the startup message. The negative
 * control with pgjdbc's own executor runs in every build.
 */
class StoreLoginBoundTest {

    static final String PLATFORM_CONNECT_THREAD = "PostgreSQL JDBC driver connection thread";

    private static PgUrl url(String s) {
        return PgUrl.build(s, PgUrl.Sources.test(Map.of(), List.of())).url;
    }

    @Test
    void defaultBounds() {
        assertThat(PgBounds.DEFAULT.call()).isEqualTo(Duration.ofSeconds(35));
        assertThat(PgBounds.DEFAULT.read()).isEqualTo(Duration.ofSeconds(35));
        assertThat(PgBounds.DEFAULT.login()).isEqualTo(Duration.ofSeconds(10));
        assertThat(PgBounds.DEFAULT.leaderRead()).isEqualTo(Duration.ofSeconds(2));
        assertThat(PgBounds.DEFAULT.virtualConnect()).isTrue();
        assertThat(PgBounds.NONE.call()).isZero();
        assertThat(PgBounds.NONE.virtualConnect()).isFalse();
    }

    @Test
    void poolPropertiesCarryTheBounds() {
        Properties p = PgBounds.DEFAULT.poolProperties(url("postgres://u:p@h:5432/d?sslmode=disable"));
        assertThat(p.getProperty("loginTimeout")).isEqualTo("10");
        assertThat(p.getProperty("socketTimeout")).isEqualTo("35");
        assertThat(p.getProperty("connectExecutor")).isEqualTo("dev.fleetrelay.store.PgConnectExecutor");
        assertThat(p.getProperty("stringtype")).isEqualTo("unspecified");
        assertThat(PgBounds.DEFAULT.poolProperties(url("postgres://u:p@h/d?connect_timeout=4"))
                .getProperty("loginTimeout")).isEqualTo("4");
        assertThat(PgBounds.DEFAULT.poolProperties(url("postgres://u:p@h/d?connect_timeout=30"))
                .getProperty("loginTimeout")).isEqualTo("10");
        assertThat(PgBounds.DEFAULT.poolProperties(url("postgres://u:p@h/d?connect_timeout=0"))
                .getProperty("loginTimeout")).isEqualTo("10");
        assertThat(PgBounds.DEFAULT.withLogin(Duration.ofMillis(1500)).poolProperties(url("postgres://u:p@h/d"))
                .getProperty("loginTimeout")).isEqualTo("1.5");
        assertThat(PgBounds.DEFAULT.withRead(Duration.ofMillis(2500)).poolProperties(url("postgres://u:p@h/d"))
                .getProperty("socketTimeout")).isEqualTo("3");

        Properties leader = PgBounds.DEFAULT.leaderProperties(url("postgres://u:p@h/d"));
        assertThat(leader.getProperty("socketTimeout")).isEqualTo("2");
        assertThat(leader.getProperty("loginTimeout")).isEqualTo("10");
        assertThat(leader.getProperty("connectExecutor")).isEqualTo(PgConnectExecutor.class.getName());

        Properties none = PgBounds.NONE.poolProperties(url("postgres://u:p@h/d"));
        assertThat(none.stringPropertyNames()).doesNotContain("socketTimeout", "loginTimeout", "connectExecutor");
    }

    @Test
    void poolBudgets() {
        long[][] cases = {
            {35_000, 2_000, 30_000},
            {10_000, 2_000, 6_000},
            {3_000, 750, 1_500},
        };
        for (long[] c : cases) {
            PgBounds b = PgBounds.DEFAULT.withCall(Duration.ofMillis(c[0]));
            assertThat(b.validation().toMillis()).as("V for %d", c[0]).isEqualTo(c[1]);
            assertThat(b.connectionTimeout().toMillis()).as("connectionTimeout for %d", c[0]).isEqualTo(c[2]);
            assertThat(b.connectionTimeout().plus(b.validation().multipliedBy(2)))
                    .as("a borrow ends within the call bound (%d)", c[0]).isLessThanOrEqualTo(b.call());
        }
        PgBounds off = PgBounds.DEFAULT.withCall(Duration.ZERO);
        assertThat(off.validation()).isEqualTo(Duration.ofSeconds(5));
        assertThat(off.connectionTimeout()).isEqualTo(Duration.ofSeconds(30));
        for (long call : new long[] {750, 751}) {
            PgBounds admitted = PgBounds.DEFAULT.withCall(Duration.ofMillis(call));
            assertThat(admitted.validation().toMillis()).as("V for %d", call).isGreaterThanOrEqualTo(250);
            assertThat(admitted.connectionTimeout().toMillis()).as("connectionTimeout for %d", call)
                    .isGreaterThanOrEqualTo(250);
            assertThat(admitted.validation().toNanos() % 1_000_000L).as("V whole ms").isZero();
            assertThat(admitted.connectionTimeout().toNanos() % 1_000_000L).as("checkout whole ms").isZero();
            assertThat(admitted.connectionTimeout().plus(admitted.validation().multipliedBy(2)))
                    .as("a borrow ends within the call bound (%d)", call).isLessThanOrEqualTo(admitted.call());
        }
        assertThat(PgBounds.DEFAULT.call()).isEqualTo(Duration.ofSeconds(35));
        assertThat(PgBounds.DEFAULT.validation()).isEqualTo(Duration.ofSeconds(2));
        assertThat(PgBounds.DEFAULT.connectionTimeout()).isEqualTo(Duration.ofSeconds(30));
    }

    @Test
    void positiveCallBelow750MillisecondsIsRejected() {
        for (Duration tooShort : List.of(Duration.ofMillis(1), Duration.ofMillis(50), Duration.ofMillis(749),
                Duration.ofNanos(500_000))) {
            assertThatThrownBy(() -> PgBounds.DEFAULT.withCall(tooShort)).as("%s", tooShort)
                    .isInstanceOf(IllegalArgumentException.class)
                    .hasMessageContaining("750")
                    .hasMessageContaining("ms");
        }
        assertThat(PgBounds.NONE.call()).isZero();
        assertThat(PgBounds.DEFAULT.withCall(Duration.ZERO).call()).isZero();
        assertThat(PgBounds.DEFAULT.withCall(Duration.ofMillis(-5)).call()).isZero();
    }

    @Test
    void timedOutLoginsLeaveNoThreadOrSocket() throws Exception {
        try (SilentListener silent = new SilentListener()) {
            PgBounds bounds = PgBounds.DEFAULT.withLogin(Duration.ofSeconds(1));
            Properties props = bounds.poolProperties(url(silent.url()));
            List<Long> millis = timedOutLogins(silent, props, 24);
            assertThat(millis).allSatisfy(ms -> assertThat(ms).isLessThan(3000L));
            assertNothingLeft(silent, 20);
        }
    }

    /** Negative control: pgjdbc's platform connect thread stays blocked in its read and keeps the socket. */
    @Test
    void withTheDriverExecutorAThreadStaysBehind() throws Exception {
        try (SilentListener silent = new SilentListener()) {
            PgBounds bounds = PgBounds.DEFAULT.withLogin(Duration.ofSeconds(1)).withRead(Duration.ZERO)
                    .withVirtualConnect(false);
            Properties props = bounds.poolProperties(url(silent.url()));
            assertThat(props.getProperty("connectExecutor")).isNull();
            timedOutLogins(silent, props, 4);
            assertThatThrownBy(() -> assertNothingLeft(silent, 4)).isInstanceOf(AssertionError.class);
        }
        long until = System.nanoTime() + Duration.ofSeconds(5).toNanos();
        while (System.nanoTime() < until && !platformConnectThreads().isEmpty()) {
            Thread.sleep(50);
        }
    }

    @Test
    void openFailsWithinTheLoginBound() throws Exception {
        try (SilentListener silent = new SilentListener()) {
            long t0 = System.nanoTime();
            assertThatThrownBy(() -> PostgresStore.open(silent.url(),
                    PgBounds.DEFAULT.withLogin(Duration.ofSeconds(1))))
                    .hasStackTraceContaining("Connection attempt timed out");
            assertThat(Duration.ofNanos(System.nanoTime() - t0)).isLessThan(Duration.ofSeconds(3));
            assertNothingLeft(silent, 1);
        }
    }

    @Test
    void leaderAcquireFailsWithinTheBound() throws Exception {
        try (SilentListener silent = new SilentListener()) {
            long t0 = System.nanoTime();
            assertThatThrownBy(() -> DispatcherLeadership.tryAcquire(url(silent.url()),
                    PgBounds.DEFAULT.withLogin(Duration.ofSeconds(2))))
                    .isInstanceOf(StoreException.class)
                    .hasStackTraceContaining("Connection attempt timed out");
            assertThat(Duration.ofNanos(System.nanoTime() - t0)).isLessThan(Duration.ofSeconds(3));
            assertNothingLeft(silent, 1);
        }
    }

    /** {@code n} concurrent logins against the listener; each fails with pgjdbc's login timeout. */
    static List<Long> timedOutLogins(SilentListener silent, Properties props, int n) throws InterruptedException {
        Driver driver = new Driver();
        List<Throwable> results = new CopyOnWriteArrayList<>();
        List<Long> millis = new CopyOnWriteArrayList<>();
        List<Thread> attempts = new ArrayList<>();
        for (int i = 0; i < n; i++) {
            attempts.add(Thread.ofVirtual().start(() -> {
                long t0 = System.nanoTime();
                try {
                    driver.connect(silent.jdbcUrl(), props).close();
                    results.add(new AssertionError("connected to a silent listener"));
                } catch (SQLException e) {
                    results.add(e);
                }
                millis.add(Duration.ofNanos(System.nanoTime() - t0).toMillis());
            }));
        }
        for (Thread t : attempts) {
            t.join(10_000);
        }
        assertThat(results).hasSize(n).allSatisfy(e -> assertThat(e).isInstanceOf(PSQLException.class)
                .hasMessageContaining("Connection attempt timed out"));
        return millis;
    }

    /**
     * The shared leak assertion: within 5 s every accepted socket sees the client close, no platform connect thread
     * is alive and no attempt is still running on the store's executor.
     */
    static void assertNothingLeft(SilentListener silent, int minAccepted) throws InterruptedException {
        long deadline = System.nanoTime() + Duration.ofSeconds(5).toNanos();
        while (System.nanoTime() < deadline && !(silent.acceptedCount() >= minAccepted && silent.allClientsClosed()
                && platformConnectThreads().isEmpty() && PgConnectExecutor.RUNNING.get() == 0)) {
            Thread.sleep(50);
        }
        assertThat(silent.acceptedCount()).as("accepted sockets").isGreaterThanOrEqualTo(minAccepted);
        assertThat(silent.allClientsClosed()).as("every accepted socket saw the client close").isTrue();
        assertThat(platformConnectThreads()).as("platform connect threads").isEmpty();
        assertThat(PgConnectExecutor.RUNNING.get()).as("running attempts").isZero();
    }

    static List<String> platformConnectThreads() {
        List<String> names = new ArrayList<>();
        for (Thread t : Thread.getAllStackTraces().keySet()) {
            if (t.isAlive() && t.getName().equals(PLATFORM_CONNECT_THREAD)) {
                names.add(t.getName());
            }
        }
        return names;
    }
}
