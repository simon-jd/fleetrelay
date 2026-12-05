package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.util.ArrayDeque;
import java.util.Deque;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;

/** Setup lease requests retry an I/O failure or a 5xx, and never a 4xx. The final self-test lost a run to one I/O error. */
class SetupRetryTest {

    private static Loadgen.SetupCall<String> script(Integer... statuses) {
        Deque<Integer> queue = new ArrayDeque<>(List.of(statuses));
        return () -> {
            Integer status = queue.poll();
            if (status == null) {
                return "lease";
            }
            throw new ControlClient.RequestFailed("lease acquire failed: HTTP " + status, status);
        };
    }

    @Test
    void anIoFailureAndA5xxAreRetriedAndCounted() throws Exception {
        AtomicInteger retries = new AtomicInteger();
        AtomicInteger pauses = new AtomicInteger();
        String lease = Loadgen.retrySetup(script(-1, 503), 3, pauses::incrementAndGet, retries);
        assertThat(lease).isEqualTo("lease");
        assertThat(retries).hasValue(2);
        assertThat(pauses).hasValue(2);
    }

    @Test
    void aClientErrorIsNotRetried() {
        AtomicInteger retries = new AtomicInteger();
        assertThatThrownBy(() -> Loadgen.retrySetup(script(409), 3, () -> { }, retries))
                .isInstanceOf(ControlClient.RequestFailed.class).hasMessageContaining("HTTP 409");
        assertThat(retries).hasValue(0);
    }

    @Test
    void theLastTransientFailureIsThrown() {
        AtomicInteger retries = new AtomicInteger();
        assertThatThrownBy(() -> Loadgen.retrySetup(script(-1, -1, -1), 3, () -> { }, retries))
                .isInstanceOf(ControlClient.RequestFailed.class).hasMessageContaining("HTTP -1");
        assertThat(retries).hasValue(2);
    }
}
