package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariDataSource;
import dev.fleetrelay.core.model.Ack;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.core.model.DispatchReceipt;
import dev.fleetrelay.core.model.Lease;
import dev.fleetrelay.core.model.Role;
import java.sql.Connection;
import java.time.Duration;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

/**
 * Success-path statement order transcribed from {@code internal/control/postgres/store.go}. The JDBC text is the Go
 * text with {@code $n} replaced by {@code ?}. The test does not read the store's SQL constants.
 */
class TransactionOrderIT {

    private static final String COLS = "command_id,idempotency_key,operator_id,device_id,device_sequence,lease_id,"
            + "lease_epoch,command_type,payload,delivery_policy,expires_at,status,result_detail,created_at,updated_at";
    private static final String LOCK = "SELECT pg_advisory_xact_lock(hashtext(?))";
    private static final String OUTBOX = "INSERT INTO outbox(aggregate_id,kind,payload,business_key,created_at,"
            + "next_publish_at) VALUES(?,?,?,?,?,?) ON CONFLICT(business_key) DO NOTHING";
    private static final String FOR_UPDATE = "SELECT " + COLS + " FROM commands WHERE command_id=? FOR UPDATE";
    /** store.go:102 */
    private static final String DEVICES = "INSERT INTO devices(device_id,display_name,adapter_type,capabilities,"
            + "last_seen_at) VALUES(?,?,?,?,?)\n"
            + "\t\tON CONFLICT(device_id) DO UPDATE SET display_name=excluded.display_name,"
            + "adapter_type=excluded.adapter_type,capabilities=excluded.capabilities,"
            + "last_seen_at=excluded.last_seen_at,version=devices.version+1";
    /** store.go:323 */
    private static final String MARK_ROUTE = """
            SELECT EXISTS(
            \t\tSELECT 1 FROM command_attempts a
            \t\tWHERE a.command_id=? AND a.target_gateway_id=? AND a.target_session_generation=?
            \t\tAND a.attempt=(SELECT MAX(attempt) FROM command_attempts WHERE command_id=?)
            \t) AND EXISTS(
            \t\tSELECT 1 FROM device_sessions s WHERE s.device_id=? AND s.gateway_id=? AND s.session_generation=?
            \t\tAND s.session_generation=(SELECT MAX(session_generation) FROM device_sessions WHERE device_id=?)
            \t)""";
    /** store.go:368 */
    private static final String ACK_ROUTE = """
            SELECT EXISTS(
            \t\tSELECT 1 FROM command_attempts a WHERE a.command_id=? AND a.target_gateway_id=? AND a.target_session_generation=?
            \t\tAND a.attempt=(SELECT MAX(attempt) FROM command_attempts WHERE command_id=?)
            \t) AND EXISTS(
            \t\tSELECT 1 FROM device_sessions s WHERE s.device_id=? AND s.gateway_id=? AND s.session_generation=?
            \t\tAND s.session_generation=(SELECT MAX(session_generation) FROM device_sessions WHERE device_id=?)
            \t)""";
    /** store.go:457 */
    private static final String UNPUBLISHED = "SELECT EXISTS(SELECT 1 FROM outbox WHERE aggregate_id=?::text AND "
            + "kind='command.delivery' AND published_at IS NULL)\n"
            + "\t\tOR EXISTS(SELECT 1 FROM command_attempts WHERE command_id=?::uuid AND attempt_deadline>?)";

    private PostgresTestSupport pg;
    private PostgresStore store;
    private JdbcProbes.Log log;

    @BeforeEach
    void open() {
        pg = PostgresTestSupport.create();
        log = new JdbcProbes.Log();
        HikariDataSource hikari = (HikariDataSource) pg.store.dataSource();
        store = new PostgresStore(JdbcProbes.tracing(hikari, log), hikari, PgUrl.parse(pg.dsn));
    }

    @AfterEach
    void shut() {
        if (pg != null) {
            pg.close();
        }
    }

    @Test
    void registerSessionOrder() {
        Instant now = micros();
        Device device = new Device(UUID.randomUUID().toString(), "", "sim", List.of("PAUSE_TASK"), null, null);
        log.clear();
        store.registerSession(device, "gw-a", now);
        expect(device.id(), false, DEVICES, LOCK,
                "SELECT COALESCE(MAX(session_generation),0)+1 FROM device_sessions WHERE device_id=?",
                "INSERT INTO device_sessions(session_id,device_id,gateway_id,session_generation,started_at) "
                        + "VALUES(?,?,?,?,?)",
                OUTBOX);
    }

    @Test
    void acquireLeaseOrder() {
        Instant now = micros();
        DeviceSession session = store.registerSession(
                new Device(UUID.randomUUID().toString(), "", "sim", List.of("PAUSE_TASK"), null, null), "gw-a", now);
        log.clear();
        store.acquireLease(session.deviceId(), "alice", Duration.ofHours(1), now);
        expect(session.deviceId(), false, LOCK,
                "SELECT EXISTS(SELECT 1 FROM devices WHERE device_id=?)",
                "UPDATE control_leases SET status='EXPIRED' WHERE device_id=? AND status='ACTIVE' AND expires_at <= ?",
                "SELECT lease_id,device_id,operator_id,lease_epoch,expires_at,status FROM control_leases "
                        + "WHERE device_id=? AND status='ACTIVE'",
                "INSERT INTO device_counters(device_id,next_sequence,next_lease_epoch) VALUES(?,1,2) "
                        + "ON CONFLICT(device_id) DO UPDATE SET next_lease_epoch=device_counters.next_lease_epoch+1 "
                        + "RETURNING next_lease_epoch-1",
                "INSERT INTO control_leases(lease_id,device_id,operator_id,lease_epoch,expires_at,status) "
                        + "VALUES(?,?,?,?,?,'ACTIVE')",
                OUTBOX);
    }

    @Test
    void markDispatchedOrder() {
        Held held = attempt();
        log.clear();
        store.markDispatched(new DispatchReceipt(held.command.id(), held.command.deviceId(), "gw-a",
                held.session.generation()), held.now);
        expect(held.command.deviceId(), false, FOR_UPDATE, LOCK, MARK_ROUTE,
                "UPDATE commands SET status=?,updated_at=? WHERE command_id=?", OUTBOX);
    }

    @Test
    void acknowledgeOrder() {
        Held held = attempt();
        log.clear();
        store.acknowledge(new Ack(held.command.id(), held.command.deviceId(), "gw-a", held.session.generation(),
                held.command.leaseEpoch(), held.command.deviceSequence(), CommandStatus.SUCCEEDED, ""), held.now);
        expect(held.command.deviceId(), false, FOR_UPDATE, LOCK, ACK_ROUTE,
                "UPDATE commands SET status=?,result_detail=?,updated_at=? WHERE command_id=?", OUTBOX);
    }

    @Test
    void createAttemptOrder() {
        Held held = command(micros(), micros().plus(Duration.ofHours(1)));
        log.clear();
        store.createAttempt(held.command.id(), "gw-a", held.session.generation(), held.now,
                held.now.plus(Duration.ofMinutes(30)));
        expect(held.command.deviceId(), true, FOR_UPDATE, LOCK,
                "SELECT EXISTS(SELECT 1 FROM control_leases WHERE lease_id=? AND device_id=? AND lease_epoch=? "
                        + "AND status='ACTIVE' AND expires_at>?)",
                "SELECT EXISTS(SELECT 1 FROM device_sessions WHERE device_id=? AND gateway_id=? AND "
                        + "session_generation=? AND session_generation=(SELECT MAX(session_generation) FROM "
                        + "device_sessions WHERE device_id=?))",
                "SELECT EXISTS(SELECT 1 FROM commands WHERE device_id=? AND device_sequence<? AND status NOT IN "
                        + "('SUCCEEDED','FAILED','EXPIRED','CANCELLED'))",
                UNPUBLISHED,
                "SELECT COALESCE(MAX(attempt),0)+1 FROM command_attempts WHERE command_id=?",
                "INSERT INTO command_attempts(command_id,attempt,target_gateway_id,target_session_generation,"
                        + "routed_at,attempt_deadline) VALUES(?,?,?,?,?,?)",
                OUTBOX,
                "UPDATE outbox SET published_at=? WHERE aggregate_id=? AND kind='command.created' "
                        + "AND published_at IS NULL");
    }

    @Test
    void prepareExpiredOrder() {
        Instant now = micros();
        Held held = command(now, now.minusSeconds(5));
        log.clear();
        store.prepareOutboxCommand(held.command.id(), now);
        expect(held.command.deviceId(), false, FOR_UPDATE,
                "SELECT EXISTS(SELECT 1 FROM command_attempts WHERE command_id=?)",
                LOCK,
                "UPDATE commands SET status=?,updated_at=? WHERE command_id=?",
                OUTBOX);
    }

    @Test
    void resolveExpiredOrder() {
        Instant now = micros();
        Held held = command(now, now.plus(Duration.ofMinutes(1)));
        store.createAttempt(held.command.id(), "gw-a", held.session.generation(), now, now.plusSeconds(10));
        log.clear();
        store.resolveAttemptDeadline(held.command.id(), 3, now.plus(Duration.ofHours(2)));
        expect(held.command.deviceId(), false, FOR_UPDATE, LOCK,
                "SELECT COUNT(*) FROM command_attempts WHERE command_id=?",
                "UPDATE commands SET status=?,updated_at=? WHERE command_id=?",
                OUTBOX);
    }

    private void expect(String deviceId, boolean serializable, String... sql) {
        List<JdbcProbes.Event> events = List.copyOf(log.events);
        List<String> got = events.stream().filter(JdbcProbes.Sql.class::isInstance).map(JdbcProbes.Sql.class::cast)
                .map(JdbcProbes.Sql::sql).toList();
        assertThat(got).containsExactly(sql);
        int beginAt = -1;
        int commitAt = -1;
        for (int i = 0; i < events.size(); i++) {
            if (beginAt < 0 && events.get(i) instanceof JdbcProbes.Begin) {
                beginAt = i;
            }
            if (events.get(i) instanceof JdbcProbes.Commit) {
                commitAt = i;
            }
        }
        assertThat(beginAt).isGreaterThanOrEqualTo(0);
        assertThat(commitAt).isGreaterThan(beginAt);
        assertThat(events.stream().filter(JdbcProbes.Begin.class::isInstance).count()).isEqualTo(1);
        assertThat(events.stream().filter(JdbcProbes.Commit.class::isInstance).count()).isEqualTo(1);
        assertThat(events.stream().filter(JdbcProbes.Rollback.class::isInstance).count()).isZero();
        for (int i = 0; i < events.size(); i++) {
            if (events.get(i) instanceof JdbcProbes.Sql) {
                assertThat(i).isGreaterThan(beginAt).isLessThan(commitAt);
            }
        }
        int connection = events.get(beginAt).connection();
        assertThat(events).allSatisfy(event -> assertThat(event.connection()).isEqualTo(connection));
        JdbcProbes.Sql lock = events.stream().filter(JdbcProbes.Sql.class::isInstance).map(JdbcProbes.Sql.class::cast)
                .filter(s -> s.sql().contains("pg_advisory_xact_lock")).findFirst().orElseThrow();
        assertThat(lock.params()).containsExactly(deviceId);
        boolean saw = events.stream().anyMatch(e -> e instanceof JdbcProbes.Isolation iso
                && iso.level() == Connection.TRANSACTION_SERIALIZABLE);
        assertThat(saw).isEqualTo(serializable);
        if (serializable) {
            int isoAt = -1;
            int sqlAt = -1;
            for (int i = 0; i < events.size(); i++) {
                JdbcProbes.Event event = events.get(i);
                if (isoAt < 0 && event instanceof JdbcProbes.Isolation iso
                        && iso.level() == Connection.TRANSACTION_SERIALIZABLE) {
                    isoAt = i;
                }
                if (sqlAt < 0 && event instanceof JdbcProbes.Sql) {
                    sqlAt = i;
                }
            }
            assertThat(isoAt).isGreaterThanOrEqualTo(0);
            assertThat(sqlAt).isGreaterThan(isoAt);
        }
    }

    private Held attempt() {
        Held held = command(micros(), micros().plus(Duration.ofHours(1)));
        store.createAttempt(held.command.id(), "gw-a", held.session.generation(), held.now,
                held.now.plus(Duration.ofMinutes(30)));
        return held;
    }

    private Held command(Instant now, Instant expiresAt) {
        DeviceSession session = store.registerSession(
                new Device(UUID.randomUUID().toString(), "", "sim", List.of("PAUSE_TASK"), null, null), "gw-a", now);
        Lease lease = store.acquireLease(session.deviceId(), "alice", Duration.ofHours(1), now);
        Command command = store.createCommand(new CreateCommandRequest("alice", Role.OPERATOR, session.deviceId(),
                lease.id(), UUID.randomUUID().toString(), "PAUSE_TASK", "{}", DeliveryPolicy.REQUIRE_ONLINE, expiresAt),
                now).command();
        return new Held(session, command, now);
    }

    private static Instant micros() {
        return Instant.now().truncatedTo(ChronoUnit.MICROS);
    }

    private record Held(DeviceSession session, Command command, Instant now) {}
}
