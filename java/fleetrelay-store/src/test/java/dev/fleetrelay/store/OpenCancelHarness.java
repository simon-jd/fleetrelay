package dev.fleetrelay.store;

import com.sun.management.HotSpotDiagnosticMXBean;
import com.zaxxer.hikari.HikariDataSource;
import dev.fleetrelay.runtime.CanceledException;
import dev.fleetrelay.runtime.Ctx;
import java.lang.management.ManagementFactory;
import java.lang.reflect.Method;
import java.time.Duration;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import java.util.concurrent.locks.LockSupport;

/**
 * Child JVM for {@link OpenCancelIT}. Opens the store on {@code DATABASE_URL} inside a cancellable context, then
 * waits for one stdin byte before cancelling. After the join it dumps threads, prints a live acknowledgement, and
 * waits for a second byte before exiting.
 */
public final class OpenCancelHarness {

    /**
     * Upper bound on the adder hold. Hitting it prints {@code released=cap} and the inline assertion
     * rejects that line. It does not decide a passing run.
     */
    private static final long HOLD_CAP_NS = 20_000_000_000L;

    /** How often the hold samples the closer. The sample, not this interval, decides the release. */
    private static final long HOLD_POLL_NS = 1_000_000L;

    /** The pool {@link #capturePool} saw, for the inline-close child only. */
    private static volatile HikariDataSource captured;

    private OpenCancelHarness() {}

    public static void main(String[] args) throws Exception {
        // Inactive unless this child was started with the inline-close option. The other two tests
        // leave the hooks null.
        if (Boolean.getBoolean("fleetrelay.store.inline-close")) {
            PostgresStore.beforePing = OpenCancelHarness::capturePool;
            PostgresStore.PoolShutdown.onRelease = OpenCancelHarness::holdAdderUntilCloserObserved;
        }
        Ctx signal = Ctx.background().withCancel();
        AtomicReference<Throwable> failure = new AtomicReference<>();
        Thread caller = Thread.ofPlatform().start(() -> {
            try (PostgresStore store = signal.call(() -> {
                try {
                    return PostgresStore.open(System.getenv("DATABASE_URL"));
                } finally {
                    System.out.println("opener interrupted=" + Thread.currentThread().isInterrupted());
                }
            })) {
                failure.set(new AssertionError("unexpected open"));
                store.ping();
            } catch (Throwable expected) {
                failure.set(expected);
            }
        });
        if (System.in.read() != 1) {
            throw new AssertionError("signal command");
        }
        long start = System.nanoTime();
        signal.cancel();
        if (!caller.join(Duration.ofSeconds(5))) {
            throw new AssertionError("join timed out");
        }
        System.out.printf("joined in %d ms, outcome=%s%n", (System.nanoTime() - start) / 1_000_000L, failure.get());
        if (!(failure.get() instanceof CanceledException)) {
            throw new AssertionError(failure.get());
        }
        if (System.nanoTime() - start >= 1_500_000_000L) {
            throw new AssertionError("slow cancellation");
        }
        Thread.sleep(1800);
        ManagementFactory.getPlatformMXBean(HotSpotDiagnosticMXBean.class)
                .dumpThreads(args[0], HotSpotDiagnosticMXBean.ThreadDumpFormat.TEXT_PLAIN);
        System.out.printf("connector tasks=%d, holder tokens=%d%n", PgConnectExecutor.RUNNING.get(),
                PgTransportFactory.registered());
        System.out.println("JVM-LIVE-ACK");
        System.out.flush();
        if (System.in.read() != 2) {
            throw new AssertionError("peer-not-confirmed");
        }
    }

    /**
     * {@code PostgresStore.open} is on this stack, once, in this child. Its local {@code PoolShutdown}
     * already has the pool installed. Reading that local needs the JDK stack walker opened to this
     * child ({@code --add-opens java.base/java.lang}).
     */
    private static void capturePool() {
        captured = poolOnStack();
        if (captured == null) {
            throw new IllegalStateException("inline close could not see the pool");
        }
    }

    private static HikariDataSource poolOnStack() {
        try {
            Class<?> live = Class.forName("java.lang.LiveStackFrame");
            Method walkerFactory = live.getMethod("getStackWalker");
            walkerFactory.setAccessible(true);
            Object walker = walkerFactory.invoke(null);
            Method walk = walker.getClass().getMethod("walk", java.util.function.Function.class);
            Method localsOf = live.getMethod("getLocals");
            localsOf.setAccessible(true);
            Object found = walk.invoke(walker, (java.util.function.Function<java.util.stream.Stream<?>, Object>) frames ->
                    frames.map(frame -> localPool(localsOf, frame)).filter(java.util.Objects::nonNull).findFirst()
                            .orElse(null));
            return (HikariDataSource) found;
        } catch (ReflectiveOperationException failure) {
            throw new IllegalStateException(failure);
        }
    }

    private static HikariDataSource localPool(Method localsOf, Object frame) {
        Object[] locals;
        try {
            locals = (Object[]) localsOf.invoke(frame);
        } catch (ReflectiveOperationException failure) {
            throw new IllegalStateException(failure);
        }
        if (locals == null) {
            return null;
        }
        for (Object local : locals) {
            if (local instanceof PostgresStore.PoolShutdown shutdown && shutdown.pool != null) {
                return shutdown.pool;
            }
        }
        return null;
    }

    /**
     * Keeps Hikari's connection-adder executor from reaching {@code TERMINATED} until the closing
     * thread has either left {@code HikariPool.shutdown} or is parked inside its first
     * {@code awaitTermination}. This hook runs on that thread ({@code onRelease}): the interrupted
     * caller for an inline close, {@code fleetrelay-pg-close} otherwise. The release does not use a
     * fixed delay. A queued or running task means the executor is not terminated, so an interrupted
     * caller throws out of the wait and the housekeeper is left in place.
     */
    private static void holdAdderUntilCloserObserved() {
        HikariDataSource dataSource = captured;
        if (dataSource == null) {
            throw new IllegalStateException("inline close did not capture the pool");
        }
        // Recorded before the task is queued. pool.close has not started, so this is the thread
        // that will run HikariPool.shutdown.
        Thread closer = Thread.currentThread();
        ThreadPoolExecutor adder = adder(dataSource);
        AtomicBoolean started = new AtomicBoolean();
        Runnable hold = () -> {
            started.set(true);
            long cap = System.nanoTime() + HOLD_CAP_NS;
            while (!adder.isShutdown()) {
                if (System.nanoTime() >= cap) {
                    reportHold("cap", adder);
                    return;
                }
                LockSupport.parkNanos(HOLD_POLL_NS);
            }
            reportHold(releaseReason(closer, cap), adder);
        };
        boolean accepted = false;
        for (int attempt = 0; attempt < 8 && !accepted; attempt++) {
            adder.execute(hold);
            long until = System.nanoTime() + 30_000_000L;
            while (!started.get() && !adder.getQueue().contains(hold) && System.nanoTime() < until) {
                Thread.onSpinWait();
            }
            if (started.get() || adder.getQueue().contains(hold)) {
                accepted = true;
            } else {
                // The adder queue is capped at the pool size and drops a rejected task. Drop one
                // queued creator so the hold fits. The pool is already closing.
                adder.getQueue().poll();
            }
        }
        if (!accepted) {
            System.out.println("inline-hold accepted=false released=none active=" + adder.getActiveCount()
                    + " queued=" + adder.getQueue().size() + " size=" + adder.getPoolSize());
            throw new IllegalStateException("inline close could not queue the adder hold");
        }
    }

    private static void reportHold(String reason, ThreadPoolExecutor adder) {
        System.out.println("inline-hold accepted=true released=" + reason + " active=" + adder.getActiveCount()
                + " queued=" + adder.getQueue().size() + " size=" + adder.getPoolSize());
        System.out.flush();
    }

    /**
     * {@code left}: the closer is dead, or a non-empty stack no longer contains
     * {@code HikariPool.shutdown}. An empty sample is ignored so a failed walk cannot release the
     * hold. {@code waiting}: the closer is parked in {@code Condition.awaitNanos} with
     * {@code ThreadPoolExecutor.awaitTermination} on the stack. HikariCP 7.0.2 reaches that call
     * only after {@code awaitTermination} has observed that the executor is not terminated
     * ({@code runStateLessThan} against the TERMINATED bits, then {@code awaitNanos}). A closer
     * that is merely at the entry, including one parked on {@code mainLock}, does not match.
     * {@code cap}: the safety bound elapsed.
     */
    private static String releaseReason(Thread closer, long cap) {
        while (true) {
            if (!closer.isAlive() || closer.getState() == Thread.State.TERMINATED) {
                return "left";
            }
            StackTraceElement[] stack = closer.getStackTrace();
            if (stack.length > 0) {
                boolean inShutdown = false;
                boolean inAwait = false;
                boolean inConditionWait = false;
                for (StackTraceElement frame : stack) {
                    if (frameIs(frame, "com.zaxxer.hikari.pool.HikariPool", "shutdown")) {
                        inShutdown = true;
                    } else if (frameIs(frame, "java.util.concurrent.ThreadPoolExecutor", "awaitTermination")) {
                        inAwait = true;
                    } else if (conditionWait(frame)) {
                        inConditionWait = true;
                    }
                }
                if (!inShutdown) {
                    return "left";
                }
                Thread.State state = closer.getState();
                if (inAwait && inConditionWait
                        && (state == Thread.State.WAITING || state == Thread.State.TIMED_WAITING)) {
                    return "waiting";
                }
            }
            if (System.nanoTime() >= cap) {
                return "cap";
            }
            LockSupport.parkNanos(HOLD_POLL_NS);
        }
    }

    private static boolean frameIs(StackTraceElement frame, String type, String method) {
        return type.equals(frame.getClassName()) && method.equals(frame.getMethodName());
    }

    /** The park inside {@code awaitTermination}, not {@code awaitUninterruptibly}. */
    private static boolean conditionWait(StackTraceElement frame) {
        if (!"java.util.concurrent.locks.AbstractQueuedSynchronizer$ConditionObject"
                .equals(frame.getClassName())) {
            return false;
        }
        String method = frame.getMethodName();
        return "await".equals(method) || "awaitNanos".equals(method) || "awaitUntil".equals(method);
    }

    private static ThreadPoolExecutor adder(HikariDataSource dataSource) {
        try {
            java.lang.reflect.Field poolField = HikariDataSource.class.getDeclaredField("pool");
            poolField.setAccessible(true);
            Object hikari = poolField.get(dataSource);
            java.lang.reflect.Field adderField = hikari.getClass().getDeclaredField("addConnectionExecutor");
            adderField.setAccessible(true);
            return (ThreadPoolExecutor) adderField.get(hikari);
        } catch (ReflectiveOperationException failure) {
            throw new IllegalStateException(failure);
        }
    }
}
