package dev.fleetrelay.store;

import com.zaxxer.hikari.HikariDataSource;
import com.zaxxer.hikari.util.ConcurrentBag;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Fault injection in the temporary JUnit copy only. Hold count-one notifications until two larger
 * counts have reached the real Hikari listener. No checkout, notification or dial is synthesized.
 */
final class ReorderProbe implements ConcurrentBag.IBagStateListener {
    private final ConcurrentBag.IBagStateListener delegate;
    private final CountDownLatch later = new CountDownLatch(2);
    private final AtomicInteger received = new AtomicInteger();
    private final AtomicLong delayed = new AtomicLong();
    private final List<Integer> sent = new ArrayList<>();

    ReorderProbe(PostgresStore store) throws Exception {
        var pool = ((HikariDataSource) store.dataSource()).getHikariPoolMXBean();
        var connectionBag = pool.getClass().getDeclaredField("connectionBag");
        connectionBag.setAccessible(true);
        var bag = connectionBag.get(pool);
        var listener = bag.getClass().getDeclaredField("listener");
        listener.setAccessible(true);
        delegate = (ConcurrentBag.IBagStateListener) listener.get(bag);
        if (delegate != pool || pool.getIdleConnections() != 1) {
            throw new IllegalStateException("expected the original Hikari listener and one startup ping");
        }
        listener.set(bag, this);
    }

    @Override
    public void addBagItem(int waiting) {
        received.incrementAndGet();
        if (waiting == 1) {
            long before = System.nanoTime();
            try {
                later.await(200, TimeUnit.MILLISECONDS);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            }
            delayed.addAndGet(System.nanoTime() - before);
        }
        synchronized (sent) {
            delegate.addBagItem(waiting);
            sent.add(waiting);
            if (waiting > 1) {
                later.countDown();
            }
        }
    }

    void report() {
        synchronized (sent) {
            if (received.get() != sent.size() || sent.isEmpty()) {
                throw new AssertionError("notification count mismatch");
            }
            System.out.printf("JDBC_NOTIFY received=%d delay_ns=%d sent=%s%n", received.get(), delayed.get(), sent);
        }
    }
}
