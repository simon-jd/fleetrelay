package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.assertj.core.api.Assumptions.assumeThat;

import java.net.Socket;
import java.sql.Connection;
import java.sql.SQLException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;
import java.util.concurrent.locks.LockSupport;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

/**
 * The interrupt bridge of {@link StoreDeadline} (platform thread model only) against a fake pool: who registers,
 * when the periodic task exists, and that an interrupted platform caller blocked on its connection gets its call
 * expired through close-then-abort and fails with {@link OperationCancelledException}, keeping its interrupt flag.
 * The blocked socket read is simulated by a wait that ignores interrupts and ends only when the socket is closed, as
 * a platform thread in a {@code java.net} read does.
 */
class StoreInterruptBridgeTest {

    private static final Duration BOUND = Duration.ofSeconds(30);

    private final List<String> events = new ArrayList<>();
    private final List<StoreDeadline> opened = new ArrayList<>();

    @AfterEach
    void close() {
        opened.forEach(StoreDeadline::close);
    }

    private void event(String what) {
        synchronized (events) {
            events.add(what);
        }
    }

    private List<String> events() {
        synchronized (events) {
            return List.copyOf(events);
        }
    }

    /** A connection whose socket close releases {@code closed}. */
    private record Conn(Connection connection, Socket transport, CountDownLatch closed, AtomicLong closedAt) {}

    private Conn conn() {
        CountDownLatch closed = new CountDownLatch(1);
        AtomicLong closedAt = new AtomicLong();
        Connection c = StoreDeadlineTest.stub(Connection.class, (proxy, m, args) -> {
            if (m.getName().equals("close")) {
                event("close");
            }
            return StoreDeadlineTest.defaultValue(m);
        });
        Socket transport = new Socket() {
            @Override
            public synchronized void close() {
                closedAt.compareAndSet(0, System.nanoTime());
                event("transport");
                closed.countDown();
            }
        };
        return new Conn(c, transport, closed, closedAt);
    }

    private StoreDeadline deadline(ThreadModel threads, Conn... conns) {
        StoreDeadline d = new StoreDeadline(BOUND, StoreDeadline.Mode.CLOSE_THEN_ABORT, new StoreDeadline.Pool() {
            @Override
            public Socket transportOf(Connection c) {
                for (Conn conn : conns) {
                    if (conn.connection() == c) {
                        return conn.transport();
                    }
                }
                return null;
            }

            @Override
            public Runnable aborter(Connection c) {
                return () -> event("abort");
            }

            @Override
            public void evict(Connection c) {
                event("evict");
            }
        }, threads);
        opened.add(d);
        return d;
    }

    /** Runs {@code body} on a new thread of the given kind and returns what it threw, or null. */
    private static Throwable onThread(boolean virtual, Runnable body) throws InterruptedException {
        AtomicReference<Throwable> thrown = new AtomicReference<>();
        Thread.Builder builder = virtual ? Thread.ofVirtual() : Thread.ofPlatform().daemon();
        Thread t = builder.start(() -> {
            try {
                body.run();
            } catch (Throwable e) {
                thrown.set(e);
            }
        });
        assertThat(t.join(Duration.ofSeconds(10))).isTrue();
        return thrown.get();
    }

    @Test
    void defaultModeNeverRegistersAPlatformCaller() throws Exception {
        StoreDeadline d = deadline(ThreadModel.VIRTUAL);
        Throwable thrown = onThread(false, () -> d.guard(() -> {
            assertThat(d.bridged()).isZero();
            assertThat(d.bridgeScheduled()).isFalse();
            assertThat(d.pending()).isEqualTo(1);
            return null;
        }));
        assertThat(thrown).isNull();
        assertThat(d.bridgeScheduled()).isFalse();
    }

    @Test
    void theDefaultConstructorFollowsTheJvmPropertyAndUnsetNeverRegisters() throws Exception {
        assumeThat(System.getProperty(StoreThreads.PROPERTY)).as("default execution only").isNull();
        StoreDeadline d = new StoreDeadline(BOUND, StoreDeadline.Mode.CLOSE_THEN_ABORT, new StoreDeadline.Pool() {
            @Override
            public Socket transportOf(Connection c) {
                return null;
            }

            @Override
            public Runnable aborter(Connection c) {
                return () -> {};
            }

            @Override
            public void evict(Connection c) {
            }
        });
        opened.add(d);
        Throwable thrown = onThread(false, () -> d.guard(() -> {
            assertThat(d.bridged()).isZero();
            assertThat(d.bridgeScheduled()).isFalse();
            return null;
        }));
        assertThat(thrown).isNull();
    }

    @Test
    void platformModeNeverRegistersAVirtualCaller() throws Exception {
        StoreDeadline d = deadline(ThreadModel.PLATFORM);
        Throwable thrown = onThread(true, () -> d.guard(() -> {
            assertThat(d.bridged()).isZero();
            assertThat(d.bridgeScheduled()).isFalse();
            return null;
        }));
        assertThat(thrown).isNull();
    }

    @Test
    void platformModeRegistersAPlatformCallerOnlyWhileItsCallRuns() throws Exception {
        StoreDeadline d = deadline(ThreadModel.PLATFORM);
        Throwable thrown = onThread(false, () -> {
            assertThat(d.guard(() -> {
                assertThat(d.bridged()).isEqualTo(1);
                assertThat(d.bridgeScheduled()).isTrue();
                assertThat(d.pending()).as("the bridge's task is not a call entry").isEqualTo(1);
                assertThat(d.guard(() -> d.bridged())).as("a nested call is not registered again").isEqualTo(1);
                return 7;
            })).isEqualTo(7);
            assertThat(d.bridged()).isZero();
            assertThat(d.bridgeScheduled()).isFalse();
        });
        assertThat(thrown).isNull();
        assertThat(d.pending()).isZero();
        assertThat(d.active()).isZero();
        assertThat(events()).isEmpty();
    }

    @Test
    void anInterruptedPlatformCallerIsExpiredAsAnInterruptWithin50Ms() throws Exception {
        Conn c = conn();
        StoreDeadline d = deadline(ThreadModel.PLATFORM, c);
        CountDownLatch attached = new CountDownLatch(1);
        AtomicReference<Throwable> thrown = new AtomicReference<>();
        AtomicBoolean flagAfter = new AtomicBoolean();
        Thread caller = Thread.ofPlatform().daemon().name("platform-caller").start(() -> {
            try {
                d.guard(() -> {
                    try {
                        d.attach(c.connection());
                    } catch (SQLException e) {
                        throw new AssertionError(e);
                    }
                    attached.countDown();
                    awaitIgnoringInterrupts(c.closed(), Duration.ofSeconds(10));
                    // a driver may clear the flag on its way out; the guard sets it again
                    Thread.interrupted();
                    d.detach(c.connection());
                    // what pgjdbc reports when its socket is closed under a read
                    throw new IllegalStateException("An I/O error occurred while sending to the backend.");
                });
            } catch (Throwable e) {
                thrown.set(e);
                flagAfter.set(Thread.currentThread().isInterrupted());
            }
        });
        assertThat(attached.await(5, TimeUnit.SECONDS)).isTrue();
        long interruptedAt = System.nanoTime();
        caller.interrupt();
        assertThat(caller.join(Duration.ofSeconds(10))).isTrue();
        assertThat(c.closedAt().get()).as("socket closed").isPositive();
        long ms = TimeUnit.NANOSECONDS.toMillis(c.closedAt().get() - interruptedAt);
        assertThat(ms).as("ms from interrupt to the socket close (bridge period %d ms)",
                StoreDeadline.BRIDGE_PERIOD.toMillis()).isLessThanOrEqualTo(5 * StoreDeadline.BRIDGE_PERIOD.toMillis());
        assertThat(thrown.get()).isInstanceOf(OperationCancelledException.class)
                .hasMessage(OperationCancelledException.MESSAGE);
        assertThat(thrown.get().getCause()).isInstanceOf(IllegalStateException.class);
        assertThat(flagAfter).as("interrupt flag kept").isTrue();
        awaitEvents(3);
        assertThat(events()).containsExactly("transport", "abort", "evict");
        assertThat(d.bridged()).isZero();
        assertThat(d.bridgeScheduled()).isFalse();
        assertThat(d.active()).isZero();
    }

    @Test
    void anUninterruptedPlatformCallerIsNeverExpiredByTheBridge() throws Exception {
        Conn c = conn();
        StoreDeadline d = deadline(ThreadModel.PLATFORM, c);
        Throwable thrown = onThread(false, () -> d.guard(() -> {
            try {
                d.attach(c.connection());
                Thread.sleep(100);
                d.detach(c.connection());
            } catch (SQLException | InterruptedException e) {
                throw new AssertionError(e);
            }
            return null;
        }));
        assertThat(thrown).isNull();
        assertThat(events()).isEmpty();
    }

    @Test
    void theTaskIsCancelledWhenTheLastRegisteredCallEnds() throws Exception {
        StoreDeadline d = deadline(ThreadModel.PLATFORM);
        CountDownLatch bothIn = new CountDownLatch(2);
        CountDownLatch releaseFirst = new CountDownLatch(1);
        CountDownLatch releaseSecond = new CountDownLatch(1);
        Thread first = Thread.ofPlatform().daemon().start(() -> d.guard(() -> {
            bothIn.countDown();
            awaitIgnoringInterrupts(releaseFirst, Duration.ofSeconds(10));
            return null;
        }));
        Thread second = Thread.ofPlatform().daemon().start(() -> d.guard(() -> {
            bothIn.countDown();
            awaitIgnoringInterrupts(releaseSecond, Duration.ofSeconds(10));
            return null;
        }));
        assertThat(bothIn.await(5, TimeUnit.SECONDS)).isTrue();
        assertThat(d.bridged()).isEqualTo(2);
        assertThat(d.bridgeScheduled()).isTrue();
        releaseFirst.countDown();
        assertThat(first.join(Duration.ofSeconds(5))).isTrue();
        assertThat(d.bridged()).isEqualTo(1);
        assertThat(d.bridgeScheduled()).as("one call still registered").isTrue();
        releaseSecond.countDown();
        assertThat(second.join(Duration.ofSeconds(5))).isTrue();
        assertThat(d.bridged()).isZero();
        assertThat(d.bridgeScheduled()).isFalse();
        assertThat(d.pending()).isZero();
    }

    /**
     * Call bound 0 in platform mode: there is no watchdog, so there is no bridge either (design §3.4). A
     * {@link StoreDeadline} cannot exist without a positive bound, and a store without bounds has none; with the bound
     * off, an interrupt does not end a platform caller's statement (a documented gap of the platform variant).
     */
    @Test
    void callBoundZeroHasNoWatchdogAndNothingToRegister() {
        assertThatThrownBy(() -> new StoreDeadline(Duration.ZERO, StoreDeadline.Mode.CLOSE_THEN_ABORT, null,
                ThreadModel.PLATFORM)).isInstanceOf(IllegalArgumentException.class);
        PostgresStore unbounded = new PostgresStore(StoreDeadlineTest.stub(javax.sql.DataSource.class,
                (proxy, m, args) -> StoreDeadlineTest.defaultValue(m)));
        assertThat(unbounded.deadline()).isNull();
    }

    private void awaitEvents(int n) throws InterruptedException {
        long end = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
        while (events().size() < n && System.nanoTime() < end) {
            Thread.sleep(5);
        }
    }

    /**
     * Waits for {@code latch} without looking at or clearing the interrupt flag, as a platform thread blocked in a
     * {@code java.net} socket read does.
     */
    private static void awaitIgnoringInterrupts(CountDownLatch latch, Duration max) {
        long end = System.nanoTime() + max.toNanos();
        while (latch.getCount() > 0 && System.nanoTime() < end) {
            LockSupport.parkNanos(TimeUnit.MILLISECONDS.toNanos(1));
            Thread.onSpinWait();
        }
    }
}
