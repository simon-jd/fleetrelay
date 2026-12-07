package dev.fleetrelay.devicesim;

import com.google.protobuf.InvalidProtocolBufferException;
import dev.fleetrelay.benchmarks.Fixtures;
import dev.fleetrelay.benchmarks.Sanity;
import dev.fleetrelay.gateway.delivery.PayloadAccess;
import fleetrelay.v1.Relay;
import java.util.Base64;
import java.util.List;
import java.util.concurrent.TimeUnit;
import org.openjdk.jmh.annotations.Benchmark;
import org.openjdk.jmh.annotations.BenchmarkMode;
import org.openjdk.jmh.annotations.Fork;
import org.openjdk.jmh.annotations.Level;
import org.openjdk.jmh.annotations.Measurement;
import org.openjdk.jmh.annotations.Mode;
import org.openjdk.jmh.annotations.OutputTimeUnit;
import org.openjdk.jmh.annotations.Param;
import org.openjdk.jmh.annotations.Scope;
import org.openjdk.jmh.annotations.Setup;
import org.openjdk.jmh.annotations.State;
import org.openjdk.jmh.annotations.Warmup;

/**
 * The device simulator's command fingerprint, {@code CommandDigest.hex}: the deterministic encoding of the command
 * with {@code session_generation} left out, then SHA-256 as lowercase hex (journal.go {@code commandFingerprint}).
 * {@code CommandDigest} is package-private in the device-sim boot jar; this class is compiled in its package against
 * the class unpacked from that jar.
 *
 * <p>The measured command is the first row of {@code commands.tsv} with its payload replaced by the gateway's Struct
 * of one payload shape (the conversion the gateway applies before the device sees the command). Setup checks, once
 * per trial, that every {@code commands.tsv} row gives Go's fingerprint, and that the measured command's fingerprint
 * is 64 hex digits, does not change with {@code session_generation} and does change with the payload.
 */
@BenchmarkMode(Mode.AverageTime)
@OutputTimeUnit(TimeUnit.NANOSECONDS)
@Warmup(iterations = 5, time = 1)
@Measurement(iterations = 5, time = 1)
@Fork(3)
public class DigestBench {

    @State(Scope.Benchmark)
    public static class Input {

        @Param({"small", "typical", "64k", "nested", "unicode", "numbers"})
        public String shape;

        Relay.Command command;

        @Setup(Level.Trial)
        public void load() {
            List<String[]> rows = Fixtures.tsv("commands.tsv");
            Sanity.check(rows.size() == 5, "commands.tsv has " + rows.size() + " rows");
            Relay.Command first = null;
            for (String[] row : rows) {
                Sanity.check(row.length == 2, "commands.tsv row");
                Relay.Command c = parse(row[0]);
                Sanity.check(CommandDigest.hex(c).equals(row[1]), "CommandDigest differs from Go on " + c.getCommandId());
                if (first == null) {
                    first = c;
                }
            }
            command = first.toBuilder().setPayload(PayloadAccess.convert(Fixtures.payload(shape))).build();
            String hex = CommandDigest.hex(command);
            Sanity.check(hex.matches("[0-9a-f]{64}"), shape + ": fingerprint " + hex);
            Relay.Command rerouted = command.toBuilder()
                    .setSessionGeneration(command.getSessionGeneration() + 7).build();
            Sanity.check(CommandDigest.hex(rerouted).equals(hex), shape + ": fingerprint depends on the generation");
            Sanity.check(!CommandDigest.hex(command.toBuilder().clearPayload().build()).equals(hex),
                    shape + ": fingerprint ignores the payload");
        }

        private static Relay.Command parse(String base64) {
            try {
                return Relay.Command.parseFrom(Base64.getDecoder().decode(base64));
            } catch (InvalidProtocolBufferException e) {
                throw new IllegalStateException("commands.tsv row does not parse", e);
            }
        }
    }

    @Benchmark
    public String fingerprint(Input in) {
        return CommandDigest.hex(in.command);
    }
}
