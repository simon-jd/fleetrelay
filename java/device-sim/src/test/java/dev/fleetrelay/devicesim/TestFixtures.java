package dev.fleetrelay.devicesim;

import com.google.protobuf.Struct;
import com.google.protobuf.Value;
import fleetrelay.v1.Relay;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;

/** Shared paths and builders for the device-sim tests. */
final class TestFixtures {

    /** {@code device} in fpgen-main.go.txt: {@code sim-<1>&}, U+2028, {@code x}. */
    static final String FIXTURE_DEVICE = "sim-<1>& x";

    private TestFixtures() {}

    /** {@code java/device-sim}: Maven's {@code basedir}, which is also the forked test JVM's working directory. */
    static Path moduleDir() {
        String basedir = System.getProperty("basedir");
        Path dir = basedir != null ? Path.of(basedir) : Path.of("").toAbsolutePath();
        return dir.toAbsolutePath().normalize();
    }

    /**
     * The repository root (go.mod, cmd/device-sim). {@code -Dfleetrelay.repo.root} overrides it, so a copied module
     * tree can still build the Go helpers from the real checkout.
     */
    static Path repoRoot() {
        String override = System.getProperty("fleetrelay.repo.root");
        Path root = override != null && !override.isEmpty()
                ? Path.of(override)
                : moduleDir().resolve("../..");
        root = root.toAbsolutePath().normalize();
        if (!Files.isRegularFile(root.resolve("go.mod")) || !Files.isRegularFile(root.resolve("cmd/device-sim/journal.go"))) {
            throw new IllegalStateException("repository root not found at " + root + " (set -Dfleetrelay.repo.root)");
        }
        return root;
    }

    static Path fixtureDir() {
        return moduleDir().resolve("src/test/resources/go-fixtures");
    }

    static Path fixture(String name) {
        return fixtureDir().resolve(name);
    }

    static byte[] fixtureBytes(String name) {
        try {
            return Files.readAllBytes(fixture(name));
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    /** One {@code commands.tsv} row: the base64 {@code proto.Marshal} sample and Go's fingerprint. */
    record TsvRow(Relay.Command command, String fingerprint, String line) {}

    static List<TsvRow> commandsTsv() {
        return readTsv(fixture("commands.tsv"));
    }

    static List<TsvRow> readTsv(Path file) {
        try {
            List<TsvRow> rows = new ArrayList<>();
            for (String line : Files.readAllLines(file, StandardCharsets.UTF_8)) {
                if (line.isEmpty()) {
                    continue;
                }
                String[] parts = line.split("\t", -1);
                if (parts.length != 2) {
                    throw new IllegalStateException("bad tsv row: " + line);
                }
                rows.add(new TsvRow(Relay.Command.parseFrom(Base64.getDecoder().decode(parts[0])), parts[1], line));
            }
            return rows;
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    /** {@code testCommand()} in journal_test.go: cmd-1, sequence 1, epoch 1, generation 1, expires in a minute. */
    static Relay.Command testCommand() {
        return Relay.Command.newBuilder()
                .setCommandId("cmd-1")
                .setIdempotencyKey("idem-1")
                .setCommandType("PAUSE_TASK")
                .setPayload(Struct.newBuilder().putFields("task", Value.newBuilder().setStringValue("synthetic").build()))
                .setDeviceSequence(1)
                .setLeaseEpoch(1)
                .setSessionGeneration(1)
                .setExpiresAt(Simulator.timestamp(Instant.now().plusSeconds(60)))
                .build();
    }

    /** A valid command for {@code id} at {@code sequence}/{@code epoch}, generation {@code generation}. */
    static Relay.Command command(String id, long sequence, long epoch, long generation) {
        return testCommand().toBuilder()
                .setCommandId(id)
                .setDeviceSequence(sequence)
                .setLeaseEpoch(epoch)
                .setSessionGeneration(generation)
                .build();
    }
}
