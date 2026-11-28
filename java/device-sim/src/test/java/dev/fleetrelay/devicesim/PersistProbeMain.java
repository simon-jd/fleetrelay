package dev.fleetrelay.devicesim;

import com.google.protobuf.Struct;
import com.google.protobuf.Timestamp;
import com.google.protobuf.Value;
import dev.fleetrelay.runtime.Ctx;
import fleetrelay.v1.Relay;

/**
 * Test-only child process for {@code JournalSyscallOrderIT}: one production persist, nothing else.
 *
 * <p>Usage: {@code PersistProbeMain <journal-path> <device> [<command-id> <sequence> <lease-epoch>]}. Opens
 * {@link DeviceState} at the path for the device (owner lock, load), executes one valid command at generation
 * {@link #GENERATION} with delay 0 on the production disk, prints the length of the persisted snapshot bytes
 * ({@code JournalCodec.encode} of the installed snapshot) as one decimal line on stdout, closes the state and exits 0.
 * Defaults: id {@code probe-1}, sequence 1, epoch 1.
 *
 * <p>Exit codes: 0 success; 1 open failed; 2 the execute failed, was not fresh, or was not {@code SUCCEEDED};
 * 3 bad arguments; 4 any other throwable.
 */
public final class PersistProbeMain {

    /** The session generation of the probe command and of the execute call. */
    static final long GENERATION = 1;

    /** 2100-01-01T00:00:00Z: far enough ahead that the command never expires, fixed so its fingerprint is known. */
    static final long EXPIRES_SECONDS = 4_102_444_800L;

    private PersistProbeMain() {}

    /** The command the probe executes. Deterministic, so the test can compute the expected snapshot bytes. */
    static Relay.Command command(String id, long sequence, long epoch) {
        return Relay.Command.newBuilder()
                .setCommandId(id)
                .setIdempotencyKey("idem-" + id)
                .setCommandType("START_TASK")
                .setPayload(Struct.newBuilder()
                        .putFields("task", Value.newBuilder().setStringValue("probe <&> task").build())
                        .putFields("zone", Value.newBuilder().setNumberValue(3).build()))
                .setDeviceSequence(sequence)
                .setLeaseEpoch(epoch)
                .setSessionGeneration(GENERATION)
                .setExpiresAt(Timestamp.newBuilder().setSeconds(EXPIRES_SECONDS))
                .build();
    }

    public static void main(String[] args) {
        int code;
        try {
            code = run(args);
        } catch (Throwable t) {
            System.err.println("persist probe: unexpected " + t);
            t.printStackTrace(System.err);
            code = 4;
        }
        System.out.flush();
        System.err.flush();
        System.exit(code);
    }

    private static int run(String[] args) {
        if (args.length != 2 && args.length != 5) {
            System.err.println(
                    "usage: PersistProbeMain <journal-path> <device> [<command-id> <sequence> <lease-epoch>]");
            return 3;
        }
        String path = args[0];
        String device = args[1];
        String id = args.length == 5 ? args[2] : "probe-1";
        long sequence;
        long epoch;
        try {
            sequence = args.length == 5 ? Long.parseUnsignedLong(args[3]) : 1;
            epoch = args.length == 5 ? Long.parseUnsignedLong(args[4]) : 1;
        } catch (NumberFormatException e) {
            System.err.println("persist probe: bad number: " + e.getMessage());
            return 3;
        }
        if (path.isEmpty()) {
            System.err.println("persist probe: the journal path must not be empty");
            return 3;
        }
        DeviceState state;
        try {
            state = DeviceState.open(path, device);
        } catch (DeviceState.JournalException e) {
            System.err.println("persist probe: open execution journal: " + e.getMessage());
            return 1;
        }
        try {
            DeviceState.Execution r = state.execute(Ctx.background(), device, GENERATION,
                    command(id, sequence, epoch), 0);
            if (r.failure() != null) {
                System.err.println("persist probe: execute failed: " + r.failure());
                return 2;
            }
            if (!r.fresh() || r.ack() == null || r.ack().getResult() != Relay.AckResult.ACK_RESULT_SUCCEEDED) {
                System.err.println("persist probe: not a fresh success: fresh=" + r.fresh() + " ack=" + r.ack());
                return 2;
            }
            byte[] persisted = JournalCodec.encode(state.snapshot());
            System.out.println(persisted.length);
            return 0;
        } finally {
            state.close();
        }
    }
}
