package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import java.time.Instant;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import org.junit.jupiter.api.Test;

class HalfOpenRigIT {

    @Test
    void observationsAfterTheDeadlineDoNotCount() {
        var stopped = new AtomicBoolean();
        var wait = new CountDownLatch(1);
        var observed = HalfOpenRig.await(Instant.now().plusSeconds(2), () -> {
            try {
                wait.await(5, TimeUnit.SECONDS);
            } catch (InterruptedException e) {
                stopped.set(true);
                Thread.currentThread().interrupt();
            }
            return true;
        });
        assertThat(observed).isEmpty();
        assertThat(stopped).as("expiry interrupts the pending probe").isTrue();
    }

    @Test
    void twoDatabasesCanHaveIndependentHoldersOfTheSameLock() throws Exception {
        try (var first = PrivateDb.open(); var second = PrivateDb.open();
                var firstLeader = first.store.tryDispatcherLeadership().orElseThrow();
                var secondLeader = second.store.tryDispatcherLeadership().orElseThrow()) {
            var firstPids = HalfOpenRig.lockHolders(first);
            var secondPids = HalfOpenRig.lockHolders(second);
            assertThat(firstPids).hasSize(1);
            assertThat(secondPids).hasSize(1).doesNotContainAnyElementsOf(firstPids);
        }
    }
}
