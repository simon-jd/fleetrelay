package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.lang.reflect.InvocationHandler;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.net.Socket;
import java.sql.Connection;
import java.sql.DatabaseMetaData;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.SQLTimeoutException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import javax.sql.DataSource;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.dao.DataAccessException;
import org.springframework.jdbc.core.RowCallbackHandler;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * The watchdog's state machine without a database. Stubs record the order of what the watchdog does: closing the
 * plain socket ({@code transport}), aborting the connection, evicting it, and the call returning it ({@code close}).
 * The interleavings (expire before attach, between attach and detach, after detach), the order on expiry, the
 * threads it runs on, {@link StoreDeadline#fireAll} and the absence of leftover timer entries are pinned here; the
 * same bookkeeping under Spring's statement and transaction paths runs over {@link BoundedDataSource} with stub JDBC.
 */
class StoreDeadlineTest {

    private final List<String> events = new ArrayList<>();
    private final Map<Connection, Socket> transports = new IdentityHashMap<>();
    private final List<StoreDeadline> opened = new ArrayList<>();
    private final CountDownLatch aborted = new CountDownLatch(1);

    @AfterEach
    void close() {
        opened.forEach(StoreDeadline::close);
    }

    private void event(String what) {
        synchronized (events) {
            events.add(what + "@" + (Thread.currentThread().isVirtual() ? "virtual:" : "platform:")
                    + Thread.currentThread().getName());
        }
    }

    private List<String> events() {
        synchronized (events) {
            return List.copyOf(events);
        }
    }

    private List<String> kinds() {
        return events().stream().map(e -> e.substring(0, e.indexOf('@'))).toList();
    }

    private StoreDeadline deadline(Duration bound, StoreDeadline.Mode mode) {
        StoreDeadline d = new StoreDeadline(bound, mode, new StoreDeadline.Pool() {
            @Override
            public Socket transportOf(Connection c) {
                return transports.get(c);
            }

            @Override
            public Runnable aborter(Connection c) {
                return () -> {
                    event("abort");
                    aborted.countDown();
                };
            }

            @Override
            public void evict(Connection c) {
                event("evict");
            }
        });
        opened.add(d);
        return d;
    }

    private Socket transport() {
        return new Socket() {
            @Override
            public synchronized void close() {
                event("transport");
            }
        };
    }

    private Connection connection(boolean withTransport) {
        Connection c = stub(Connection.class, (proxy, m, args) -> {
            if (m.getName().equals("close")) {
                event("close");
            }
            return null;
        });
        if (withTransport) {
            transports.put(c, transport());
        }
        return c;
    }

    @Test
    void expiryBetweenAttachAndDetachClosesTheSocketThenAbortsOffTheWatchdogThreadAndEvictsOnDetach() throws Exception {
        StoreDeadline d = deadline(Duration.ofMillis(100), StoreDeadline.Mode.CLOSE_THEN_ABORT);
        Connection c = connection(true);
        d.guard(() -> {
            try {
                d.attach(c);
                assertThat(aborted.await(5, TimeUnit.SECONDS)).isTrue();
                d.detach(c);
            } catch (Exception e) {
                throw new AssertionError(e);
            }
            return null;
        });
        assertThat(kinds()).containsExactly("transport", "abort", "evict");
        List<String> e = events();
        assertThat(e.get(0)).contains("@virtual:fleetrelay-store-expire");
        assertThat(e.get(1)).contains("@virtual:fleetrelay-store-expire");
        assertThat(d.pending()).isZero();
        assertThat(d.active()).isZero();
    }

    @Test
    void expiryBeforeAttachReturnsTheConnectionUnusedAndFailsTheBorrow() {
        StoreDeadline d = deadline(Duration.ofMillis(50), StoreDeadline.Mode.CLOSE_THEN_ABORT);
        Connection c = connection(true);
        d.guard(() -> {
            sleep(300);
            assertThatThrownBy(() -> d.attach(c)).isInstanceOf(SQLTimeoutException.class)
                    .hasMessage("store call deadline");
            assertThat(d.attachedNow()).isZero();
            return null;
        });
        assertThat(kinds()).containsExactly("close");
    }

    @Test
    void expiryAfterDetachTouchesNothing() {
        StoreDeadline d = deadline(Duration.ofMillis(100), StoreDeadline.Mode.CLOSE_THEN_ABORT);
        Connection c = connection(true);
        d.guard(() -> {
            try {
                d.attach(c);
            } catch (SQLException e) {
                throw new AssertionError(e);
            }
            d.detach(c);
            sleep(400);
            return null;
        });
        assertThat(kinds()).isEmpty();
    }

    @Test
    void aConnectionWithoutARecordedSocketIsAbortedOnly() throws Exception {
        StoreDeadline d = deadline(Duration.ofMillis(50), StoreDeadline.Mode.CLOSE_THEN_ABORT);
        Connection c = connection(false);
        heldThroughExpiry(d, c);
        assertThat(kinds()).containsExactly("abort", "evict");
    }

    @Test
    void abortOnlyModeNeverClosesTheSocket() throws Exception {
        StoreDeadline d = deadline(Duration.ofMillis(50), StoreDeadline.Mode.ABORT_ONLY);
        Connection c = connection(true);
        heldThroughExpiry(d, c);
        assertThat(kinds()).containsExactly("abort", "evict");
    }

    @Test
    void fireAllExpiresEveryActiveCallOnce() throws Exception {
        StoreDeadline d = deadline(Duration.ofMillis(800), StoreDeadline.Mode.CLOSE_THEN_ABORT);
        int calls = 3;
        CountDownLatch attachedAll = new CountDownLatch(calls);
        CountDownLatch release = new CountDownLatch(1);
        List<Thread> threads = new ArrayList<>();
        for (int i = 0; i < calls; i++) {
            Connection c = connection(true);
            threads.add(TestThreads.callerThread().start(() -> d.guard(() -> {
                try {
                    d.attach(c);
                    attachedAll.countDown();
                    release.await();
                    d.detach(c);
                } catch (Exception e) {
                    throw new AssertionError(e);
                }
                return null;
            })));
        }
        assertThat(attachedAll.await(5, TimeUnit.SECONDS)).isTrue();
        d.fireAll(Duration.ofSeconds(2));
        assertThat(kinds()).filteredOn("transport"::equals).hasSize(calls);
        assertThat(kinds()).filteredOn("abort"::equals).hasSize(calls);
        sleep(1200);
        assertThat(kinds()).as("the scheduled expiry finds the calls fired").hasSize(2 * calls);
        release.countDown();
        for (Thread t : threads) {
            t.join(5000);
        }
        assertThat(kinds()).filteredOn("evict"::equals).hasSize(calls);
        assertThat(d.active()).isZero();
    }

    @Test
    void disarmedCallsLeaveNoWatchdogEntries() {
        StoreDeadline d = deadline(Duration.ofSeconds(30), StoreDeadline.Mode.CLOSE_THEN_ABORT);
        for (int i = 0; i < 2000; i++) {
            d.guard(() -> {
                assertThat(d.pending()).isEqualTo(1);
                return null;
            });
        }
        assertThat(d.pending()).isZero();
        assertThat(d.active()).isZero();
    }

    @Test
    void aNestedCallKeepsTheOuterDeadline() {
        StoreDeadline d = deadline(Duration.ofSeconds(30), StoreDeadline.Mode.CLOSE_THEN_ABORT);
        d.guard(() -> d.guard(() -> {
            assertThat(d.pending()).isEqualTo(1);
            assertThat(d.active()).isEqualTo(1);
            return null;
        }));
        assertThat(d.pending()).isZero();
    }

    @Test
    void afterCloseCallsRunWithoutAWatchdog() {
        StoreDeadline d = deadline(Duration.ofSeconds(30), StoreDeadline.Mode.CLOSE_THEN_ABORT);
        d.close();
        assertThat(d.guard(() -> 7)).isEqualTo(7);
    }

    /** Spring's statement and transaction paths over {@link BoundedDataSource}: every borrow is detached once. */
    @Test
    void springPathsStayBalanced() {
        StoreDeadline d = deadline(Duration.ofSeconds(30), StoreDeadline.Mode.CLOSE_THEN_ABORT);
        AtomicInteger borrowed = new AtomicInteger();
        AtomicInteger returned = new AtomicInteger();
        List<String> txEvents = new ArrayList<>();
        DataSource stubPool = stubDataSource(borrowed, returned, txEvents);
        BoundedDataSource bounded = new BoundedDataSource(stubPool, d);
        JdbcClient jdbc = JdbcClient.create(bounded);
        TransactionTemplate tx = new TransactionTemplate(new StoreTransactionManager(bounded, null));
        d.guard(() -> {
            jdbc.sql("SELECT ok").query((RowCallbackHandler) rs -> {});
            assertThat(d.attachedNow()).as("after a query").isZero();
            assertThatThrownBy(() -> jdbc.sql("SELECT fail").query((RowCallbackHandler) rs -> {}))
                    .isInstanceOf(DataAccessException.class);
            assertThat(d.attachedNow()).as("after a failed statement").isZero();
            tx.execute(st -> {
                jdbc.sql("UPDATE ok").update();
                jdbc.sql("SELECT ok").query((RowCallbackHandler) rs -> {});
                assertThat(d.attachedNow()).as("inside a transaction").isEqualTo(1);
                return null;
            });
            assertThat(d.attachedNow()).as("after a commit").isZero();
            tx.execute(st -> {
                jdbc.sql("UPDATE ok").update();
                st.setRollbackOnly();
                return null;
            });
            assertThat(d.attachedNow()).as("after a rollback").isZero();
            assertThatThrownBy(() -> tx.execute(st -> jdbc.sql("UPDATE fail").update()))
                    .isInstanceOf(DataAccessException.class);
            assertThat(d.attachedNow()).as("after a failed statement in a transaction").isZero();
            return null;
        });
        assertThat(borrowed.get()).isEqualTo(5);
        assertThat(returned.get()).isEqualTo(borrowed.get());
        assertThat(txEvents).containsExactly("commit", "rollback", "rollback");
        assertThat(kinds()).isEmpty();
    }

    private void heldThroughExpiry(StoreDeadline d, Connection c) throws Exception {
        d.guard(() -> {
            try {
                d.attach(c);
                assertThat(aborted.await(5, TimeUnit.SECONDS)).isTrue();
                sleep(100);
                d.detach(c);
            } catch (Exception e) {
                throw new AssertionError(e);
            }
            return null;
        });
    }

    private static void sleep(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new AssertionError(e);
        }
    }

    private static DataSource stubDataSource(AtomicInteger borrowed, AtomicInteger returned, List<String> txEvents) {
        return stub(DataSource.class, (proxy, m, args) -> {
            if (m.getName().equals("getConnection")) {
                borrowed.incrementAndGet();
                return stubConnection(returned, txEvents);
            }
            return defaultValue(m);
        });
    }

    private static Connection stubConnection(AtomicInteger returned, List<String> txEvents) {
        boolean[] autoCommit = {true};
        return stub(Connection.class, (proxy, m, args) -> switch (m.getName()) {
            case "close" -> {
                returned.incrementAndGet();
                yield null;
            }
            case "getAutoCommit" -> autoCommit[0];
            case "setAutoCommit" -> {
                autoCommit[0] = (Boolean) args[0];
                yield null;
            }
            case "commit" -> {
                txEvents.add("commit");
                yield null;
            }
            case "rollback" -> {
                txEvents.add("rollback");
                yield null;
            }
            case "prepareStatement" -> stubStatement((String) args[0]);
            case "getMetaData" -> stub(DatabaseMetaData.class, (p, mm, a) -> switch (mm.getName()) {
                case "getDatabaseProductName" -> "PostgreSQL";
                default -> defaultValue(mm);
            });
            default -> defaultValue(m);
        });
    }

    private static PreparedStatement stubStatement(String sql) {
        boolean fail = sql.contains("fail");
        return stub(PreparedStatement.class, (proxy, m, args) -> switch (m.getName()) {
            case "executeQuery" -> {
                if (fail) {
                    throw new SQLException("stub failure", "08006");
                }
                yield stub(ResultSet.class, (p, mm, a) -> defaultValue(mm));
            }
            case "executeUpdate", "executeLargeUpdate" -> {
                if (fail) {
                    throw new SQLException("stub failure", "08006");
                }
                yield m.getReturnType() == long.class ? (Object) 1L : (Object) 1;
            }
            default -> defaultValue(m);
        });
    }

    @SuppressWarnings("unchecked")
    static <T> T stub(Class<T> iface, InvocationHandler handler) {
        return (T) Proxy.newProxyInstance(StoreDeadlineTest.class.getClassLoader(), new Class<?>[] {iface},
                (proxy, m, args) -> switch (m.getName()) {
                    case "equals" -> proxy == args[0];
                    case "hashCode" -> System.identityHashCode(proxy);
                    case "toString" -> iface.getSimpleName() + "@" + Integer.toHexString(System.identityHashCode(proxy));
                    case "unwrap", "isWrapperFor" -> m.getName().equals("isWrapperFor") ? false : null;
                    default -> handler.invoke(proxy, m, args);
                });
    }

    static Object defaultValue(Method m) {
        Class<?> r = m.getReturnType();
        if (r == boolean.class) {
            return false;
        }
        if (r == int.class) {
            return 0;
        }
        if (r == long.class) {
            return 0L;
        }
        if (r == short.class) {
            return (short) 0;
        }
        if (r == byte.class) {
            return (byte) 0;
        }
        if (r == double.class) {
            return 0d;
        }
        if (r == float.class) {
            return 0f;
        }
        if (r == char.class) {
            return (char) 0;
        }
        return null;
    }
}
