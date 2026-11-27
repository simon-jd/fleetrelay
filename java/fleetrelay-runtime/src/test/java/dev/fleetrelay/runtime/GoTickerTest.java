package dev.fleetrelay.runtime;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.time.Duration;
import java.util.Random;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

@Timeout(10)
class GoTickerTest {

    @Test
    void nonPositivePeriodIsRejected() {
        ManualClock clock = new ManualClock(0);
        assertThrows(IllegalArgumentException.class, () -> GoTicker.start(clock, Duration.ZERO));
        IllegalArgumentException thrown =
                assertThrows(IllegalArgumentException.class, () -> GoTicker.start(clock, Duration.ofNanos(-1)));
        assertEquals("non-positive interval for NewTicker", thrown.getMessage());
    }

    @Test
    void oneTickThenRealignTo40() throws Exception {
        ManualClock clock = new ManualClock(0);
        GoTicker ticker = GoTicker.start(clock, Duration.ofNanos(10));
        assertEquals(10L, ticker.nextWhen());
        Ctx ctx = Ctx.background(clock).withCancel();
        AtomicInteger calls = new AtomicInteger();
        AtomicInteger depth = new AtomicInteger();
        java.util.concurrent.atomic.AtomicBoolean advanceReturned = new java.util.concurrent.atomic.AtomicBoolean();
        CountDownLatch second = new CountDownLatch(1);
        Thread loop = Thread.ofPlatform().start(() -> GoSelect.loop(ctx, pick(0), GoSelect.tick(ticker, () -> {
            int n = calls.incrementAndGet();
            if (n == 1) {
                assertEquals(1, depth.incrementAndGet());
                while (!advanceReturned.get()) {
                    Thread.onSpinWait();
                }
                clock.advance(Duration.ofNanos(25));
                assertEquals(40L, ticker.nextWhen());
                assertEquals(1, depth.get());
                depth.decrementAndGet();
            } else {
                second.countDown();
                ctx.cancel();
            }
        })));
        while (ticker.waiterCount() == 0) {
            Thread.onSpinWait();
        }
        clock.advance(Duration.ofNanos(10));
        advanceReturned.set(true);
        assertTrue(second.await(5, TimeUnit.SECONDS));
        loop.join(5_000);
        assertFalse(loop.isAlive());
        assertEquals(2, calls.get());
        assertEquals(40L, ticker.nextWhen());
    }

    @Test
    void stopDrainsAFullSlot() {
        ManualClock clock = new ManualClock(0);
        GoTicker ticker = GoTicker.start(clock, Duration.ofNanos(10));
        clock.advance(Duration.ofNanos(10));
        assertTrue(ticker.poll());
        clock.advance(Duration.ofNanos(10));
        assertTrue(ticker.poll());
        assertEquals(30L, ticker.nextWhen());
        ticker.stop();
        assertFalse(ticker.poll());
        assertFalse(ticker.take());
        clock.advance(Duration.ofNanos(100));
        assertFalse(ticker.poll());
        assertFalse(ticker.take());
    }

    @Test
    void readyChoiceIsUniformIncludingTheDoneContext() {
        ManualClock clock = new ManualClock(0);
        GoTicker ticker = GoTicker.start(clock, Duration.ofNanos(10));
        clock.advance(Duration.ofNanos(10));
        Ctx ctx = Ctx.background(clock).withCancel();
        ctx.cancel();
        AtomicInteger ticks = new AtomicInteger();
        GoSelect.loop(ctx, pick(Integer.MAX_VALUE), GoSelect.tick(ticker, ticks::incrementAndGet));
        assertEquals(0, ticks.get());
        assertTrue(ticker.poll());
        GoSelect.loop(ctx, pick(0), GoSelect.tick(ticker, ticks::incrementAndGet));
        assertEquals(1, ticks.get());
        assertFalse(ticker.poll());
    }

    private static Random pick(int value) {
        return new Random() {
            @Override
            public int nextInt(int bound) {
                if (value == 0) {
                    return 0;
                }
                return bound - 1;
            }
        };
    }
}
