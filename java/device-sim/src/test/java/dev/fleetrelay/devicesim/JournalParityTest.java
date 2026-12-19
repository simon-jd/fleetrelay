package dev.fleetrelay.devicesim;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.runtime.Ctx;
import fleetrelay.v1.Relay;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.Locale;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;

/** Correctness counterparts of the Go journal workloads. No Java timings are used in the performance report. */
@Timeout(120)
class JournalParityTest {
    private static final String SUCCESS = "executed by deterministic simulator";
    private static final long DELAY = TimeUnit.MILLISECONDS.toNanos(25);
    private static final int EXISTING = 2048;
    private static final int COMMANDS = 8 + 192 + 4;

    @TempDir
    Path tmp;

    private static Relay.Command.Builder command(int sequence) {
        String id = String.format(Locale.ROOT, "inspection-%06d", sequence);
        return TestFixtures.testCommand().toBuilder().setCommandId(id).setIdempotencyKey("id-" + id)
                .setLeaseEpoch((sequence - 1) / 256 + 1).setDeviceSequence(sequence)
                .setExpiresAt(Simulator.timestamp(Instant.parse("2090-01-01T00:00:00Z")));
    }

    private static void deliver(DeviceState state, Relay.Command command, long generation,
                                boolean fresh, String detail, long delay) {
        String device = state.snapshot().deviceId();
        var result = state.execute(Ctx.background(), device, generation, command, delay);
        assertThat(result.failure()).isNull();
        assertThat(result.fresh()).isEqualTo(fresh);
        assertThat(result.ack()).isEqualTo(Relay.CommandAck.newBuilder().setDeviceId(device)
                .setCommandId(command.getCommandId()).setDeviceSequence(command.getDeviceSequence())
                .setSessionGeneration(generation).setLeaseEpoch(command.getLeaseEpoch()).setDetail(detail)
                .setResult(SUCCESS.equals(detail) ? Relay.AckResult.ACK_RESULT_SUCCEEDED
                        : Relay.AckResult.ACK_RESULT_REJECTED).build());
    }

    @Test
    void snapshotSurvivesEscapedIdsAndReopen() throws Exception {
        String device = "device\"-上游";
        Path path = tmp.resolve("sim.json");
        DeviceState state = DeviceState.open(path.toString(), device);
        try {
            for (int i = 1; i <= 70; i++) {
                var c = TestFixtures.testCommand().toBuilder().setDeviceSequence(i).setLeaseEpoch(i / 7 + 1)
                        .setCommandId(String.format(Locale.ROOT, "cmd-%03d / <&> \n\t \"%c", 100 - i, 'a' + i))
                        .setExpiresAt(Simulator.timestamp(Instant.ofEpochSecond(3000000000L))).build();
                deliver(state, c, 1, true, SUCCESS, 0);
                assertThat(Files.readAllBytes(path)).isEqualTo(JournalCodec.encode(state.snapshot()));
                if (i % 11 == 0) {
                    state.close();
                    state = DeviceState.open(path.toString(), device);
                    deliver(state, c, 1, false, SUCCESS, 0);
                }
                assertThat(state.snapshot().effects()).isEqualTo(i);
            }
        } finally {
            state.close();
        }
    }

    @Test
    void rejectedDeliveriesCannotChangeTheJournal() throws Exception {
        Path path = tmp.resolve("state.json");
        DeviceState state = DeviceState.open(path.toString(), "sim-restart");
        try {
            for (int i = 1; i <= 96; i++) {
                var c = command(i).setCommandId(String.format(Locale.ROOT, "cmd-%03d\t☃\n<&>\\\"", 97 - i))
                        .setLeaseEpoch(2 + i / 16);
                deliver(state, c.build(), 1, true, SUCCESS, 0);
                byte[] committed = JournalCodec.encode(state.snapshot());
                if (i % 9 == 0) {
                    state.close();
                    state = DeviceState.open(path.toString(), "sim-restart");
                }
                deliver(state, c.build(), 2, false, "stale_session", 0);
                deliver(state, c.setSessionGeneration(2).build(), 2, false, SUCCESS, 0);
                deliver(state, c.setCommandType("RETURN_HOME").build(), 2, false, "command_fingerprint_conflict", 0);
                deliver(state, c.setCommandId("retry-" + i).build(), 2, false, "stale_sequence", 0);
                deliver(state, c.setLeaseEpoch(1).build(), 2, false, "stale_lease", 0);
                c.setDeviceSequence(i + 1).setLeaseEpoch(state.snapshot().leaseEpoch());
                deliver(state, c.setExpiresAt(Simulator.timestamp(Instant.ofEpochSecond(10))).build(), 2, false,
                        "expired", 0);
                deliver(state, c.clearExpiresAt().build(), 2, false, "invalid_command", 0);
                assertThat(state.snapshot().effects()).isEqualTo(i);
                assertThat(JournalCodec.encode(state.snapshot())).isEqualTo(committed);
                assertThat(Files.readAllBytes(path)).isEqualTo(committed);
            }
        } finally {
            state.close();
        }
    }

    @Test
    void durableWorkloadMatchesGoSnapshots() throws Exception {
        int devices = 8;
        CyclicBarrier start = new CyclicBarrier(devices);
        var results = new ArrayList<Future<byte[]>>();
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        try (var pool = Executors.newFixedThreadPool(devices)) {
            for (int i = 0; i < devices; i++) {
                String id = "sensor-" + i;
                results.add(pool.submit(() -> runDevice(id, start)));
            }
            for (var result : results) {
                digest.update(result.get());
                digest.update((byte) '\n');
            }
        }
        // Each Go arm in docs/evidence/journal-perf/mac/runs.jsonl has this canonical snapshot digest.
        assertThat(HexFormat.of().formatHex(digest.digest()))
                .isEqualTo("0a2c6e00bc2ed778ac1dcc6d247cbe11ae807537c89cdc648eb2ea4f976217b7");
    }

    private byte[] runDevice(String id, CyclicBarrier start) throws Exception {
        Path path = tmp.resolve(id + ".json");
        var prior = new HashMap<String, CachedResult>();
        for (int seq = 1; seq <= EXISTING; seq++) {
            var c = command(seq).build();
            prior.put(c.getCommandId(), new CachedResult(Relay.AckResult.ACK_RESULT_SUCCEEDED_VALUE,
                    SUCCESS, CommandDigest.hex(c), seq, c.getLeaseEpoch()));
        }
        Files.write(path, JournalCodec.encode(new Snapshot(1, id, EXISTING, command(EXISTING).getLeaseEpoch(),
                EXISTING, prior)));
        try (var state = DeviceState.open(path.toString(), id)) {
            start.await(30, TimeUnit.SECONDS);
            for (int i = 1; i <= COMMANDS; i++) {
                deliver(state, command(EXISTING + i).build(), 1, true, SUCCESS, DELAY);
                if (i % 4 == 0) {
                    deliver(state, command(EXISTING + i - 3).build(), 1, false, SUCCESS, DELAY);
                }
            }
        }
        try (var state = DeviceState.open(path.toString(), id)) {
            for (int i = 1; i <= COMMANDS; i++) {
                deliver(state, command(EXISTING + i).build(), 1, false, SUCCESS, DELAY);
            }
            assertThat(state.snapshot().effects()).isEqualTo(EXISTING + COMMANDS);
            return JournalCodec.encode(state.snapshot());
        }
    }
}
