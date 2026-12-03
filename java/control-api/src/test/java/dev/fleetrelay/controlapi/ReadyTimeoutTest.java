package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.memory.MemoryStore;
import java.time.Clock;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

/**
 * AM3: {@code /readyz} waits at most 5 s for the readiness check, then interrupts the worker (never the request
 * thread) and answers 503 with the complete body. The test hook runs on the request thread after that write, so the
 * test waits for the signal before asserting the recorded flag is false.
 */
class ReadyTimeoutTest {

    /** The test waits at most this long for {@code readyzObserver} to record and signal. */
    private static final long HOOK_WAIT_MILLIS = 2000;

    /** A late hook sleeps this long before it records, after the test has seen the unset flag. */
    private static final long OBSERVER_DELAY_MILLIS = 300;

    @AfterEach
    void clearHook() {
        ControlRouter.readyzObserver = null;
    }

    @Test
    void blockedCheckIsBoundedAndOnlyTheWorkerIsInterrupted() throws Exception {
        AtomicReference<Round> current = new AtomicReference<>();
        try (ControlApiApplication.Running app = start(parked(current))) {
            for (int i = 0; i < 2; i++) {
                checkRound(app.port(), current, i, false);
            }
        }
    }

    /**
     * The hook waits before it records. Straight after the client has the response the flag is still unset, and the
     * bounded wait then sees {@code false}.
     */
    @Test
    void lateObserverIsAwaited() throws Exception {
        AtomicReference<Round> current = new AtomicReference<>();
        try (ControlApiApplication.Running app = start(parked(current))) {
            checkRound(app.port(), current, 0, true);
        }
    }

    private static void checkRound(int port, AtomicReference<Round> current, int index, boolean delayObserver)
            throws Exception {
        Round round = new Round();
        current.set(round);
        CountDownLatch releaseObserver = new CountDownLatch(1);
        try {
            ControlRouter.readyzObserver = t -> {
                try {
                    if (delayObserver) {
                        releaseObserver.await();
                        Thread.sleep(OBSERVER_DELAY_MILLIS);
                    }
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                } finally {
                    round.requestThreadInterrupted.set(t.isInterrupted());
                    round.observerRan.countDown();
                }
            };
            long started = System.nanoTime();
            try (RawHttp.Conn conn = new RawHttp.Conn(port)) {
                conn.send(RawHttp.request("GET", "/readyz", (byte[]) null));
                RawHttp.Response r = conn.read("GET");
                long millis = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started);
                if (delayObserver) {
                    assertThat(round.requestThreadInterrupted.get()).isNull();
                }
                assertThat(millis).as("round %d", index).isBetween(4500L, 6000L);
                assertThat(r.statusLine()).isEqualTo("HTTP/1.1 503 ");
                assertThat(r.text()).isEqualTo("{\"status\":\"unavailable\"}\n");
            }
            assertThat(round.workerEnded.await(1, TimeUnit.SECONDS)).as("round %d", index).isTrue();
            assertThat(round.workerInterrupted.get()).as("round %d", index).isTrue();
            assertThat(round.worker.get().isVirtual()).isTrue();
            releaseObserver.countDown();
            assertThat(awaitHook(round)).as("round %d", index).isTrue();
            assertThat(round.requestThreadInterrupted.get()).as("round %d", index).isFalse();
        } finally {
            releaseObserver.countDown();
            round.never.countDown();
        }
    }

    /**
     * No hook is installed, so nothing signals. The same wait the other tests use returns false inside the bound
     * plus a margin.
     */
    @Test
    void missingObserverFailsTheWait() throws Exception {
        AtomicReference<Round> current = new AtomicReference<>();
        Round round = new Round();
        current.set(round);
        try (ControlApiApplication.Running app = start(parked(current))) {
            try {
                ControlRouter.readyzObserver = null;
                long started = System.nanoTime();
                try (RawHttp.Conn conn = new RawHttp.Conn(app.port())) {
                    conn.send(RawHttp.request("GET", "/readyz", (byte[]) null));
                    RawHttp.Response r = conn.read("GET");
                    long millis = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started);
                    assertThat(millis).isBetween(4500L, 6000L);
                    assertThat(r.statusLine()).isEqualTo("HTTP/1.1 503 ");
                    assertThat(r.text()).isEqualTo("{\"status\":\"unavailable\"}\n");
                }
                // The four-second deadline covers just the hook wait and is independent of its timeout.
                try (var executor = Executors.newVirtualThreadPerTaskExecutor()) {
                    var wait = executor.submit(() -> {
                        long waitStarted = System.nanoTime();
                        boolean signaled = awaitHook(round);
                        long waited = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - waitStarted);
                        assertThat(signaled).isFalse();
                        return waited;
                    });
                    try {
                        assertThat(wait.get(4, TimeUnit.SECONDS)).isBetween(1500L, 4000L);
                    } finally {
                        wait.cancel(true);
                    }
                }
            } finally {
                round.never.countDown();
            }
        }
    }

    /** A readiness check that parks until it is interrupted, and records that interrupt. */
    private static Wiring.ReadyCheck parked(AtomicReference<Round> current) {
        return () -> {
            Round round = current.get();
            round.worker.set(Thread.currentThread());
            try {
                round.never.await();
            } catch (InterruptedException e) {
                round.workerInterrupted.set(true);
                throw e;
            } finally {
                round.workerEnded.countDown();
            }
        };
    }

    /** The server the original test starts. */
    private static ControlApiApplication.Running start(Wiring.ReadyCheck ready) {
        return RawHttp.start(new MemoryStore(), null, RawHttp.DEV_TOKENS, ready, Clock.systemUTC());
    }

    /** True once the hook has recorded. False when {@link #HOOK_WAIT_MILLIS} elapses with no signal. */
    private static boolean awaitHook(Round round) throws InterruptedException {
        return round.observerRan.await(HOOK_WAIT_MILLIS, TimeUnit.MILLISECONDS);
    }

    /** Fresh latches and flags for each request. */
    private static final class Round {
        final CountDownLatch never = new CountDownLatch(1);
        final AtomicReference<Thread> worker = new AtomicReference<>();
        final AtomicBoolean workerInterrupted = new AtomicBoolean();
        final CountDownLatch workerEnded = new CountDownLatch(1);
        final AtomicReference<Boolean> requestThreadInterrupted = new AtomicReference<>();
        /** Counted down by the hook after {@link #requestThreadInterrupted} is set. */
        final CountDownLatch observerRan = new CountDownLatch(1);
    }
}
