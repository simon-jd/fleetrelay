package dev.fleetrelay.runtime;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertSame;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.time.Duration;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import java.util.concurrent.locks.LockSupport;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

@Timeout(20)
class CtxCancelNonBlockingTest {

    @Test
    void cancelReturnsWhileTheTaskReparks() throws Exception {
        Ctx ctx = Ctx.background().withCancel();
        CountDownLatch entered = new CountDownLatch(1);
        AtomicBoolean release = new AtomicBoolean();
        AtomicReference<Thread> worker = new AtomicReference<>();
        Thread caller = Thread.ofVirtual().start(() -> ctx.call(() -> {
            worker.set(Thread.currentThread());
            entered.countDown();
            while (!release.get()) {
                LockSupport.park();
                Thread.interrupted();
            }
            return null;
        }));
        assertTrue(entered.await(5, TimeUnit.SECONDS));
        long start = System.nanoTime();
        ctx.cancel();
        long elapsed = System.nanoTime() - start;
        assertTrue(elapsed < 10_000_000L, "cancel took " + elapsed + " ns");
        assertTrue(worker.get().isAlive());
        release.set(true);
        LockSupport.unpark(worker.get());
        caller.join(5_000);
        assertFalse(caller.isAlive());
    }

    @Test
    void listenerThrowStillFinishesSiblingsAndWaiters() throws Exception {
        Ctx parent = Ctx.background().withCancel();
        Ctx childA = parent.withCancel();
        Ctx childB = parent.withCancel();
        IllegalStateException boom = new IllegalStateException("listener");
        boolean[] childBRan = {false};
        boolean[] parentRan = {false};
        childA.addListener(() -> {
            throw boom;
        });
        childB.addListener(() -> childBRan[0] = true);
        parent.addListener(() -> parentRan[0] = true);
        AtomicBoolean woke = new AtomicBoolean();
        Thread waiter = Thread.ofPlatform().start(() -> {
            try {
                woke.set(parent.awaitDone(Duration.ofSeconds(5)));
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            }
        });
        long parkDeadline = System.nanoTime() + Duration.ofSeconds(5).toNanos();
        while (waiter.getState() != Thread.State.TIMED_WAITING && waiter.getState() != Thread.State.WAITING) {
            assertTrue(System.nanoTime() - parkDeadline < 0, "waiter did not park");
            Thread.onSpinWait();
        }
        IllegalStateException thrown = assertThrows(IllegalStateException.class, parent::cancel);
        assertSame(boom, thrown);
        assertSame(Ctx.CANCELED, parent.err());
        assertSame(Ctx.CANCELED, childA.err());
        assertSame(Ctx.CANCELED, childB.err());
        assertTrue(childBRan[0]);
        assertTrue(parentRan[0]);
        waiter.join(5_000);
        assertFalse(waiter.isAlive());
        assertTrue(woke.get());
    }
}
