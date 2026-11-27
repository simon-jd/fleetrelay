package dev.fleetrelay.runtime;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertSame;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.time.Duration;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import java.util.concurrent.locks.LockSupport;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

@Timeout(20)
class CtxCallTest {

    @Test
    void cancelJoinsTheTask() throws Exception {
        Ctx node = Ctx.background().withCancel();
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch finished = new CountDownLatch(1);
        AtomicReference<Thread> task = new AtomicReference<>();
        Thread caller = Thread.ofPlatform().start(() -> node.call(() -> {
            task.set(Thread.currentThread());
            entered.countDown();
            sleepRemainder(Duration.ofMillis(150));
            finished.countDown();
            return "value";
        }));
        assertTrue(entered.await(5, TimeUnit.SECONDS));
        node.cancel();
        caller.join(5_000);
        assertFalse(caller.isAlive());
        assertEquals(0, finished.getCount());
        assertFalse(task.get().isAlive());
        assertSame(Ctx.CANCELED, node.err());
    }

    @Test
    void deadlineJoinsTheTask() throws Exception {
        Ctx node = Ctx.background().withTimeout(Duration.ofMillis(20));
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch finished = new CountDownLatch(1);
        AtomicReference<Thread> task = new AtomicReference<>();
        Thread caller = Thread.ofPlatform().start(() -> node.call(() -> {
            task.set(Thread.currentThread());
            entered.countDown();
            sleepRemainder(Duration.ofMillis(150));
            finished.countDown();
            return "value";
        }));
        assertTrue(entered.await(5, TimeUnit.SECONDS));
        caller.join(5_000);
        assertFalse(caller.isAlive());
        assertEquals(0, finished.getCount());
        assertFalse(task.get().isAlive());
        assertSame(Ctx.DEADLINE_EXCEEDED, node.err());
    }

    @Test
    void callerInterruptJoinsAndLeavesTheNodeLive() throws Exception {
        Ctx node = Ctx.background().withCancel();
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch finished = new CountDownLatch(1);
        AtomicReference<Thread> task = new AtomicReference<>();
        AtomicReference<Throwable> thrown = new AtomicReference<>();
        Thread caller = Thread.ofPlatform().start(() -> {
            try {
                node.call(() -> {
                    task.set(Thread.currentThread());
                    entered.countDown();
                    sleepRemainder(Duration.ofMillis(150));
                    finished.countDown();
                    return "discarded";
                });
            } catch (Throwable error) {
                thrown.set(error);
            }
        });
        assertTrue(entered.await(5, TimeUnit.SECONDS));
        AtomicReference<String> sibling = new AtomicReference<>();
        Thread other = Thread.ofVirtual().start(() -> sibling.set(node.call(() -> "sib")));
        caller.interrupt();
        caller.join(5_000);
        assertFalse(caller.isAlive());
        assertEquals(0, finished.getCount());
        assertFalse(task.get().isAlive());
        assertInstanceOf(CanceledException.class, thrown.get());
        assertNull(node.err());
        assertTrue(caller.isInterrupted());
        other.join(5_000);
        assertEquals("sib", sibling.get());
    }

    @Test
    void responsiveTaskReturnsWithin100ms() throws Exception {
        Ctx node = Ctx.background().withCancel();
        CountDownLatch entered = new CountDownLatch(1);
        AtomicReference<String> value = new AtomicReference<>();
        Thread caller = Thread.ofPlatform().start(() -> value.set(node.call(() -> {
            entered.countDown();
            while (!Thread.currentThread().isInterrupted()) {
                Thread.onSpinWait();
            }
            return "fast";
        })));
        assertTrue(entered.await(5, TimeUnit.SECONDS));
        long start = System.nanoTime();
        node.cancel();
        caller.join(1_000);
        assertTrue(System.nanoTime() - start < 100_000_000L);
        assertEquals("fast", value.get());
        assertFalse(caller.isAlive());
    }

    @Test
    void cancelAfterStartBeforeTheTaskDoesNotEnter() {
        Ctx node = Ctx.background().withCancel();
        boolean[] entered = {false};
        Ctx.beforeCallTask = () -> node.cancel();
        try {
            CanceledException thrown = assertThrows(CanceledException.class, () -> node.call(() -> {
                entered[0] = true;
                return 1;
            }));
            assertSame(Ctx.CANCELED, thrown);
        } finally {
            Ctx.beforeCallTask = null;
        }
        assertFalse(entered[0]);
    }

    @Test
    void doneNodeDoesNotStartTheTask() {
        Ctx node = Ctx.background().withCancel();
        node.cancel();
        boolean[] entered = {false};
        CanceledException thrown = assertThrows(CanceledException.class, () -> node.call(() -> {
            entered[0] = true;
            return 1;
        }));
        assertSame(Ctx.CANCELED, thrown);
        assertFalse(entered[0]);
    }

    @Test
    void presetInterruptCancelsOnlyTheChild() {
        Ctx node = Ctx.background().withCancel();
        Thread.currentThread().interrupt();
        assertThrows(CanceledException.class, () -> node.call(() -> 1));
        assertTrue(Thread.currentThread().isInterrupted());
        assertNull(node.err());
        Thread.interrupted();
    }

    @Test
    void taskFailurePropagatesWhileTheNodeIsLive() {
        Ctx node = Ctx.background().withCancel();
        IllegalStateException boom = new IllegalStateException("boom");
        assertSame(boom, assertThrows(IllegalStateException.class, () -> node.call(() -> {
            throw boom;
        })));
        assertNull(node.err());
        assertNull(node.call(() -> null));
    }

    @Test
    void cancelWrapsTheTaskThrowableAndKeepsTheSentinel() throws Exception {
        Ctx node = Ctx.background().withCancel();
        IllegalStateException boom = new IllegalStateException("task");
        AtomicReference<Throwable> thrown = new AtomicReference<>();
        CountDownLatch entered = new CountDownLatch(1);
        Thread caller = Thread.ofPlatform().start(() -> {
            try {
                node.call(() -> {
                    entered.countDown();
                    while (!Thread.currentThread().isInterrupted()) {
                        Thread.onSpinWait();
                    }
                    throw boom;
                });
            } catch (Throwable error) {
                thrown.set(error);
            }
        });
        assertTrue(entered.await(5, TimeUnit.SECONDS));
        node.cancel();
        caller.join(5_000);
        assertFalse(caller.isAlive());
        CanceledException wrapped = assertInstanceOf(CanceledException.class, thrown.get());
        assertSame(boom, wrapped.getCause());
        assertSame(Ctx.CANCELED, node.err());
    }

    @Test
    void deadlineWrapsTheTaskThrowableAndKeepsTheSentinel() throws Exception {
        Ctx node = Ctx.background().withTimeout(Duration.ofMillis(30));
        IllegalStateException boom = new IllegalStateException("task");
        AtomicReference<Throwable> thrown = new AtomicReference<>();
        CountDownLatch entered = new CountDownLatch(1);
        Thread caller = Thread.ofPlatform().start(() -> {
            try {
                node.call(() -> {
                    entered.countDown();
                    while (!Thread.currentThread().isInterrupted()) {
                        Thread.onSpinWait();
                    }
                    throw boom;
                });
            } catch (Throwable error) {
                thrown.set(error);
            }
        });
        assertTrue(entered.await(5, TimeUnit.SECONDS));
        caller.join(5_000);
        assertFalse(caller.isAlive());
        DeadlineExceededException wrapped = assertInstanceOf(DeadlineExceededException.class, thrown.get());
        assertSame(boom, wrapped.getCause());
        assertSame(Ctx.DEADLINE_EXCEEDED, node.err());
    }

    private static void sleepRemainder(Duration duration) {
        long end = System.nanoTime() + duration.toNanos();
        while (System.nanoTime() < end) {
            LockSupport.parkNanos(end - System.nanoTime());
            Thread.interrupted();
        }
    }
}
