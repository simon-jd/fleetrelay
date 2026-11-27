package dev.fleetrelay.dispatcher;

import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.locks.LockSupport;

/** Real commands, with an injected failure on either side of XADD or a first call that waits until it is interrupted. */
final class FaultRedis implements RedisOps {

    final RedisOps real;
    final AtomicInteger calls = new AtomicInteger();
    boolean fail = true;
    boolean after;
    boolean slowFirst;

    FaultRedis(RedisOps real) {
        this.real = real;
    }

    @Override
    public String get(String key) {
        return real.get(key);
    }

    @Override
    public String xadd(String stream, long maxLen, Map<String, String> fields) {
        int n = calls.incrementAndGet();
        if (slowFirst && n == 1) {
            while (!Thread.currentThread().isInterrupted()) {
                LockSupport.parkNanos(20_000_000L);
            }
            Thread.currentThread().interrupt();
            throw new IllegalStateException("context canceled");
        }
        if (fail && !after) {
            throw new IllegalStateException("injected XADD response failure");
        }
        String id = real.xadd(stream, maxLen, fields);
        if (fail && after) {
            throw new IllegalStateException("injected XADD response failure");
        }
        return id;
    }

    @Override
    public void ping() {
        real.ping();
    }

    @Override
    public void close() {
        real.close();
    }
}
