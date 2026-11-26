package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.util.concurrent.atomic.AtomicBoolean;
import org.junit.jupiter.api.Test;

/** The schema drop is the second close, so it runs when closing the store throws. */
class PostgresTestSupportCleanupTest {

    @Test
    void secondCloseRunsWhenTheFirstThrows() {
        AtomicBoolean dropped = new AtomicBoolean();
        assertThatThrownBy(() -> PostgresTestSupport.closeInOrder(() -> {
            throw new IllegalStateException("store close");
        }, () -> dropped.set(true))).isInstanceOf(IllegalStateException.class).hasMessage("store close");
        assertThat(dropped).isTrue();
    }

    @Test
    void secondFailureIsSuppressed() {
        AtomicBoolean dropped = new AtomicBoolean();
        assertThatThrownBy(() -> PostgresTestSupport.closeInOrder(() -> {
            throw new IllegalStateException("store close");
        }, () -> {
            dropped.set(true);
            throw new IllegalStateException("drop");
        })).isInstanceOf(IllegalStateException.class).hasMessage("store close").satisfies(e -> {
            assertThat(e.getSuppressed()).hasSize(1);
            assertThat(e.getSuppressed()[0]).isInstanceOf(IllegalStateException.class).hasMessage("drop");
        });
        assertThat(dropped).isTrue();
    }
}
