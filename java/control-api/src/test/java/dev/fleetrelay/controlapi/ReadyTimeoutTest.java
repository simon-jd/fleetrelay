package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.memory.MemoryStore;
import java.time.Clock;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

/**
 * AM3: {@code /readyz} waits at most 5 s for the readiness check, then interrupts the worker (never the request
 * thread) and answers 503 with the complete body.
 */
class ReadyTimeoutTest {

    @AfterEach
    void clearHook() {
        ControlRouter.readyzObserver = null;
    }

    @Test
    void blockedCheckIsBoundedAndOnlyTheWorkerIsInterrupted() throws Exception {
        AtomicReference<Round> current = new AtomicReference<>();
        Wiring.ReadyCheck parked = () -> {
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
        try (ControlApiApplication.Running app = RawHttp.start(new MemoryStore(), null, RawHttp.DEV_TOKENS, parked,
                Clock.systemUTC())) {
            for (int i = 0; i < 2; i++) {
                Round round = new Round();
                current.set(round);
                ControlRouter.readyzObserver = t -> round.requestThreadInterrupted.set(t.isInterrupted());
                long started = System.nanoTime();
                try (RawHttp.Conn conn = new RawHttp.Conn(app.port())) {
                    conn.send(RawHttp.request("GET", "/readyz", (byte[]) null));
                    RawHttp.Response r = conn.read("GET");
                    long millis = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started);
                    assertThat(millis).as("round %d", i).isBetween(4500L, 6000L);
                    assertThat(r.statusLine()).isEqualTo("HTTP/1.1 503 ");
                    assertThat(r.text()).isEqualTo("{\"status\":\"unavailable\"}\n");
                }
                assertThat(round.workerEnded.await(1, TimeUnit.SECONDS)).as("round %d", i).isTrue();
                assertThat(round.workerInterrupted.get()).as("round %d", i).isTrue();
                assertThat(round.worker.get().isVirtual()).isTrue();
                assertThat(round.requestThreadInterrupted.get()).as("round %d", i).isFalse();
            }
        }
    }

    /** Fresh latches and flags for each request. */
    private static final class Round {
        final CountDownLatch never = new CountDownLatch(1);
        final AtomicReference<Thread> worker = new AtomicReference<>();
        final AtomicBoolean workerInterrupted = new AtomicBoolean();
        final CountDownLatch workerEnded = new CountDownLatch(1);
        final AtomicReference<Boolean> requestThreadInterrupted = new AtomicReference<>();
    }
}
