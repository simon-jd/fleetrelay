package dev.fleetrelay.core;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.assertj.core.api.Assertions.catchThrowable;

import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.core.memory.MemoryStore;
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
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;

/** Port of {@code internal/control/service_test.go}: one test per Go test, same names without the prefix. */
class ControlServiceTest {

    private record Fixture(ControlService svc, MemoryStore store, DeviceSession sess, Instant now) {}

    private static Fixture fixture() {
        Instant now = Instant.parse("2026-08-31T20:00:00Z");
        MemoryStore store = new MemoryStore();
        ControlService svc = new ControlService(store, null, Duration.ofSeconds(30),
                Clock.fixed(now, ZoneOffset.UTC));
        DeviceSession sess = svc.registerSession(
                new Device("vacuum-2", "", "sim", List.of("PAUSE_TASK", "RETURN_HOME"), null, ""), "gw-a");
        return new Fixture(svc, store, sess, now);
    }

    private static CreateCommandRequest request(String leaseId, String key, String type, Instant now) {
        return new CreateCommandRequest("alice", Role.OPERATOR, "vacuum-2", leaseId, key, type, "{}",
                DeliveryPolicy.REQUIRE_ONLINE, now.plus(Duration.ofMinutes(1)));
    }

    @Test
    void testLeaseFencingAndIdempotentCommand() {
        Fixture f = fixture();
        Lease lease = f.svc.acquireLease(Role.OPERATOR, "vacuum-2", "alice");
        assertThat(catchThrowable(() -> f.svc.acquireLease(Role.OPERATOR, "vacuum-2", "bob")))
                .as("want conflict")
                .matches(e -> ControlException.is(e, ErrorKind.CONFLICT));

        CreateCommandRequest req = request(lease.id(), "browser-1", "PAUSE_TASK", f.now);
        var created = f.svc.createCommand(req);
        assertThat(created.duplicate()).as("duplicate").isFalse();
        Command c = created.command();
        var again = f.svc.createCommand(req);
        assertThat(again.duplicate()).as("idempotency duplicate").isTrue();
        assertThat(again.command().id()).isEqualTo(c.id());

        f.store.createAttempt(c.id(), "gw-a", f.sess.generation(), f.now, f.now.plusSeconds(1));
        f.svc.markDispatched(new DispatchReceipt(c.id(), c.deviceId(), "gw-a", f.sess.generation()));

        Ack ack = new Ack(c.id(), c.deviceId(), "gw-a", f.sess.generation(), c.leaseEpoch(), c.deviceSequence(),
                CommandStatus.SUCCEEDED, "ok");
        var done = f.svc.acknowledge(ack);
        assertThat(done.duplicate()).isFalse();
        assertThat(done.command().status()).isEqualTo(CommandStatus.SUCCEEDED);
        assertThat(f.svc.acknowledge(ack).duplicate()).as("duplicate ack must not change state").isTrue();
    }

    @Test
    void testStaleSessionAndLateAckReconciliation() {
        Fixture f = fixture();
        DeviceSession old = f.sess;
        Lease lease = f.svc.acquireLease(Role.OPERATOR, "vacuum-2", "alice");
        Command c = f.svc.createCommand(request(lease.id(), "x", "RETURN_HOME", f.now)).command();
        f.store.createAttempt(c.id(), "gw-a", old.generation(), f.now, f.now.plusSeconds(1));
        f.svc.markDispatched(new DispatchReceipt(c.id(), c.deviceId(), "gw-a", old.generation()));
        f.svc.registerSession(new Device("vacuum-2", "", "sim", List.of("RETURN_HOME"), null, ""), "gw-b");

        Ack ack = new Ack(c.id(), c.deviceId(), "gw-a", old.generation(), c.leaseEpoch(), c.deviceSequence(),
                CommandStatus.SUCCEEDED, "late");
        assertThatThrownBy(() -> f.svc.acknowledge(ack))
                .as("want stale session")
                .matches(e -> ControlException.is(e, ErrorKind.STALE_SESSION));
    }

    @Test
    void testConcurrentLeaseHasSingleWinner() throws InterruptedException {
        Fixture f = fixture();
        AtomicInteger wins = new AtomicInteger();
        CountDownLatch start = new CountDownLatch(1);
        List<Thread> threads = List.of("a", "b").stream()
                .map(op -> Thread.ofVirtual().start(() -> {
                    try {
                        start.await();
                        f.svc.acquireLease(Role.OPERATOR, "vacuum-2", op);
                        wins.incrementAndGet();
                    } catch (ControlException | InterruptedException e) {
                        // loser
                    }
                }))
                .toList();
        start.countDown();
        for (Thread t : threads) {
            t.join();
        }
        assertThat(wins.get()).as("wins").isEqualTo(1);
    }

    @Test
    void testStateMachineProperty() {
        List<CommandStatus> statuses = List.of(CommandStatus.ACCEPTED, CommandStatus.PENDING_TRANSPORT,
                CommandStatus.DISPATCHED, CommandStatus.SUCCEEDED, CommandStatus.FAILED, CommandStatus.ACK_TIMEOUT,
                CommandStatus.EXPIRED, CommandStatus.CANCELLED, CommandStatus.REJECTED);
        for (CommandStatus from : statuses) {
            for (CommandStatus to : statuses) {
                boolean got = CommandStatus.canTransition(from, to);
                boolean terminal = from == CommandStatus.SUCCEEDED || from == CommandStatus.FAILED
                        || from == CommandStatus.EXPIRED || from == CommandStatus.CANCELLED
                        || from == CommandStatus.REJECTED;
                assertThat(terminal && got).as("terminal %s transitions to %s", from, to).isFalse();
            }
        }
    }

    @Test
    void testFastAckIsAtomicAndBoundToAttempt() {
        Fixture f = fixture();
        Lease lease = f.svc.acquireLease(Role.OPERATOR, "vacuum-2", "alice");
        Command c = f.svc.createCommand(request(lease.id(), "fast", "PAUSE_TASK", f.now)).command();
        f.store.createAttempt(c.id(), "gw-a", f.sess.generation(), f.now, f.now.plusSeconds(1));

        Ack bad = new Ack(c.id(), c.deviceId(), "gw-a", f.sess.generation(), c.leaseEpoch(), c.deviceSequence() + 1,
                CommandStatus.SUCCEEDED, "");
        assertThatThrownBy(() -> f.svc.acknowledge(bad))
                .as("wrong sequence accepted")
                .matches(e -> ControlException.is(e, ErrorKind.INVALID));

        Ack good = new Ack(c.id(), c.deviceId(), "gw-a", f.sess.generation(), c.leaseEpoch(), c.deviceSequence(),
                CommandStatus.SUCCEEDED, "");
        var done = f.svc.acknowledge(good);
        assertThat(done.duplicate()).isFalse();
        assertThat(done.command().status()).isEqualTo(CommandStatus.SUCCEEDED);

        var late = f.svc.markDispatched(
                new DispatchReceipt(c.id(), c.deviceId(), "gw-a", f.sess.generation()));
        assertThat(late.duplicate()).as("late dispatch reconciliation").isTrue();
    }

    @Test
    void testListDevicesReflectsPresence() {
        Fixture f = fixture();
        List<Device> devices = f.svc.listDevices();
        assertThat(devices).hasSize(1);
        assertThat(devices.getFirst().id()).isEqualTo("vacuum-2");
        assertThat(devices.getFirst().state()).isEqualTo("ONLINE");
    }

    @Test
    void registerSessionRejectsAMissingDevice() {
        Fixture f = fixture();
        assertThatThrownBy(() -> f.svc.registerSession(null, "gw-a"))
                .matches(e -> ControlException.is(e, ErrorKind.INVALID))
                .hasMessageContaining("device_id and gateway_id are required");
        assertThatThrownBy(() -> f.svc.registerSession(new Device("", "", "", null, null, ""), "gw-a"))
                .matches(e -> ControlException.is(e, ErrorKind.INVALID));
        assertThatThrownBy(() -> f.svc.registerSession(new Device("vacuum-2", "", "", null, null, ""), ""))
                .matches(e -> ControlException.is(e, ErrorKind.INVALID));
        assertThatThrownBy(() -> f.svc.registerSession(new Device("vacuum-2", "", "", null, null, ""), null))
                .matches(e -> ControlException.is(e, ErrorKind.INVALID));
    }

    @Test
    void presenceFailureRestoresTheInterruptFlag() {
        Instant now = Instant.parse("2026-08-31T20:00:00Z");
        MemoryStore store = new MemoryStore();
        Clock clock = Clock.fixed(now, ZoneOffset.UTC);
        ControlService setup = new ControlService(store, null, Duration.ZERO, clock);
        assertThat(setup.leaseTtl()).isEqualTo(Duration.ofSeconds(30));
        setup.registerSession(new Device("vacuum-2", "", "sim", List.of("PAUSE_TASK"), null, ""), "gw-a");
        Lease lease = setup.acquireLease(Role.OPERATOR, "vacuum-2", "alice");
        Presence down = id -> {
            throw new RuntimeException(new InterruptedException("stop"));
        };
        ControlService svc = new ControlService(store, down, Duration.ofSeconds(-1), clock);
        assertThat(svc.leaseTtl()).isEqualTo(Duration.ofSeconds(30));
        CreateCommandRequest req = request(lease.id(), "p", "PAUSE_TASK", now);
        try {
            assertThat(Thread.currentThread().isInterrupted()).isFalse();
            assertThatThrownBy(() -> svc.createCommand(req))
                    .matches(e -> ControlException.is(e, ErrorKind.UNAVAILABLE))
                    .hasMessageContaining("presence: ");
            assertThat(Thread.currentThread().isInterrupted()).isTrue();
            assertThatThrownBy(svc::listDevices)
                    .matches(e -> ControlException.is(e, ErrorKind.UNAVAILABLE))
                    .hasMessageContaining("dependency unavailable: presence: ");
        } finally {
            Thread.interrupted();
        }
    }

    @Test
    void expiresAtEchoesTheRequestOffset() {
        Fixture f = fixture();
        Lease lease = f.svc.acquireLease(Role.OPERATOR, "vacuum-2", "alice");
        GoTime.Value exp = GoTime.parse("2030-01-01T12:00:00.5+02:00");
        Command c = f.svc.createCommand(request(lease.id(), "off", "PAUSE_TASK", f.now).withExpiresAt(exp)).command();
        assertThat(GoTime.format(c.expiresAt())).isEqualTo("2030-01-01T12:00:00.5+02:00");
        assertThat(GoJson.write(c)).contains("\"expires_at\":\"2030-01-01T12:00:00.5+02:00\"");
        assertThat(GoTime.format(GoTime.parse("2030-01-01T12:00:00+00:00"))).isEqualTo("2030-01-01T12:00:00Z");
        assertThat(GoTime.format(GoTime.parse("2030-01-01T12:00:00Z"))).isEqualTo("2030-01-01T12:00:00Z");
    }
}
