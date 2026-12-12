package dev.fleetrelay.dispatcher;

import dev.fleetrelay.core.model.OutboxItem;
import dev.fleetrelay.core.model.RetryCandidate;
import dev.fleetrelay.store.CommandListener;
import java.sql.SQLException;
import java.time.Instant;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.locks.ReentrantLock;
import java.util.function.Supplier;

/** Hold the first selected store call while PostgreSQL wakes the other worker. */
final class ContendedScan {
    final CountDownLatch entered = new CountDownLatch(1);
    final CountDownLatch release = new CountDownLatch(1);
    final AtomicInteger retries = new AtomicInteger();
    final AtomicInteger maxActive = new AtomicInteger();
    private final AtomicInteger active = new AtomicInteger();
    private final PrivateDb db;
    private final boolean holdRetry;
    private volatile Thread listener;

    ContendedScan(PrivateDb db, boolean holdRetry) {
        this.db = db;
        this.holdRetry = holdRetry;
    }

    CommandListener openListener() throws SQLException, InterruptedException {
        listener = Thread.currentThread();
        return db.store.openCommandListener();
    }

    DispatchStore observe(DispatchStore store) {
        return new Support.ForwardingStore(store) {
            @Override
            public List<OutboxItem> claimOutbox(int limit) {
                return duringScan(false, () -> super.claimOutbox(limit));
            }

            @Override
            public List<RetryCandidate> listRetryCandidates(Instant now, int limit) {
                retries.incrementAndGet();
                return duringScan(true, () -> super.listRetryCandidates(now, limit));
            }
        };
    }

    private <T> T duringScan(boolean retry, Supplier<T> query) {
        maxActive.accumulateAndGet(active.incrementAndGet(), Math::max);
        try {
            if (retry == holdRetry && entered.getCount() != 0) {
                entered.countDown();
                if (!release.await(10, TimeUnit.SECONDS)) {
                    throw new AssertionError("held scan was never released");
                }
            }
            return query.get();
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("held scan interrupted", interrupted);
        } finally {
            active.decrementAndGet();
        }
    }

    boolean listenerWaiting() {
        return parkedIn(listener, ReentrantLock.class.getName(), "lockInterruptibly");
    }

    static boolean parkedIn(Thread worker, String type, String method) {
        return worker != null && worker.getState() == Thread.State.WAITING
                && Arrays.stream(worker.getStackTrace())
                        .anyMatch(frame -> frame.getClassName().equals(type) && frame.getMethodName().equals(method));
    }
}
