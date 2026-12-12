package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.model.OutboxItem;
import dev.fleetrelay.runtime.GoClock;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.TimeUnit;

/** Observe the dispatcher's production clock without changing the time or delivery of its callbacks. */
final class NotifyPhaseClock implements GoClock {
    private static final long MS = TimeUnit.MILLISECONDS.toNanos(1);
    private static final long PERIOD = 250 * MS;
    private final GoClock delegate = DispatcherClock.INSTANCE;
    private final ThreadLocal<Long> reading = new ThreadLocal<>();
    private final ThreadLocal<Arm> firing = new ThreadLocal<>();
    private final List<Fire> fires = new CopyOnWriteArrayList<>();
    private final List<Claim> claims = new CopyOnWriteArrayList<>();
    private volatile long nextOutbox;
    private volatile long nextRetry;

    enum Arm { OUTBOX, RETRY, LEADER }
    record Fire(Arm arm, long deadline, long actual) {}
    record Claim(long entry, long returned, List<OutboxItem> rows) {}

    @Override
    public long nanoTime() {
        long now = delegate.nanoTime();
        reading.set(now);
        return now;
    }

    @Override
    public ClockTask schedule(long deadline, Runnable callback) {
        Arm arm = firing.get();
        if (arm == null) {
            if ("dispatch".equals(Thread.currentThread().getName())) {
                long interval = deadline - reading.get();
                if (interval != PERIOD && interval != Duration.ofSeconds(1).toNanos()) {
                    throw new IllegalStateException("unexpected dispatch interval " + interval);
                }
                arm = interval == PERIOD ? Arm.OUTBOX : Arm.RETRY;
            } else {
                arm = Arm.LEADER;
            }
        }
        Arm source = arm;
        if (source == Arm.OUTBOX) {
            nextOutbox = deadline;
        } else if (source == Arm.RETRY) {
            nextRetry = deadline;
        }
        return delegate.schedule(deadline, () -> {
            fires.add(new Fire(source, deadline, System.nanoTime()));
            firing.set(source); // onFire re-arms on the scheduler thread
            try {
                callback.run();
            } finally {
                firing.remove();
                reading.remove();
            }
        });
    }

    void claimed(long entry, List<OutboxItem> rows) {
        claims.add(new Claim(entry, System.nanoTime(), List.copyOf(rows)));
    }

    /** Select once, after a completed empty scan, with enough time left to release the paused writer. */
    long selectDeadline() throws InterruptedException {
        long until = System.nanoTime() + TimeUnit.SECONDS.toNanos(3);
        do {
            long d = nextOutbox;
            long now = System.nanoTime();
            long retry = nextRetry;
            if (retry != 0 && retry - d > 200 * MS && retry - d < 800 * MS && d - now > 120 * MS) {
                List<Fire> ticks = fires.stream().filter(f -> f.arm == Arm.OUTBOX).toList();
                if (!ticks.isEmpty()) {
                    Fire last = ticks.getLast();
                    if (last.deadline + PERIOD == d && claims.stream()
                            .anyMatch(c -> c.entry >= last.actual && c.returned <= now && c.rows.isEmpty())) {
                        return d;
                    }
                }
            }
            Thread.sleep(2);
        } while (System.nanoTime() < until);
        throw new AssertionError("no armed deadline after an empty scan " + trace());
    }

    static void awaitRelease(long d) throws InterruptedException {
        long remaining;
        while ((remaining = d - 75 * MS - System.nanoTime()) > 0) {
            TimeUnit.NANOSECONDS.sleep(remaining);
        }
    }

    void verify(long d, long c0, long c1, long x, String command, boolean notified) throws InterruptedException {
        long until = System.nanoTime() + TimeUnit.SECONDS.toNanos(2);
        while (fires.stream().noneMatch(f -> f.arm == Arm.OUTBOX && f.deadline == d) && System.nanoTime() < until) {
            Thread.sleep(2);
        }
        String detail = "D=" + d + " C0=" + c0 + " C1=" + c1 + " X=" + x + " " + trace();
        // The commit ends before the deadline, so the tick at D is the first one that can see the row.
        assertThat(c0).as(detail).isBetween(d - 100 * MS, d);
        assertThat(c1).as(detail).isBetween(c0, d);
        assertThat(x - c0).as(detail).isBetween(0L, PERIOD);
        List<Fire> hits = fires.stream().filter(f -> f.arm == Arm.OUTBOX && f.deadline == d).toList();
        assertThat(hits).as(detail).hasSize(1);
        List<Claim> work = claims.stream().filter(c -> !c.rows.isEmpty()).toList();
        assertThat(work).as(detail).hasSize(2);
        for (Claim claim : work) {
            assertThat(claim.rows).as(detail).singleElement()
                    .satisfies(row -> assertThat(row.aggregateId()).isEqualTo(command));
        }
        assertThat(work.getFirst().rows.getFirst().kind()).as(detail).isEqualTo("command.created");
        assertThat(work.getLast().rows.getFirst().kind()).as(detail).isEqualTo("command.delivery");
        assertThat(work.getLast().returned).as(detail).isLessThanOrEqualTo(x);
        if (!notified) {
            long fire = hits.getFirst().actual;
            assertThat(fire).as(detail).isBetween(d, work.getFirst().entry);
            List<Claim> sinceFire = claims.stream().filter(c -> c.entry >= fire && c.entry <= x).toList();
            assertThat(sinceFire).as(detail).containsExactlyElementsOf(work);
            assertThat(fires.stream().filter(f -> f.arm == Arm.OUTBOX && f.deadline > d && f.actual <= x))
                    .as(detail).isEmpty();
        }
    }

    String trace() {
        return "callbacks=" + fires + " claims=" + claims;
    }
}
