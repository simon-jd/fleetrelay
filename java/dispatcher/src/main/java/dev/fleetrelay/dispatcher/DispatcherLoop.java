package dev.fleetrelay.dispatcher;

import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.runtime.GoClock;
import dev.fleetrelay.runtime.GoSelect;
import dev.fleetrelay.runtime.GoTicker;
import dev.fleetrelay.runtime.WorkerGroup;
import dev.fleetrelay.store.CommandListener;
import java.sql.SQLException;
import java.time.Duration;
import java.util.concurrent.locks.ReentrantLock;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Leadership check, outbox tick and retry tick on one worker group. {@code run} returns when the group context is
 * done, runs {@code beforeShutdown}, then joins and releases Redis before the leadership lock.
 */
public final class DispatcherLoop {

    private static final Logger LOG = LoggerFactory.getLogger(DispatcherLoop.class);

    /** The group {@link #run} is inside, so a release hook can see the joined threads. */
    static volatile WorkerGroup current;

    private DispatcherLoop() {}

    public static void run(Ctx signal, DispatchStore store, Leadership lead, RedisOps redis, GoClock clock,
            int maxAttempts, Runnable beforeShutdown) {
        run(signal, store, lead, redis, clock, maxAttempts, beforeShutdown, null);
    }

    static void run(Ctx signal, DispatchStore store, Leadership lead, RedisOps redis, GoClock clock,
            int maxAttempts, Runnable beforeShutdown, CommandListener.Factory listener) {
        WorkerGroup group = WorkerGroup.start(signal, () -> {
            try {
                redis.close();
            } finally {
                lead.close();
            }
        });
        current = group;
        try {
            group.worker("leadership", () -> leadership(group, signal, lead, clock));
            Runnable outbox = () -> outboxArm(group, store, redis);
            Runnable retry = () -> retryArm(group, store, redis, maxAttempts);
            if (listener == null) {
                group.worker("dispatch", () -> dispatch(group, clock, outbox, retry));
            } else {
                ReentrantLock lock = new ReentrantLock(true);
                Runnable wake = serialized(lock, group.ctx(), outbox);
                Runnable retryScan = serialized(lock, group.ctx(), retry);
                group.worker("dispatch", () -> dispatch(group, clock, wake, retryScan));
                group.worker("dispatcher-listen", () -> listen(group.ctx(), listener, wake));
            }
            while (!group.ctx().isDone()) {
                try {
                    group.ctx().awaitDone(Duration.ofDays(1));
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    signal.cancel();
                }
            }
        } finally {
            try {
                beforeShutdown.run();
            } finally {
                try {
                    group.shutdown();
                } finally {
                    if (current == group) {
                        current = null;
                    }
                }
            }
        }
    }

    private static void leadership(WorkerGroup group, Ctx signal, Leadership lead, GoClock clock) {
        GoTicker ticker = GoTicker.start(clock, Duration.ofSeconds(1));
        try {
            GoSelect.loop(group.ctx(), GoSelect.tick(ticker, () -> {
                Ctx check = group.ctx().withTimeout(Duration.ofSeconds(2));
                try {
                    check.call(() -> {
                        lead.check();
                        return null;
                    });
                } catch (Exception e) {
                    if (group.ctx().isDone()) {
                        return;
                    }
                    LOG.error("dispatcher leadership lost; stopping", e);
                    signal.cancel();
                } finally {
                    check.cancel();
                }
            }));
        } finally {
            ticker.stop();
        }
    }

    private static Runnable serialized(ReentrantLock lock, Ctx ctx, Runnable arm) {
        return () -> {
            try {
                lock.lockInterruptibly();
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                return;
            }
            try {
                if (!ctx.isDone()) {
                    arm.run();
                }
            } finally {
                lock.unlock();
            }
        };
    }

    private static void listen(Ctx ctx, CommandListener.Factory factory, Runnable wake) {
        final long heartbeatNanos = Duration.ofSeconds(5).toNanos();
        long backoffMillis = 100;
        try {
            while (!ctx.isDone()) {
                try (CommandListener session = factory.open()) {
                    long nextHeartbeat = System.nanoTime() + heartbeatNanos;
                    while (!ctx.isDone()) {
                        boolean notified = session.poll();
                        if (ctx.isDone()) {
                            return;
                        }
                        if (notified) {
                            wake.run();
                        } else if (System.nanoTime() - nextHeartbeat >= 0) {
                            session.heartbeat();
                            nextHeartbeat = System.nanoTime() + heartbeatNanos;
                        }
                        backoffMillis = 100;
                    }
                } catch (SQLException | RuntimeException failure) {
                    if (ctx.isDone()) {
                        return;
                    }
                    LOG.debug("dispatcher listener disconnected", failure);
                    if (ctx.awaitDone(Duration.ofMillis(backoffMillis))) {
                        return;
                    }
                    backoffMillis = Math.min(2_000, 2 * backoffMillis);
                }
            }
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        }
    }

    private static void dispatch(WorkerGroup group, GoClock clock, Runnable scanOutbox, Runnable scanRetry) {
        GoTicker outbox = GoTicker.start(clock, Duration.ofMillis(250));
        GoTicker retry = GoTicker.start(clock, Duration.ofSeconds(1));
        try {
            GoSelect.loop(group.ctx(),
                    GoSelect.tick(outbox, scanOutbox),
                    GoSelect.tick(retry, scanRetry));
        } finally {
            outbox.stop();
            retry.stop();
        }
    }

    private static void outboxArm(WorkerGroup group, DispatchStore store, RedisOps redis) {
        Ctx batch = group.ctx().withTimeout(Duration.ofSeconds(15));
        try {
            batch.call(() -> {
                Outbox.processOutboxBatch(batch, store, redis);
                return null;
            });
        } catch (Exception e) {
            LOG.warn("process outbox", e);
        } finally {
            batch.cancel();
        }
    }

    private static void retryArm(WorkerGroup group, DispatchStore store, RedisOps redis, int maxAttempts) {
        Ctx batch = group.ctx().withTimeout(Duration.ofSeconds(15));
        try {
            batch.call(() -> {
                RetryScan.scan(batch, store, redis, maxAttempts);
                return null;
            });
        } catch (Exception e) {
            LOG.warn("list retry candidates", e);
        } finally {
            batch.cancel();
        }
    }
}
