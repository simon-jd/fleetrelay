package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.gateway.delivery.DeliveryLoop;
import dev.fleetrelay.relay.SlowConsumerException;
import dev.fleetrelay.runtime.Ctx;
import java.time.Duration;
import java.time.Instant;
import java.util.Objects;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Future;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Consumer;

/**
 * Platform mode only ({@code fleetrelay.threads=platform}): {@link WatchLoop}'s algorithm as a continuation, so a
 * watcher holds no thread of its own. The same fields (start, deadline {@code expires_at + 10s}, last status, index of
 * the tick last taken from Go's one-slot channel) and the same steps: {@link #step()} runs on the gateway's shared
 * tick scheduler and either schedules itself for the next tick (or the deadline) or hands one GET to the shared GET
 * pool; after the GET (on the GET thread) an error continues, a status change is pushed with the GET's
 * {@code device_id}, a failed push stops, a UI-terminal status stops, and otherwise {@link #step()} runs at once, so a
 * GET that overran a tick is followed by one immediate GET and other missed ticks are dropped. The GET keeps using the
 * session {@link Ctx}, so cancelling the session ends it on any thread.
 *
 * <p>At most one step or GET of a task runs at a time (each is started only by the previous one), so the algorithm's
 * fields need no lock. {@link #cancel()} (the session ended) cancels the scheduled step without interrupting anything
 * and the task finishes, at once or when its running GET returns. A shut-down scheduler or pool finishes the task;
 * nothing is thrown onto a tick, GET or request thread.
 */
final class WatchTask {

    private final WatchLoop.Sink sink;
    private final ConsoleControl control;
    private final Ctx ctx;
    private final String token;
    private final Command command;
    private final ScheduledExecutorService tick;
    private final ExecutorService gets;
    private final Consumer<WatchTask> onFinish;

    private final AtomicBoolean finished = new AtomicBoolean();
    private final CountDownLatch done = new CountDownLatch(1);
    private volatile boolean cancelled;
    private volatile boolean inGet;
    private volatile Future<?> scheduled;
    private volatile long droppedNanos;

    // Algorithm state: touched only by the one step or GET that runs at a time.
    private long startNanos;
    private long deadlineNanos;
    private CommandStatus last;
    private long consumed;

    WatchTask(WatchLoop.Sink sink, ConsoleControl control, Ctx ctx, String token, Command command,
            ScheduledExecutorService tick, ExecutorService gets, Consumer<WatchTask> onFinish) {
        this.sink = sink;
        this.control = control;
        this.ctx = ctx;
        this.token = token;
        this.command = command;
        this.tick = tick;
        this.gets = gets;
        this.onFinish = onFinish;
    }

    Command command() {
        return command;
    }

    /** When the push that stopped this watcher failed; 0 when no push failed. */
    long droppedNanos() {
        return droppedNanos;
    }

    /** True once the task has stopped: it holds no scheduled step and no running GET. */
    boolean finished() {
        return finished.get();
    }

    /** Waits until the task has finished; true when it finished within {@code bound}. */
    boolean awaitFinished(Duration bound) throws InterruptedException {
        return done.await(bound.toNanos(), TimeUnit.NANOSECONDS);
    }

    /** {@link WatchLoop#run()}'s start: the deadline, then the first step (which only schedules the first tick). */
    void start() {
        Instant deadlineAt = command.expiresAt().instant().plusSeconds(10);
        startNanos = System.nanoTime();
        long untilDeadline;
        try {
            untilDeadline = Duration.between(Instant.now(), deadlineAt).toNanos();
        } catch (ArithmeticException overflow) {
            untilDeadline = deadlineAt.isBefore(Instant.now()) ? -1 : Long.MAX_VALUE / 4;
        }
        if (untilDeadline <= 0) {
            finish();
            return;
        }
        deadlineNanos = startNanos + untilDeadline;
        last = command.status();
        consumed = 0;
        step();
    }

    /** The session ended: cancel the scheduled step (no interrupt) and finish, now or when the running GET returns. */
    void cancel() {
        cancelled = true;
        Future<?> next = scheduled;
        if (next != null) {
            next.cancel(false);
        }
        if (!inGet) {
            finish();
        }
    }

    /** One pass of {@link WatchLoop}'s loop up to the point where it would wait or GET. */
    void step() {
        while (true) {
            if (cancelled || finished.get() || ctx.isDone()) {
                finish();
                return;
            }
            long now = System.nanoTime();
            long fired = (now - startNanos) / WatchLoop.TICK_NANOS;
            if (fired <= consumed) {
                long nextTick = startNanos + (consumed + 1) * WatchLoop.TICK_NANOS;
                long wake = Math.min(nextTick, deadlineNanos);
                if (wake - now > 0) {
                    try {
                        scheduled = tick.schedule(this::afterWait, wake - now, TimeUnit.NANOSECONDS);
                    } catch (RejectedExecutionException shutDown) {
                        finish();
                        return;
                    }
                    if (cancelled) {
                        scheduled.cancel(false);
                        finish();
                    }
                    return;
                }
                if (System.nanoTime() - deadlineNanos >= 0) {
                    finish();
                    return;
                }
                continue;
            }
            if (now - deadlineNanos >= 0) {
                finish();
                return;
            }
            consumed = fired;
            inGet = true;
            try {
                gets.execute(this::get);
            } catch (RejectedExecutionException shutDown) {
                inGet = false;
                finish();
            }
            return;
        }
    }

    /** The wake of {@link WatchLoop}'s wait: past the deadline it returns, otherwise the loop continues. */
    private void afterWait() {
        if (cancelled || finished.get() || ctx.isDone()) {
            finish();
            return;
        }
        if (System.nanoTime() - deadlineNanos >= 0) {
            finish();
            return;
        }
        step();
    }

    /** One GET and its outcome, on a GET pool thread. */
    private void get() {
        boolean again;
        try {
            again = getOnce();
        } catch (Throwable unexpected) {
            again = false;
        }
        inGet = false;
        if (!again || cancelled) {
            finish();
            return;
        }
        step();
    }

    /** Returns true when the watcher continues. */
    private boolean getOnce() {
        if (cancelled || ctx.isDone()) {
            return false;
        }
        Command current;
        try {
            current = control.get(ctx, "/v1/commands/" + command.id(), token, Command.class);
        } catch (RuntimeException getFailed) {
            return true;
        }
        current = ConsoleSession.orZero(current);
        if (!Objects.equals(current.status(), last)) {
            boolean pushed;
            try {
                pushed = sink.push(ConsoleSession.frame("command.status", current.deviceId(), current));
            } catch (SlowConsumerException full) {
                pushed = false;
            }
            if (!pushed) {
                droppedNanos = System.nanoTime();
                return false;
            }
            last = current.status();
        }
        return !DeliveryLoop.terminalForUi(current.status());
    }

    private void finish() {
        if (finished.compareAndSet(false, true)) {
            try {
                if (onFinish != null) {
                    onFinish.accept(this);
                }
            } finally {
                done.countDown();
            }
        }
    }
}
