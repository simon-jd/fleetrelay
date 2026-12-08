package dev.fleetrelay.relay;

import static java.nio.charset.StandardCharsets.UTF_8;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/**
 * Receive semantics of the reliable lane: a waiting receiver wakes on a push, a timed receive on an empty queue waits
 * its timeout, an interrupted receiver takes an item that is ready, and the capacity is exact.
 */
@Timeout(value = 10, unit = TimeUnit.SECONDS)
class OutboundBlockingTest {

    private static final long WAKE_BOUND_NANOS = TimeUnit.SECONDS.toNanos(1);

    @FunctionalInterface
    private interface Receive {
        byte[] call(Outbound q) throws InterruptedException;
    }

    @Test
    void pollWaitsAndWakesOnPush() throws Exception {
        for (int i = 0; i < 1_000; i++) {
            wakesOnPush(q -> q.pollReliable(5, TimeUnit.SECONDS), Thread.State.TIMED_WAITING, i);
        }
    }

    @Test
    void takeWaitsAndWakesOnPush() throws Exception {
        for (int i = 0; i < 1_000; i++) {
            wakesOnPush(Outbound::takeReliable, Thread.State.WAITING, i);
        }
    }

    @Test
    void timedPollOnEmptyWaitsAtLeastTheTimeout() throws InterruptedException {
        Outbound q = new Outbound(4);
        long start = System.nanoTime();
        assertThat(q.pollReliable(50, TimeUnit.MILLISECONDS)).isNull();
        assertThat(System.nanoTime() - start).isGreaterThanOrEqualTo(TimeUnit.MILLISECONDS.toNanos(50));
    }

    @Test
    void interruptedCallerWithAnItemGetsTheItem() throws InterruptedException {
        Outbound q = new Outbound(4);
        try {
            Thread.currentThread().interrupt();
            q.pushReliable(bytes("take"));
            assertThat(text(q.takeReliable())).isEqualTo("take");
            assertThat(Thread.currentThread().isInterrupted()).as("interrupt kept after take").isTrue();
            q.pushReliable(bytes("poll"));
            assertThat(text(q.pollReliable())).isEqualTo("poll");
            assertThat(Thread.currentThread().isInterrupted()).as("interrupt kept after poll").isTrue();
            q.pushReliable(bytes("poll0"));
            assertThat(text(q.pollReliable(0, TimeUnit.MILLISECONDS))).isEqualTo("poll0");
            assertThat(Thread.currentThread().isInterrupted()).as("interrupt kept after poll(0)").isTrue();
            q.pushReliable(bytes("poll1s"));
            assertThat(text(q.pollReliable(1, TimeUnit.SECONDS))).isEqualTo("poll1s");
            assertThat(Thread.currentThread().isInterrupted()).as("interrupt kept after poll(1 s)").isTrue();
        } finally {
            Thread.interrupted();
        }
    }

    @Test
    void interruptedCallerOnEmptyQueue() throws InterruptedException {
        Outbound q = new Outbound(4);
        try {
            Thread.currentThread().interrupt();
            assertThatThrownBy(q::takeReliable).isInstanceOf(InterruptedException.class);
            Thread.currentThread().interrupt();
            assertThatThrownBy(() -> q.pollReliable(1, TimeUnit.SECONDS)).isInstanceOf(InterruptedException.class);
            Thread.currentThread().interrupt();
            assertThat(q.pollReliable()).isNull();
            assertThat(q.pollReliable(0, TimeUnit.MILLISECONDS)).isNull();
            assertThat(Thread.currentThread().isInterrupted()).as("no wait, no throw, interrupt kept").isTrue();
        } finally {
            Thread.interrupted();
        }
    }

    @Test
    void capacityIsExact() throws InterruptedException {
        Outbound q = new Outbound(3);
        q.pushReliable(bytes("1"));
        q.pushReliable(bytes("2"));
        q.pushReliable(bytes("3"));
        assertThatThrownBy(() -> q.pushReliable(bytes("4")))
                .isInstanceOf(SlowConsumerException.class)
                .hasMessage("reliable outbound queue full");
        assertThat(q.reliableSize()).isEqualTo(3);
        assertThat(text(q.takeReliable())).isEqualTo("1");
        q.pushReliable(bytes("5"));
        assertThat(q.reliableSize()).isEqualTo(3);
        assertThatThrownBy(() -> q.pushReliable(bytes("6"))).isInstanceOf(SlowConsumerException.class);
    }

    /**
     * Start a receiver, wait until it is parked in {@code parked} (or has already returned, so a receive that never
     * waits fails on its value rather than hanging), push one value, and require that value back within 1 s.
     */
    private static void wakesOnPush(Receive receive, Thread.State parked, int round) throws Exception {
        Outbound q = new Outbound(4);
        AtomicReference<byte[]> got = new AtomicReference<>();
        AtomicReference<Throwable> failed = new AtomicReference<>();
        AtomicLong returned = new AtomicLong();
        Thread receiver = Thread.ofPlatform().name("outbound-receiver-" + round).start(() -> {
            try {
                got.set(receive.call(q));
            } catch (Throwable t) {
                failed.set(t);
            } finally {
                returned.set(System.nanoTime());
            }
        });
        while (receiver.getState() != parked && receiver.getState() != Thread.State.TERMINATED) {
            Thread.onSpinWait();
        }
        byte[] value = bytes("v" + round);
        long pushed = System.nanoTime();
        q.pushReliable(value);
        receiver.join();
        assertThat(failed.get()).as("round %d", round).isNull();
        assertThat(got.get()).as("round %d value", round).isEqualTo(value);
        assertThat(returned.get() - pushed).as("round %d wake-up after the push", round).isLessThan(WAKE_BOUND_NANOS);
    }

    private static byte[] bytes(String s) {
        return s.getBytes(UTF_8);
    }

    private static String text(byte[] v) {
        return v == null ? null : new String(v, UTF_8);
    }
}
