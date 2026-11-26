package dev.fleetrelay.testsupport;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/**
 * Schema lifecycle against PostgreSQL: migrations apply, and a failed apply or a missing directory still drops the
 * schema that was created first.
 */
class PostgresFixtureIT {

    @Test
    void migrationsApplyAndCloseDropsTheSchema() {
        PostgresFixture fx = PostgresFixture.open();
        try {
            assertThat(fx.schema).startsWith("test_").hasSize("test_".length() + 8);
            assertThat(fx.dsn).contains("search_path=" + fx.schema);
            assertThat(fx.jdbc.sql("SELECT count(*) FROM devices").query(Long.class).single()).isZero();
            assertThat(fx.schemaExists()).isTrue();
            String url = System.getenv("FLEETRELAY_TEST_DATABASE_URL");
            if (url == null || url.isBlank()) {
                assertThat(fx.jdbc.sql("SHOW server_version").query(String.class).single()).startsWith("17.6");
            }
        } finally {
            fx.close();
        }
        assertThat(fx.schemaExists()).isFalse();
        fx.close();
    }

    @Test
    void schemaIsDroppedWhenMigrationSqlFails(@TempDir Path dir) throws IOException {
        Files.writeString(dir.resolve("000001_bad.up.sql"), "THIS IS NOT SQL;");
        assertSchemaCountUnchanged(() -> PostgresFixture.open(dir), IllegalStateException.class);
    }

    @Test
    void schemaIsDroppedWhenMigrationsDirIsMissing(@TempDir Path dir) {
        assertSchemaCountUnchanged(() -> PostgresFixture.open(dir.resolve("missing")), IllegalStateException.class);
    }

    @Test
    void schemaIsDroppedWhenThereAreNoUpMigrations(@TempDir Path dir) {
        assertSchemaCountUnchanged(() -> PostgresFixture.open(dir), AssertionError.class);
    }

    private static void assertSchemaCountUnchanged(Runnable open, Class<? extends Throwable> failure) {
        PostgresFixture live = PostgresFixture.open();
        try {
            long before = live.countOwnTestSchemas();
            assertThatThrownBy(open::run).isInstanceOf(failure);
            assertThat(live.countOwnTestSchemas()).as("schema leaked on a failed open").isEqualTo(before);
        } finally {
            live.close();
        }
    }
}
