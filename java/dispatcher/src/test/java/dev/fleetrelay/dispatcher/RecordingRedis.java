package dev.fleetrelay.dispatcher;

import java.time.Duration;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Real {@code XADD}, then a hold. The positive run and control (c) wait out the listener. An interrupt does not end
 * the hold, so a cancelled batch context still gets the id back.
 */
final class RecordingRedis implements RedisOps {

    final RedisOps real;
    final boolean waitForListener;
    final AtomicInteger inFlight = new AtomicInteger();
    final AtomicLong lostAt = new AtomicLong(Long.MAX_VALUE);
    final CopyOnWriteArrayList<Long> successStarts = new CopyOnWriteArrayList<>();
    final Set<String> entered = ConcurrentHashMap.newKeySet();
    private final AtomicBoolean closed = new AtomicBoolean();
    private final Duration hold;

    RecordingRedis(RedisOps real, boolean waitForListener) {
        this(real, waitForListener, Duration.ofMillis(300));
    }

    RecordingRedis(RedisOps real, boolean waitForListener, Duration hold) {
        this.real = real;
        this.waitForListener = waitForListener;
        this.hold = hold;
    }

    @Override
    public String get(String key) {
        return real.get(key);
    }

    @Override
    public String xadd(String stream, long maxLen, Map<String, String> fields) {
        long started = System.nanoTime();
        inFlight.incrementAndGet();
        try {
            String id = real.xadd(stream, maxLen, fields);
            String event = fields.get("event_id");
            if (event != null) {
                entered.add(event);
            }
            String delivery = fields.get("delivery_id");
            if (delivery != null) {
                entered.add(delivery);
            }
            long until = started + hold.toNanos();
            while (System.nanoTime() < until || (waitForListener && lostAt.get() == Long.MAX_VALUE)) {
                if (Thread.interrupted()) {
                    // The batch context interrupts this thread. Keep the success so the caller marks the row.
                }
                try {
                    Thread.sleep(5);
                } catch (InterruptedException ignored) {
                    // sleep clears the flag. Do not restore it.
                }
            }
            successStarts.add(started);
            return id;
        } finally {
            inFlight.decrementAndGet();
        }
    }

    @Override
    public void ping() {
        real.ping();
    }

    @Override
    public void close() {
        if (closed.compareAndSet(false, true)) {
            real.close();
        }
    }
}
