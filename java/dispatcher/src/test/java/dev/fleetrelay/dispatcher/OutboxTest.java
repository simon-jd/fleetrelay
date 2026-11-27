package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import java.time.Duration;
import org.junit.jupiter.api.Test;

/** {@code TestPublicationBackoffBounds}. */
class OutboxTest {

    @Test
    void publicationBackoffBounds() {
        record Window(int failures, Duration low, Duration high) {}
        Window[] windows = {
            new Window(-1, Duration.ofMillis(500), Duration.ofSeconds(1)),
            new Window(0, Duration.ofMillis(500), Duration.ofSeconds(1)),
            new Window(1, Duration.ofSeconds(1), Duration.ofSeconds(2)),
            new Window(4, Duration.ofSeconds(8), Duration.ofSeconds(16)),
            new Window(5, Duration.ofSeconds(15), Duration.ofSeconds(30)),
            new Window(Integer.MAX_VALUE, Duration.ofSeconds(15), Duration.ofSeconds(30)),
        };
        for (Window window : windows) {
            for (int i = 0; i < 100; i++) {
                Duration got = Outbox.publicationBackoff(window.failures);
                assertThat(got).as("failure count %s sample %s", window.failures, i)
                        .isGreaterThanOrEqualTo(window.low)
                        .isLessThanOrEqualTo(window.high);
            }
        }
    }
}
