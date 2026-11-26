package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.util.Optional;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

/** Java-only: the advisory-lock leader on its dedicated connection (Go has no direct test of this function). */
class DispatcherLeadershipIT {

    private PostgresTestSupport pg;

    @AfterEach
    void cleanup() {
        if (pg != null) {
            pg.close();
        }
    }

    @Test
    void singleLeaderUntilReleaseAndLossIsDetected() {
        pg = PostgresTestSupport.create();
        Optional<DispatcherLeadership> first = pg.store.tryDispatcherLeadership();
        assertThat(first).isPresent();
        try (DispatcherLeadership leader = first.get()) {
            leader.check();
            assertThat(pg.store.tryDispatcherLeadership()).as("second leader").isEmpty();
            // Kill the leader's backend: PostgreSQL drops the session lock and check must fail.
            pg.pool.sql("SELECT pg_terminate_backend(pid, 5000) FROM pg_locks WHERE locktype='advisory' AND granted "
                    + "AND pid<>pg_backend_pid()").query(Boolean.class).list();
            assertThatThrownBy(leader::check).isInstanceOf(RuntimeException.class);
        }
        Optional<DispatcherLeadership> next = pg.store.tryDispatcherLeadership();
        assertThat(next).as("lock released after loss").isPresent();
        next.get().close();
        Optional<DispatcherLeadership> again = pg.store.tryDispatcherLeadership();
        assertThat(again).as("lock released by close").isPresent();
        again.get().close();
    }
}
