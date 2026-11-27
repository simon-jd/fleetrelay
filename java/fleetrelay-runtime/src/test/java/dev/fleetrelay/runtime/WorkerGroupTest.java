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
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.concurrent.locks.LockSupport;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

@Timeout(20)
class WorkerGroupTest {

    @Test
    void releaseSeesJoinedWorkers() throws Exception {
        CountDownLatch latch = new CountDownLatch(1);
        AtomicReference<Thread> worker = new AtomicReference<>();
        AtomicBoolean saw = new AtomicBoolean();
        WorkerGroup group = WorkerGroup.start(Ctx.background().withCancel(), () -> {
            assertEquals(0, latch.getCount());
            assertFalse(worker.get().isAlive());
            saw.set(true);
        });
        group.worker("w", () -> {
            worker.set(Thread.currentThread());
            try {
                LockSupport.park();
            } finally {
                sleepRemainder(Duration.ofMillis(150));
                latch.countDown();
            }
        });
        while (worker.get() == null) {
            Thread.onSpinWait();
        }
        group.shutdown();
        assertTrue(saw.get());
    }

    @Test
    void interruptedShutdownKeepsJoining() throws Exception {
        AtomicInteger releases = new AtomicInteger();
        AtomicBoolean releaseStarted = new AtomicBoolean();
        AtomicBoolean stop = new AtomicBoolean();
        AtomicReference<Thread> worker = new AtomicReference<>();
        WorkerGroup group = WorkerGroup.start(Ctx.background(), () -> {
            releaseStarted.set(true);
            releases.incrementAndGet();
        });
        group.worker("w", () -> {
            worker.set(Thread.currentThread());
            while (!stop.get()) {
                LockSupport.park();
                Thread.interrupted();
            }
        });
        while (worker.get() == null) {
            Thread.onSpinWait();
        }
        Thread shutdown = Thread.ofPlatform().start(group::shutdown);
        while (shutdown.getState() == Thread.State.NEW) {
            Thread.onSpinWait();
        }
        shutdown.interrupt();
        Thread.sleep(30);
        assertFalse(releaseStarted.get());
        stop.set(true);
        LockSupport.unpark(worker.get());
        shutdown.join(5_000);
        assertFalse(shutdown.isAlive());
        assertTrue(shutdown.isInterrupted());
        assertEquals(1, releases.get());
    }

    @Test
    void workerFailureCancelsTheGroupChildAndIsRethrownAfterRelease() throws Exception {
        Ctx parent = Ctx.background();
        AtomicBoolean released = new AtomicBoolean();
        AtomicBoolean saw = new AtomicBoolean();
        RuntimeException boom = new RuntimeException("boom");
        WorkerGroup group = WorkerGroup.start(parent, () -> released.set(true));
        group.worker("blocker", () -> {
            while (group.ctx().err() == null) {
                try {
                    group.ctx().awaitDone(Duration.ofSeconds(2));
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                }
            }
            saw.set(group.ctx().err() == Ctx.CANCELED && group.ctx().cause() == boom);
        });
        group.worker("thrower", () -> {
            throw boom;
        });
        long deadline = System.nanoTime() + 2_000_000_000L;
        while (group.ctx().cause() != boom && System.nanoTime() < deadline) {
            Thread.onSpinWait();
        }
        assertSame(boom, group.ctx().cause());
        RuntimeException thrown = assertThrows(RuntimeException.class, group::shutdown);
        assertSame(boom, thrown);
        assertTrue(released.get());
        assertTrue(saw.get());
        assertNull(parent.err());
        assertSame(Ctx.CANCELED, group.ctx().err());
        assertSame(boom, group.ctx().cause());
    }

    @Test
    void shutdownOnBackgroundLeavesTheParentLive() throws Exception {
        Ctx parent = Ctx.background();
        AtomicBoolean released = new AtomicBoolean();
        CountDownLatch waiting = new CountDownLatch(1);
        WorkerGroup group = WorkerGroup.start(parent, () -> released.set(true));
        group.worker("w", () -> {
            waiting.countDown();
            while (group.ctx().err() == null) {
                LockSupport.park();
            }
        });
        assertTrue(waiting.await(5, TimeUnit.SECONDS));
        group.shutdown();
        assertTrue(released.get());
        assertNull(parent.err());
        assertSame(Ctx.CANCELED, group.ctx().err());
    }

    @Test
    void shutdownIsIdempotentAndRejectsLateWorkers() throws Exception {
        AtomicInteger releases = new AtomicInteger();
        WorkerGroup group = WorkerGroup.start(Ctx.background(), releases::incrementAndGet);
        group.worker("w", () -> {});
        group.shutdown();
        group.shutdown();
        assertEquals(1, releases.get());
        assertThrows(IllegalStateException.class, () -> group.worker("late", () -> {}));
    }

    @Test
    void shutdownFromAWorkerDoesNotRelease() throws Exception {
        AtomicBoolean released = new AtomicBoolean();
        WorkerGroup group = WorkerGroup.start(Ctx.background(), () -> released.set(true));
        AtomicReference<Throwable> thrown = new AtomicReference<>();
        CountDownLatch done = new CountDownLatch(1);
        group.worker("w", () -> {
            try {
                group.shutdown();
            } catch (Throwable error) {
                thrown.set(error);
            }
            done.countDown();
        });
        assertTrue(done.await(5, TimeUnit.SECONDS));
        assertInstanceOf(IllegalStateException.class, thrown.get());
        assertFalse(released.get());
        group.shutdown();
        assertTrue(released.get());
    }

    @Test
    void releaseFailureIsSuppressedOnTheWorkerFailure() {
        RuntimeException boom = new RuntimeException("boom");
        IllegalStateException releaseBoom = new IllegalStateException("release");
        WorkerGroup group = WorkerGroup.start(Ctx.background(), () -> {
            throw releaseBoom;
        });
        group.worker("w", () -> {
            throw boom;
        });
        RuntimeException thrown = assertThrows(RuntimeException.class, group::shutdown);
        assertSame(boom, thrown);
        assertEquals(1, thrown.getSuppressed().length);
        assertSame(releaseBoom, thrown.getSuppressed()[0]);
    }

    @Test
    void concurrentShutdownWaiterThrowsTheSameFailure() throws Exception {
        RuntimeException boom = new RuntimeException("boom");
        IllegalStateException releaseBoom = new IllegalStateException("release");
        CountDownLatch releaseEntered = new CountDownLatch(1);
        CountDownLatch releaseGo = new CountDownLatch(1);
        WorkerGroup group = WorkerGroup.start(Ctx.background(), () -> {
            releaseEntered.countDown();
            while (releaseGo.getCount() > 0) {
                try {
                    releaseGo.await();
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                }
            }
            throw releaseBoom;
        });
        group.worker("w", () -> {
            throw boom;
        });
        AtomicReference<Throwable> leaderThrown = new AtomicReference<>();
        Thread leader = Thread.ofPlatform().start(() -> {
            try {
                group.shutdown();
            } catch (Throwable thrown) {
                leaderThrown.set(thrown);
            }
        });
        assertTrue(releaseEntered.await(5, TimeUnit.SECONDS));
        AtomicReference<Throwable> waiterThrown = new AtomicReference<>();
        Thread waiter = Thread.ofPlatform().start(() -> {
            try {
                group.shutdown();
            } catch (Throwable thrown) {
                waiterThrown.set(thrown);
            }
        });
        long deadline = System.nanoTime() + 2_000_000_000L;
        while (!waiter.isAlive() && System.nanoTime() < deadline) {
            Thread.onSpinWait();
        }
        Thread.sleep(50);
        assertTrue(waiter.isAlive());
        releaseGo.countDown();
        assertTrue(leader.join(Duration.ofSeconds(5)));
        assertTrue(waiter.join(Duration.ofSeconds(5)));
        assertSame(boom, leaderThrown.get());
        assertSame(boom, waiterThrown.get());
        assertSame(releaseBoom, boom.getSuppressed()[0]);
        RuntimeException later = assertThrows(RuntimeException.class, group::shutdown);
        assertSame(boom, later);
    }

    private static void sleepRemainder(Duration duration) {
        long end = System.nanoTime() + duration.toNanos();
        while (System.nanoTime() < end) {
            LockSupport.parkNanos(end - System.nanoTime());
            Thread.interrupted();
        }
    }
}
