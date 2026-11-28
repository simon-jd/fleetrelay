package dev.fleetrelay.gateway.ws;

import java.io.IOException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.Future;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * W4 decorator. Records every send and close: the calling thread must be the session's writer (named
 * {@code ws-writer-<id>}, the same thread every time), calls must not overlap, a send must not start before the
 * previous send's future completed, and the caller must not be interrupted on entry. Optionally fails the Nth send.
 */
final class RecordingSink implements SessionSink {

    static final List<RecordingSink> ALL = Collections.synchronizedList(new ArrayList<>());

    final SessionSink inner;
    final List<String> violations = Collections.synchronizedList(new ArrayList<>());
    final List<String> closes = Collections.synchronizedList(new ArrayList<>());
    final AtomicInteger sends = new AtomicInteger();
    /** Sends whose future was not yet complete when sendAsync returned (the transport pushed back). */
    final AtomicInteger pendingOnReturn = new AtomicInteger();
    private volatile long lastBlocking = -1;
    private final AtomicInteger active = new AtomicInteger();
    private volatile Thread owner;
    private volatile Future<Void> last;
    volatile int failSendAt = -1;

    RecordingSink(SessionSink inner) {
        this.inner = inner;
        ALL.add(this);
    }

    static void install() {
        ALL.clear();
        ConsoleHooks.sinkWrapper = RecordingSink::new;
    }

    private void enter(String what) {
        Thread t = Thread.currentThread();
        if (!t.getName().startsWith("ws-writer-")) {
            violations.add(what + " on " + t.getName());
        }
        if (owner == null) {
            owner = t;
        } else if (owner != t) {
            violations.add(what + " on a second thread " + t.getName());
        }
        if (t.isInterrupted()) {
            violations.add(what + " entered with the interrupt flag set");
        }
        if (active.incrementAndGet() != 1) {
            violations.add(what + " overlaps another sink call");
        }
    }

    private void exit() {
        active.decrementAndGet();
    }

    @Override
    public Future<Void> sendAsync(String text) {
        enter("sendAsync");
        try {
            Future<Void> previous = last;
            if (previous != null && !previous.isDone()) {
                violations.add("sendAsync before the previous send completed");
            }
            int n = sends.incrementAndGet();
            Future<Void> f = n == failSendAt
                    ? CompletableFuture.failedFuture(new IOException("injected send failure"))
                    : inner.sendAsync(text);
            last = f;
            if (!f.isDone()) {
                pendingOnReturn.incrementAndGet();
            }
            return f;
        } finally {
            exit();
        }
    }

    @Override
    public void close(int code, String reason) throws IOException {
        enter("close");
        try {
            Future<Void> previous = last;
            // Only the documented abort closes while a send is in flight, and it arms a zero blocking timeout.
            if (previous != null && !previous.isDone() && lastBlocking != 0L) {
                violations.add("close while a send is in flight, outside the abort path");
            }
            closes.add(Thread.currentThread().getName() + " " + code + " " + reason);
            inner.close(code, reason);
        } finally {
            exit();
        }
    }

    @Override
    public void setLong(String property, long value) {
        enter("setLong");
        try {
            if (property.equals(BLOCKING_SEND_TIMEOUT)) {
                lastBlocking = value;
            }
            inner.setLong(property, value);
        } finally {
            exit();
        }
    }

    @Override
    public Object property(String property) {
        return inner.property(property);
    }

    @Override
    public long asyncSendTimeout() {
        return inner.asyncSendTimeout();
    }

    @Override
    public int maxTextBuffer() {
        return inner.maxTextBuffer();
    }

    @Override
    public int maxBinaryBuffer() {
        return inner.maxBinaryBuffer();
    }

    static List<String> allViolations() {
        List<String> out = new ArrayList<>();
        synchronized (ALL) {
            for (RecordingSink sink : ALL) {
                out.addAll(sink.violations);
            }
        }
        return out;
    }
}
