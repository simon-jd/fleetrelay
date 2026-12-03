package dev.fleetrelay.store;

import java.io.IOException;
import java.net.Socket;
import java.sql.Connection;
import java.sql.SQLException;
import java.sql.SQLTimeoutException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.locks.ReentrantLock;
import java.util.function.Supplier;
import org.postgresql.jdbc.PgConnection;

/**
 * The per-call watchdog of {@link PgBounds#call}: Go's context deadline on a store call, which pgconn turns into a
 * deadline on the connection. Every public store call runs in {@link #guard}; the pooled connection it borrows is
 * attached ({@link BoundedDataSource#getConnection}) and detached right before it goes back
 * ({@link BoundedDataSource#shouldClose}).
 *
 * <p>On expiry, under the call's lock, the call moves from ACTIVE to FIRED and its attached connections are taken.
 * Outside the lock, on one virtual thread per connection, the connection's plain TCP socket is closed (the socket
 * under TLS, from {@link PgTransportFactory}) and then the connection is aborted. Closing the plain socket fails a
 * blocked read or write at once and lets the TLS layer release its output lock, which pgjdbc's {@code abort} alone
 * would wait for. The watchdog thread never does I/O. A connection attached when the call fired is evicted from the
 * pool on detach, before it is returned; a borrow that completes after the call fired goes back unused and fails with
 * {@link SQLTimeoutException}. Attach, detach and expire share the call's lock, so the watchdog never touches a
 * connection the call has already returned.
 */
final class StoreDeadline implements AutoCloseable {

    /** What expiry does to an attached connection. */
    enum Mode {
        /** Close the plain socket, then abort (production). */
        CLOSE_THEN_ABORT,
        /** Abort only: the in-build negative control that shows the socket close is what ends a TLS write. */
        ABORT_ONLY
    }

    /** What the watchdog needs from the pool. None of these block. */
    interface Pool {
        /** The plain socket under {@code c}, or null. */
        Socket transportOf(Connection c);

        /** Resolved while {@code c} is open: aborts its physical connection. */
        Runnable aborter(Connection c);

        /** Removes {@code c}'s entry from the pool so it is never handed out again. */
        void evict(Connection c);
    }

    /** Aborts through pgjdbc on the calling thread. */
    static Runnable pgAborter(Connection c) {
        PgConnection pg;
        try {
            pg = c.unwrap(PgConnection.class);
        } catch (SQLException e) {
            return () -> {};
        }
        return () -> {
            try {
                pg.abort(Runnable::run);
            } catch (SQLException | RuntimeException ignored) {
                // the connection is already closed or broken
            }
        };
    }

    private static final ScopedValue<Call> CURRENT = ScopedValue.newInstance();

    /** The call bound on this thread, or null ({@code ScopedValue.orElse} rejects a null default). */
    private static Call current() {
        return CURRENT.isBound() ? CURRENT.get() : null;
    }

    private final Duration bound;
    private final Mode mode;
    private final Pool pool;
    private final ScheduledThreadPoolExecutor timer;
    private final Set<Call> active = ConcurrentHashMap.newKeySet();

    StoreDeadline(Duration bound, Mode mode, Pool pool) {
        if (!bound.isPositive()) {
            throw new IllegalArgumentException("store call bound must be positive");
        }
        this.bound = bound;
        this.mode = mode;
        this.pool = pool;
        this.timer = new ScheduledThreadPoolExecutor(1,
                Thread.ofPlatform().daemon().name("fleetrelay-store-deadline").factory());
        this.timer.setRemoveOnCancelPolicy(true);
    }

    Duration bound() {
        return bound;
    }

    /**
     * Runs {@code body} as one store call. A call already bound on this thread (a store method that calls another
     * one) keeps its deadline.
     */
    <T> T guard(Supplier<T> body) {
        if (CURRENT.isBound()) {
            return body.get();
        }
        Call call = new Call();
        // Registered before its timer, so fireAll (store close) cannot miss a call that is starting.
        active.add(call);
        ScheduledFuture<?> entry;
        try {
            entry = timer.schedule(call::expire, bound.toNanos(), TimeUnit.NANOSECONDS);
        } catch (RejectedExecutionException closed) {
            // The store is closed; its pool rejects the call.
            active.remove(call);
            return body.get();
        }
        try {
            return ScopedValue.where(CURRENT, call).call(body::get);
        } finally {
            call.done();
            entry.cancel(false);
            active.remove(call);
        }
    }

    /** Right after the pool hands out {@code c} on a guarded thread. */
    void attach(Connection c) throws SQLException {
        Call call = current();
        if (call != null) {
            call.attach(c);
        }
    }

    /** Right before {@code c} goes back to the pool. */
    void detach(Connection c) {
        Call call = current();
        if (call != null) {
            call.detach(c);
        }
    }

    /** Expires every active call now and waits up to {@code wait} for their sockets to close. */
    void fireAll(Duration wait) {
        List<Thread> killers = new ArrayList<>();
        for (Call call : active) {
            killers.addAll(call.expire());
        }
        long until = System.nanoTime() + wait.toNanos();
        for (Thread t : killers) {
            long left = until - System.nanoTime();
            if (left <= 0) {
                break;
            }
            try {
                t.join(Duration.ofNanos(left));
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                return;
            }
        }
    }

    /** Scheduled entries: one per call in flight (test visibility). */
    int pending() {
        return timer.getQueue().size();
    }

    /** Calls in flight (test visibility). */
    int active() {
        return active.size();
    }

    /** Connections attached to the call bound on this thread (test visibility). */
    int attachedNow() {
        Call call = current();
        return call == null ? 0 : call.attachedCount();
    }

    @Override
    public void close() {
        timer.shutdownNow();
    }

    private enum State {
        ACTIVE, FIRED, DONE
    }

    private record Attachment(Connection conn, Socket transport, Runnable aborter, boolean[] fired) {}

    /** One public store call. */
    final class Call {
        private final ReentrantLock lock = new ReentrantLock();
        private final List<Attachment> attached = new ArrayList<>(1);
        private State state = State.ACTIVE;

        void attach(Connection c) throws SQLException {
            Socket transport = mode == Mode.ABORT_ONLY ? null : pool.transportOf(c);
            Runnable aborter = pool.aborter(c);
            boolean late;
            lock.lock();
            try {
                late = state == State.FIRED;
                if (!late) {
                    attached.add(new Attachment(c, transport, aborter, new boolean[1]));
                }
            } finally {
                lock.unlock();
            }
            if (late) {
                try {
                    c.close();
                } catch (SQLException | RuntimeException e) {
                    pool.evict(c);
                }
                throw new SQLTimeoutException("store call deadline");
            }
        }

        void detach(Connection c) {
            Attachment gone = null;
            lock.lock();
            try {
                for (int i = 0; i < attached.size(); i++) {
                    if (attached.get(i).conn() == c) {
                        gone = attached.remove(i);
                        break;
                    }
                }
            } finally {
                lock.unlock();
            }
            if (gone != null && gone.fired()[0]) {
                pool.evict(c);
            }
        }

        /** ACTIVE to FIRED; returns the threads closing the attached connections. */
        List<Thread> expire() {
            List<Attachment> victims;
            lock.lock();
            try {
                if (state != State.ACTIVE) {
                    return List.of();
                }
                state = State.FIRED;
                for (Attachment a : attached) {
                    a.fired()[0] = true;
                }
                victims = List.copyOf(attached);
            } finally {
                lock.unlock();
            }
            List<Thread> killers = new ArrayList<>(victims.size());
            for (Attachment a : victims) {
                killers.add(Thread.ofVirtual().name("fleetrelay-store-expire").start(() -> kill(a)));
            }
            return killers;
        }

        int attachedCount() {
            lock.lock();
            try {
                return attached.size();
            } finally {
                lock.unlock();
            }
        }

        void done() {
            lock.lock();
            try {
                if (state == State.ACTIVE) {
                    state = State.DONE;
                }
            } finally {
                lock.unlock();
            }
        }
    }

    private void kill(Attachment a) {
        if (mode == Mode.CLOSE_THEN_ABORT && a.transport() != null) {
            try {
                a.transport().close();
            } catch (IOException ignored) {
                // already closed
            }
        }
        a.aborter().run();
    }
}
