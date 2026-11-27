package dev.fleetrelay.runtime;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertSame;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Random;
import org.junit.jupiter.api.Test;

/** C1 oracle against a per-node model. The seed is logged. */
class CtxTest {

    @Test
    void randomTreeMatchesTheModel() {
        long seed = 20261126L;
        System.out.println("CtxTest seed " + seed);
        ManualClock clock = new ManualClock(0);
        Random random = new Random(seed);
        List<NodeM> nodes = new ArrayList<>();
        NodeM root = NodeM.background(Ctx.background(clock));
        nodes.add(root);
        for (int step = 1; step <= 1000; step++) {
            NodeM parent = nodes.get(random.nextInt(nodes.size()));
            int op = random.nextInt(7);
            if (parent.ctx == root.ctx && op >= 5) {
                op = random.nextInt(5);
            }
            switch (op) {
                case 0 -> nodes.add(parent.deriveCancel(clock, step));
                case 1 -> nodes.add(parent.deriveTimeout(clock, step, Duration.ofNanos(1 + random.nextInt(50_000))));
                case 2 -> nodes.add(parent.deriveDeadline(clock, step, clock.nanoTime() + 1 + random.nextInt(50_000)));
                case 3 -> nodes.add(parent.deriveDeadline(clock, step, clock.nanoTime() - random.nextInt(5)));
                case 4 -> parent.cancelPlain(clock, step);
                case 5 -> parent.cancelCause(clock, step, new IllegalStateException("cause-" + step));
                default -> clock.advance(Duration.ofNanos(1 + random.nextInt(20_000)));
            }
            for (NodeM node : nodes) {
                node.check(clock.nanoTime());
            }
        }
    }

    @Test
    void cancelCauseSurvivesALaterDeadline() {
        ManualClock clock = new ManualClock(0);
        Ctx parent = Ctx.background(clock).withDeadline(1_000);
        IllegalStateException cause = new IllegalStateException("kept");
        parent.cancel(cause);
        clock.advance(Duration.ofNanos(1_000));
        assertSame(Ctx.CANCELED, parent.err());
        assertSame(cause, parent.cause());
    }

    @Test
    void overflowKeepsTheParentDeadlineAndRejectsNonPositive() {
        ManualClock clock = new ManualClock(1L << 62);
        Ctx parent = Ctx.background(clock).withDeadline((1L << 62) + 1_000);
        Ctx seconds = parent.withTimeout(Duration.ofSeconds(Long.MAX_VALUE));
        Ctx nanos = parent.withTimeout(Duration.ofNanos(Long.MAX_VALUE));
        assertNull(seconds.err());
        assertNull(nanos.err());
        Ctx immediate = parent.withTimeout(Duration.ZERO);
        assertSame(Ctx.DEADLINE_EXCEEDED, immediate.err());
        assertSame(Ctx.DEADLINE_EXCEEDED, immediate.cause());
        Ctx negative = Ctx.background(clock).withTimeout(Duration.ofNanos(-1));
        assertSame(Ctx.DEADLINE_EXCEEDED, negative.err());
        clock.advance(Duration.ofNanos(1_000));
        assertSame(Ctx.DEADLINE_EXCEEDED, seconds.err());
        assertSame(Ctx.DEADLINE_EXCEEDED, seconds.cause());
        assertSame(Ctx.DEADLINE_EXCEEDED, nanos.err());
        assertNull(Ctx.background(clock).err());
    }

    @Test
    void backgroundCancelDoesNotAffectChildren() {
        ManualClock clock = new ManualClock(0);
        Ctx background = Ctx.background(clock);
        Ctx child = background.withCancel();
        background.cancel();
        background.cancel(new IllegalStateException("ignored"));
        assertNull(background.err());
        assertNull(child.err());
        child.cancel();
        assertSame(Ctx.CANCELED, child.err());
        assertSame(Ctx.CANCELED, child.cause());
        assertNull(background.err());
    }

    @Test
    void childOfADoneParentInheritsTheReason() {
        ManualClock clock = new ManualClock(5);
        Ctx parent = Ctx.background(clock).withCancel();
        IllegalStateException cause = new IllegalStateException("parent");
        parent.cancel(cause);
        Ctx child = parent.withTimeout(Duration.ZERO);
        assertSame(Ctx.CANCELED, child.err());
        assertSame(cause, child.cause());
        clock.advance(Duration.ofNanos(10));
        assertSame(cause, child.cause());
    }

    private static final class NodeM {
        private final NodeM parent;
        private final Ctx ctx;
        private final Long ownDeadline;
        private final int bornStep;
        private boolean canceled;
        private long cancelAt;
        private int cancelStep;
        private Throwable cancelCause;
        private Throwable firstErr;
        private int runs;
        private int lateRuns;

        private NodeM(NodeM parent, Ctx ctx, Long ownDeadline, int bornStep) {
            this.parent = parent;
            this.ctx = ctx;
            this.ownDeadline = ownDeadline;
            this.bornStep = bornStep;
            ctx.addListener(() -> runs++);
        }

        private static NodeM background(Ctx ctx) {
            return new NodeM(null, ctx, null, 0);
        }

        private NodeM deriveCancel(ManualClock clock, int step) {
            return new NodeM(this, ctx.withCancel(), null, step);
        }

        private NodeM deriveTimeout(ManualClock clock, int step, Duration timeout) {
            Long own = timeout.isZero() || timeout.isNegative() || dueParent(clock) ? null : deadlineOf(clock, timeout);
            if ((timeout.isZero() || timeout.isNegative()) && !doneNow(clock)) {
                own = clock.nanoTime();
            }
            return new NodeM(this, ctx.withTimeout(timeout), own, step);
        }

        private NodeM deriveDeadline(ManualClock clock, int step, long deadline) {
            Long parentDeadline = earliest();
            Long own = null;
            if (!doneNow(clock) && (parentDeadline == null || parentDeadline - deadline >= 0)) {
                own = deadline;
            }
            return new NodeM(this, ctx.withDeadline(deadline), own, step);
        }

        private void cancelPlain(ManualClock clock, int step) {
            if (parent == null) {
                ctx.cancel();
                return;
            }
            if (!canceled) {
                canceled = true;
                cancelAt = clock.nanoTime();
                cancelStep = step;
                cancelCause = null;
            }
            ctx.cancel();
        }

        private void cancelCause(ManualClock clock, int step, Throwable cause) {
            if (parent == null) {
                ctx.cancel(cause);
                return;
            }
            if (!canceled) {
                canceled = true;
                cancelAt = clock.nanoTime();
                cancelStep = step;
                cancelCause = cause;
            }
            ctx.cancel(cause);
        }

        private boolean doneNow(ManualClock clock) {
            return expected(clock.nanoTime()) != null;
        }

        private boolean dueParent(ManualClock clock) {
            return doneNow(clock);
        }

        private Long deadlineOf(ManualClock clock, Duration timeout) {
            long now = clock.nanoTime();
            long nanos;
            try {
                nanos = timeout.toNanos();
            } catch (ArithmeticException overflow) {
                return null;
            }
            long deadline;
            try {
                deadline = Math.addExact(now, nanos);
            } catch (ArithmeticException overflow) {
                return null;
            }
            Long parentDeadline = earliest();
            if (parentDeadline != null && parentDeadline - deadline < 0) {
                return null;
            }
            return deadline;
        }

        private Long earliest() {
            Long best = null;
            for (NodeM current = this; current != null; current = current.parent) {
                if (current.ownDeadline == null) {
                    continue;
                }
                if (best == null || current.ownDeadline - best < 0) {
                    best = current.ownDeadline;
                }
            }
            return best;
        }

        private void check(long now) {
            Event event = expected(now);
            if (event == null) {
                assertFalse(ctx.isDone());
                assertNull(ctx.err());
                assertNull(ctx.cause());
                assertEquals(0, runs);
                return;
            }
            assertTrue(ctx.isDone());
            assertSame(event.err, ctx.err());
            assertSame(event.cause, ctx.cause());
            if (firstErr == null) {
                firstErr = ctx.err();
                int[] late = {0};
                ctx.addListener(() -> late[0]++);
                lateRuns = late[0];
            }
            assertSame(firstErr, ctx.err());
            assertTrue(runs == 1);
            assertTrue(lateRuns == 1);
        }

        private Event expected(long now) {
            Event best = null;
            for (NodeM current = this; current != null; current = current.parent) {
                if (current.canceled && current.cancelAt - now <= 0) {
                    Throwable cause = current.cancelCause == null ? Ctx.CANCELED : current.cancelCause;
                    best = Event.earlier(best, new Event(current.cancelAt, current.cancelStep, Ctx.CANCELED, cause));
                }
                if (current.ownDeadline != null && current.ownDeadline - now <= 0) {
                    best = Event.earlier(
                            best, new Event(current.ownDeadline, current.bornStep, Ctx.DEADLINE_EXCEEDED, Ctx.DEADLINE_EXCEEDED));
                }
            }
            return best;
        }
    }

    private record Event(long time, int step, Throwable err, Throwable cause) {
        private static Event earlier(Event left, Event right) {
            if (left == null) {
                return right;
            }
            if (right.time < left.time || (right.time == left.time && right.step < left.step)) {
                return right;
            }
            return left;
        }
    }
}
