package dev.fleetrelay.store;

import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.core.model.Lease;
import dev.fleetrelay.core.model.Role;
import dev.fleetrelay.testsupport.PostgresFixture;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.UUID;
import java.util.function.Supplier;
import org.springframework.jdbc.core.simple.JdbcClient;

/**
 * Store-side view of {@link PostgresFixture}: the shared schema and migrations, plus a {@link PostgresStore} opened
 * on the fixture DSN and the {@code testutil.Command} helper. The fixture does not depend on this module.
 *
 * <p>If opening the store throws, the schema is still dropped. {@link #close()} drops the schema even when
 * {@link PostgresStore#close()} throws.
 */
final class PostgresTestSupport implements AutoCloseable {

    final PostgresStore store;
    final JdbcClient pool;
    final String dsn;
    final String schema;
    private final PostgresFixture fixture;

    private PostgresTestSupport(PostgresFixture fixture, PostgresStore store) {
        this.fixture = fixture;
        this.store = store;
        this.pool = fixture.jdbc;
        this.dsn = fixture.dsn;
        this.schema = fixture.schema;
    }

    static PostgresTestSupport create() {
        PostgresFixture fixture = PostgresFixture.open();
        return finish(fixture, () -> PostgresStore.open(fixture.dsn));
    }

    /** Opens {@code store} and, on any failure, drops the fixture schema before rethrowing. */
    static PostgresTestSupport finish(PostgresFixture fixture, Supplier<PostgresStore> openStore) {
        try {
            return new PostgresTestSupport(fixture, openStore.get());
        } catch (Throwable failure) {
            try {
                fixture.close();
            } catch (Throwable cleanup) {
                failure.addSuppressed(cleanup);
            }
            if (failure instanceof RuntimeException runtime) {
                throw runtime;
            }
            if (failure instanceof Error error) {
                throw error;
            }
            throw new IllegalStateException(failure);
        }
    }

    /**
     * Closes {@code first} and then {@code second}. The second close runs even when the first throws; a second
     * failure is attached as a suppressed exception.
     */
    static void closeInOrder(AutoCloseable first, AutoCloseable second) {
        RuntimeException primary = null;
        try {
            first.close();
        } catch (RuntimeException e) {
            primary = e;
        } catch (Exception e) {
            primary = new IllegalStateException(e);
        }
        try {
            second.close();
        } catch (RuntimeException e) {
            if (primary == null) {
                primary = e;
            } else {
                primary.addSuppressed(e);
            }
        } catch (Exception e) {
            IllegalStateException wrapped = new IllegalStateException(e);
            if (primary == null) {
                primary = wrapped;
            } else {
                primary.addSuppressed(wrapped);
            }
        }
        if (primary != null) {
            throw primary;
        }
    }

    static Path migrationsDir() {
        return PostgresFixture.migrationsDir();
    }

    static String read(Path file) {
        return PostgresFixture.read(file);
    }

    /** {@code testutil.Command}: a registered device, an hour lease for alice and one PAUSE_TASK command. */
    static Fixture command(PostgresStore db, Instant now) {
        DeviceSession sess = db.registerSession(
                new Device(UUID.randomUUID().toString(), "", "sim", List.of("PAUSE_TASK"), null, null), "gw-a", now);
        Lease l = db.acquireLease(sess.deviceId(), "alice", Duration.ofHours(1), now);
        Command c = db.createCommand(new CreateCommandRequest("alice", Role.OPERATOR, sess.deviceId(), l.id(),
                UUID.randomUUID().toString(), "PAUSE_TASK", "{}", DeliveryPolicy.REQUIRE_ONLINE,
                now.plus(Duration.ofMinutes(1))), now).command();
        return new Fixture(c, sess);
    }

    record Fixture(Command command, DeviceSession session) {}

    void exec(String sql) {
        fixture.exec(sql);
    }

    @Override
    public void close() {
        closeInOrder(store, fixture);
    }
}
