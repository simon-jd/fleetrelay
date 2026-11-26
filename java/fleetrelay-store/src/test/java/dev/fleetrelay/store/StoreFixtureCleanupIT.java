package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.testsupport.PostgresFixture;
import org.junit.jupiter.api.Test;

/** A store that fails to open must not leave the fixture schema behind. */
class StoreFixtureCleanupIT {

    @Test
    void schemaIsDroppedWhenStoreOpenFails() {
        PostgresFixture fixture = PostgresFixture.open();
        try {
            assertThat(fixture.schemaExists()).isTrue();
            assertThatThrownBy(() -> PostgresTestSupport.finish(fixture, () -> PostgresStore.open("mysql://h/d")))
                    .isInstanceOf(IllegalArgumentException.class);
            assertThat(fixture.schemaExists()).as("schema leaked after store open failed").isFalse();
        } finally {
            fixture.close();
        }
    }
}
