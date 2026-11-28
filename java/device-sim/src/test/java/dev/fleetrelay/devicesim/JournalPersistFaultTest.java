package dev.fleetrelay.devicesim;

import static java.nio.file.attribute.PosixFilePermission.OWNER_READ;
import static java.nio.file.attribute.PosixFilePermission.OWNER_WRITE;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.runtime.Ctx;
import fleetrelay.v1.Relay;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermission;
import java.time.Clock;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.EnumSet;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.Arguments;
import org.junit.jupiter.params.provider.MethodSource;

/**
 * S4: a fault at each of the six persist steps, on a first persist and over an existing journal (design "Fail closed
 * (A8)", amendments A8 and A11).
 *
 * <p>{@link FaultingJournalDisk} does the real work on {@link NioJournalDisk} up to the fault and then throws. It never
 * deletes the temp file, so a temp that is gone afterwards was removed by the production {@link JournalPersist}
 * {@code finally}. After every fault the journal path holds the complete old bytes (or is still absent), or the complete
 * new bytes when the fault was the directory fsync after the rename; no temp is left; {@code failed} is set; the
 * in-memory snapshot is the pre-call one; every later execute, including an invalid command and a cached replay, fails
 * with {@value DeviceState#PERSIST_FAILED}; and a restart loads exactly what the file holds.
 */
@Timeout(value = 120, unit = TimeUnit.SECONDS)
class JournalPersistFaultTest {

    private static final String DEVICE = "sim-1";
    private static final long GENERATION = 1;
    private static final String TEMP_PREFIX = ".fleetrelay-journal-";
    private static final Set<PosixFilePermission> MODE_0600 = EnumSet.of(OWNER_READ, OWNER_WRITE);

    @TempDir
    Path tmp;

    /** The persist steps, in {@link JournalDisk} order. */
    enum Step {
        CREATE("create"),
        WRITE("write"),
        FORCE("force"),
        CLOSE("close"),
        MOVE("move"),
        FSYNC_DIR("fsyncDir");

        private final String label;

        Step(String label) {
            this.label = label;
        }

        @Override
        public String toString() {
            return label;
        }
    }

    /** What is on disk before the faulting execute. */
    enum Substrate {
        ABSENT("absent journal (first persist)"),
        EXISTING("existing journal (two earlier executions)");

        private final String label;

        Substrate(String label) {
            this.label = label;
        }

        @Override
        public String toString() {
            return label;
        }
    }

    /** The throwable injected at the step. */
    enum Kind {
        IO("IOException"),
        RUNTIME("RuntimeException"),
        ERROR("Error");

        private final String label;

        Kind(String label) {
            this.label = label;
        }

        Throwable make(Step step) {
            String message = "injected " + step + " fault";
            return switch (this) {
                case IO -> new IOException(message);
                case RUNTIME -> new IllegalStateException(message);
                case ERROR -> new InjectedError(message);
            };
        }

        @Override
        public String toString() {
            return label;
        }
    }

    /** A test-only {@link Error}: A8 says it is rethrown after {@code failed} is set. */
    static final class InjectedError extends Error {
        InjectedError(String message) {
            super(message);
        }
    }

    /** Every step as an {@code IOException} on both substrates, plus the {@code RuntimeException} at fsyncDir (A8). */
    static Stream<Arguments> faults() {
        List<Arguments> rows = new ArrayList<>();
        for (Substrate substrate : Substrate.values()) {
            for (Step step : Step.values()) {
                rows.add(Arguments.of(step, substrate, Kind.IO));
            }
            rows.add(Arguments.of(Step.FSYNC_DIR, substrate, Kind.RUNTIME));
        }
        return rows.stream();
    }

    /** An {@link Error} at every step on both substrates. */
    static Stream<Arguments> errors() {
        List<Arguments> rows = new ArrayList<>();
        for (Substrate substrate : Substrate.values()) {
            for (Step step : Step.values()) {
                rows.add(Arguments.of(step, substrate, Kind.ERROR));
            }
        }
        return rows.stream();
    }

    @ParameterizedTest(name = "[{index}] {0} fault ({2}) on {1}")
    @MethodSource("faults")
    void faultLeavesACompleteJournalNoTempAndFailsClosed(Step step, Substrate substrate, Kind kind) throws Exception {
        runFault(step, substrate, kind);
    }

    @ParameterizedTest(name = "[{index}] {0} fault ({2}) on {1}")
    @MethodSource("errors")
    void errorPropagatesOutOfExecuteAfterFailedIsSet(Step step, Substrate substrate, Kind kind) throws Exception {
        runFault(step, substrate, kind);
    }

    /** The harness itself: with no fault armed the faulting disk persists exactly like the production disk. */
    @Test
    void faultingDiskWithoutAFaultPersistsLikeTheProductionDisk() throws Exception {
        Path path = tmp.resolve("journal.json");
        FaultingJournalDisk disk = new FaultingJournalDisk();
        try (DeviceState state = open(path, disk)) {
            succeed(state, path, TestFixtures.command("cmd-1", 1, 1, GENERATION));
            succeed(state, path, TestFixtures.command("cmd-2", 2, 3, GENERATION));
            assertThat(disk.temps()).hasSize(2);
            assertThat(disk.modes()).containsExactly(MODE_0600, MODE_0600);
            for (Path temp : disk.temps()) {
                assertThat(temp.getParent()).isEqualTo(tmp);
                assertThat(temp.getFileName().toString()).startsWith(TEMP_PREFIX);
                assertThat(temp).doesNotExist();
            }
            assertNoTempEntries();
            assertThat(disk.calls()).containsExactly(
                    "create", "write", "force", "close", "move", "fsyncDir",
                    "create", "write", "force", "close", "move", "fsyncDir");
            Snapshot snapshot = state.snapshot();
            assertThat(snapshot.effects()).isEqualTo(2);
            assertThat(snapshot.lastSequence()).isEqualTo(2);
            assertThat(snapshot.leaseEpoch()).isEqualTo(3);
            state.close();
            try (DeviceState reopened = DeviceState.open(path.toString(), DEVICE)) {
                assertThat(reopened.snapshot()).isEqualTo(snapshot);
                assertThat(Files.readAllBytes(path)).isEqualTo(JournalCodec.encode(snapshot));
            }
        }
    }

    /**
     * {@code TestJournalPersistenceFailureRequiresRestart} through the production disk: a path under a missing
     * directory fails the persist, sets {@code failed}, leaves effects 0, and the state still refuses after the path is
     * restored.
     */
    @Test
    void missingDirectoryThroughTheProductionDiskSetsFailed() throws Exception {
        Path path = tmp.resolve("journal.json");
        try (DeviceState state = DeviceState.open(path.toString(), DEVICE, NioJournalDisk.INSTANCE,
                Clock.systemUTC(), DeviceState.waiter(() -> true))) {
            Path missing = tmp.resolve("missing").resolve("journal.json");
            state.setPath(missing);
            DeviceState.Execution first = state.execute(Ctx.background(), DEVICE, GENERATION,
                    TestFixtures.testCommand(), 0);
            assertThat(first.ack()).isNull();
            assertThat(first.fresh()).isFalse();
            assertThat(first.failure()).isInstanceOf(IOException.class);
            assertThat(first.failure().getMessage())
                    .contains(tmp.resolve("missing").resolve(TEMP_PREFIX).toString())
                    .endsWith(": no such file or directory");
            assertThat(state.failed()).isTrue();
            assertThat(state.snapshot()).isEqualTo(Snapshot.fresh(DEVICE));
            assertThat(state.snapshot().effects()).isZero();

            state.setPath(path);
            DeviceState.Execution again = state.execute(Ctx.background(), DEVICE, GENERATION,
                    TestFixtures.testCommand(), 0);
            assertPersistFailed(again);
            assertThat(state.failed()).isTrue();
            assertThat(state.snapshot().effects()).isZero();
            assertThat(path).doesNotExist();
            assertThat(tmp.resolve("missing")).doesNotExist();
            assertNoTempEntries();
        }
    }

    // The fault scenario shared by both parameterized tests.

    private void runFault(Step step, Substrate substrate, Kind kind) throws Exception {
        Path path = tmp.resolve("journal.json");
        FaultingJournalDisk disk = new FaultingJournalDisk();
        DeviceState state = open(path, disk);
        try {
            List<Relay.Command> cached = new ArrayList<>();
            if (substrate == Substrate.EXISTING) {
                cached.add(succeed(state, path, TestFixtures.command("cmd-1", 1, 1, GENERATION)));
                cached.add(succeed(state, path, TestFixtures.command("cmd-2", 2, 3, GENERATION)));
            }

            Snapshot before = state.snapshot();
            byte[] beforeBytes = Files.exists(path) ? Files.readAllBytes(path) : null;
            if (substrate == Substrate.ABSENT) {
                assertThat(beforeBytes).as("first persist: no journal yet").isNull();
                assertThat(before).isEqualTo(Snapshot.fresh(DEVICE));
            } else {
                assertThat(beforeBytes).isEqualTo(JournalCodec.encode(before));
                assertThat(before.effects()).isEqualTo(2);
            }
            assertThat(state.failed()).isFalse();

            long sequence = before.lastSequence() + 1;
            long epoch = before.leaseEpoch() + 1;
            Relay.Command command = TestFixtures.command("cmd-new", sequence, epoch, GENERATION);
            Snapshot next = expectedNext(before, command);
            byte[] nextBytes = JournalCodec.encode(next);

            int tempsBefore = disk.temps().size();
            int createsBefore = disk.count("create");
            Throwable injected = kind.make(step);
            disk.arm(step, injected);

            if (kind == Kind.ERROR) {
                assertThatThrownBy(() -> state.execute(Ctx.background(), DEVICE, GENERATION, command, 0))
                        .as("an Error is rethrown out of execute")
                        .isSameAs(injected);
            } else {
                DeviceState.Execution result = state.execute(Ctx.background(), DEVICE, GENERATION, command, 0);
                assertThat(result.ack()).as("no ACK for a persist failure").isNull();
                assertThat(result.fresh()).isFalse();
                assertThat(result.failure()).as("the persist throwable is the execute failure").isSameAs(injected);
            }
            assertThat(disk.fired()).as("the fault fired at the armed step").isEqualTo(step);

            assertWhatTheDiskSaw(disk, step, tempsBefore, nextBytes, path);

            // The journal path: complete old bytes (or absent), or complete new bytes after the rename.
            assertPathHolds(path, step == Step.FSYNC_DIR ? nextBytes : beforeBytes);
            assertNoTempEntries();

            // Fail closed: failed set, previous snapshot kept.
            assertThat(state.failed()).as("failed").isTrue();
            assertSameSnapshot(state.snapshot(), before);

            // Every later execute refuses, from another thread so a lock left held would time out here.
            Relay.Command later = TestFixtures.command("cmd-later", sequence + 5, epoch, GENERATION);
            assertPersistFailed(onOtherThread(
                    () -> state.execute(Ctx.background(), DEVICE, GENERATION, later, 0)));
            Relay.Command invalid = later.toBuilder().setCommandId("").build();
            assertPersistFailed(onOtherThread(
                    () -> state.execute(Ctx.background(), DEVICE, GENERATION, invalid, 0)));
            assertPersistFailed(onOtherThread(
                    () -> state.execute(Ctx.background(), DEVICE, GENERATION, command, 0)));
            for (Relay.Command replay : cached) {
                assertPersistFailed(onOtherThread(
                        () -> state.execute(Ctx.background(), DEVICE, GENERATION, replay, 0)));
            }
            assertThat(disk.count("create")).as("no persist attempted after the failure").isEqualTo(createsBefore + 1);
            assertThat(state.failed()).isTrue();
            assertSameSnapshot(state.snapshot(), before);
            assertPathHolds(path, step == Step.FSYNC_DIR ? nextBytes : beforeBytes);
            assertNoTempEntries();

            // Restart: close, reopen with the production disk, load what the file holds.
            state.close();
            Snapshot expectedOnDisk = step == Step.FSYNC_DIR ? next : before;
            try (DeviceState reopened = DeviceState.open(path.toString(), DEVICE)) {
                Snapshot loaded = reopened.snapshot();
                assertThat(loaded).isEqualTo(expectedOnDisk);
                if (Files.exists(path)) {
                    assertThat(JournalCodec.encode(loaded)).isEqualTo(Files.readAllBytes(path));
                } else {
                    assertThat(loaded).isEqualTo(Snapshot.fresh(DEVICE));
                }
                if (step == Step.FSYNC_DIR) {
                    assertThat(loaded.effects()).isEqualTo(before.effects() + 1);
                }
                assertThat(reopened.failed()).isFalse();

                // The restarted process serves again: the published command replays, an unpublished one runs.
                DeviceState.Execution retry = reopened.execute(Ctx.background(), DEVICE, GENERATION, command, 0);
                assertThat(retry.failure()).isNull();
                assertThat(retry.ack().getResult()).isEqualTo(Relay.AckResult.ACK_RESULT_SUCCEEDED);
                assertThat(retry.ack().getDetail()).isEqualTo(DeviceState.SUCCEEDED_DETAIL);
                assertThat(retry.fresh()).isEqualTo(step != Step.FSYNC_DIR);
                assertThat(reopened.snapshot()).isEqualTo(next);
                assertThat(Files.readAllBytes(path)).isEqualTo(nextBytes);
            }
            assertNoTempEntries();
        } finally {
            state.close();
        }
    }

    /** What the faulting disk observed at the fault: the real work done before it, and where it stopped. */
    private void assertWhatTheDiskSaw(FaultingJournalDisk disk, Step step, int tempsBefore, byte[] nextBytes,
                                      Path path) {
        if (step == Step.CREATE) {
            assertThat(disk.temps()).as("create faulted before creating anything").hasSize(tempsBefore);
            assertThat(disk.calls()).endsWith("create");
            return;
        }
        assertThat(disk.temps()).hasSize(tempsBefore + 1);
        Path temp = disk.temps().get(tempsBefore);
        assertThat(temp.getParent()).isEqualTo(tmp);
        assertThat(temp.getFileName().toString()).startsWith(TEMP_PREFIX);
        assertThat(disk.modes().get(tempsBefore)).as("temp mode right after create").isEqualTo(MODE_0600);
        assertThat(temp).as("temp removed by the production finally, or renamed").doesNotExist();
        assertThat(disk.written()).as("bytes handed to write").isEqualTo(nextBytes);

        switch (step) {
            case WRITE -> {
                assertThat(disk.tempAtFault()).as("a strict non-empty prefix reached the temp").isNotEmpty();
                assertThat(disk.tempAtFault().length).isLessThan(nextBytes.length);
                assertThat(disk.tempAtFault()).isEqualTo(Arrays.copyOf(nextBytes, disk.tempAtFault().length));
                assertThat(disk.calls()).endsWith("create", "write", "close");
            }
            case FORCE -> {
                assertThat(disk.tempAtFault()).as("full write before the fsync fault").isEqualTo(nextBytes);
                assertThat(disk.calls()).endsWith("create", "write", "force", "close");
            }
            case CLOSE -> {
                assertThat(disk.tempAtFault()).as("temp after the real close").isEqualTo(nextBytes);
                assertThat(disk.calls()).endsWith("create", "write", "force", "close");
            }
            case MOVE -> {
                assertThat(disk.tempAtFault()).as("temp at the move fault, not renamed").isEqualTo(nextBytes);
                assertThat(disk.calls()).endsWith("create", "write", "force", "close", "move");
            }
            case FSYNC_DIR -> {
                assertThat(disk.tempAtFault()).as("temp name already gone at fsyncDir").isNull();
                assertThat(disk.targetAtFault()).as("rename published the new bytes").isEqualTo(nextBytes);
                assertThat(disk.movedTo()).isEqualTo(path);
                assertThat(disk.calls()).endsWith("create", "write", "force", "close", "move", "fsyncDir");
            }
            default -> throw new AssertionError(step);
        }
    }

    private static Snapshot expectedNext(Snapshot before, Relay.Command command) {
        Map<String, CachedResult> executed = new HashMap<>(before.executed());
        executed.put(command.getCommandId(), new CachedResult(Relay.AckResult.ACK_RESULT_SUCCEEDED_VALUE,
                DeviceState.SUCCEEDED_DETAIL, CommandDigest.hex(command), command.getDeviceSequence(),
                command.getLeaseEpoch()));
        return new Snapshot(1, DEVICE, command.getDeviceSequence(), command.getLeaseEpoch(), before.effects() + 1,
                executed);
    }

    private static DeviceState open(Path path, JournalDisk disk) throws DeviceState.JournalException {
        return DeviceState.open(path.toString(), DEVICE, disk, Clock.systemUTC(), DeviceState.waiter(() -> true));
    }

    /** One successful execution that persists through the (unarmed) faulting disk. */
    private static Relay.Command succeed(DeviceState state, Path path, Relay.Command command) throws IOException {
        DeviceState.Execution result = state.execute(Ctx.background(), DEVICE, GENERATION, command, 0);
        assertThat(result.failure()).isNull();
        assertThat(result.fresh()).isTrue();
        assertThat(result.ack().getResult()).isEqualTo(Relay.AckResult.ACK_RESULT_SUCCEEDED);
        assertThat(result.ack().getDetail()).isEqualTo(DeviceState.SUCCEEDED_DETAIL);
        assertThat(state.failed()).isFalse();
        assertThat(Files.readAllBytes(path)).isEqualTo(JournalCodec.encode(state.snapshot()));
        return command;
    }

    private static void assertPersistFailed(DeviceState.Execution result) {
        assertThat(result.ack()).as("no ACK").isNull();
        assertThat(result.fresh()).isFalse();
        assertThat(result.failure()).isNotNull();
        assertThat(result.failure().getMessage()).isEqualTo("journal persistence failed; restart required");
    }

    private static void assertSameSnapshot(Snapshot actual, Snapshot expected) {
        assertThat(actual.lastSequence()).as("last_sequence").isEqualTo(expected.lastSequence());
        assertThat(actual.leaseEpoch()).as("lease_epoch").isEqualTo(expected.leaseEpoch());
        assertThat(actual.effects()).as("simulated_effects").isEqualTo(expected.effects());
        assertThat(actual.executed()).as("executed").isEqualTo(expected.executed());
        assertThat(actual).isEqualTo(expected);
    }

    private static void assertPathHolds(Path path, byte[] expected) throws IOException {
        if (expected == null) {
            assertThat(path).as("journal still absent").doesNotExist();
        } else {
            assertThat(Files.readAllBytes(path)).as("journal bytes").isEqualTo(expected);
        }
    }

    private void assertNoTempEntries() throws IOException {
        try (Stream<Path> entries = Files.list(tmp)) {
            assertThat(entries.map(p -> p.getFileName().toString()).filter(n -> n.startsWith(TEMP_PREFIX)))
                    .as("no %s* entry in %s", TEMP_PREFIX, tmp)
                    .isEmpty();
        }
    }

    private static <T> T onOtherThread(Callable<T> task) throws Exception {
        FutureTask<T> future = new FutureTask<>(task);
        Thread thread = new Thread(future, "s4-follow-up");
        thread.setDaemon(true);
        thread.start();
        return future.get(10, TimeUnit.SECONDS);
    }

    /**
     * Delegates every step to {@link NioJournalDisk#INSTANCE}; when armed, does the real work up to the armed step and
     * then throws the armed throwable once. It never deletes the temp file.
     */
    static final class FaultingJournalDisk implements JournalDisk {

        private final JournalDisk real = NioJournalDisk.INSTANCE;
        private final List<String> calls = new ArrayList<>();
        private final List<Path> temps = new ArrayList<>();
        private final List<Set<PosixFilePermission>> modes = new ArrayList<>();
        private Step armed;
        private Throwable throwable;
        private Step fired;
        private byte[] written;
        private byte[] tempAtFault;
        private byte[] targetAtFault;
        private Path movedTo;

        synchronized void arm(Step step, Throwable t) {
            this.armed = step;
            this.throwable = t;
        }

        @Override
        public synchronized Temp create(Path dir) throws IOException {
            calls.add("create");
            if (armed == Step.CREATE) {
                fire(null);
            }
            Temp temp = real.create(dir);
            temps.add(temp.path());
            modes.add(Files.getPosixFilePermissions(temp.path()));
            return temp;
        }

        @Override
        public synchronized void write(Temp temp, byte[] data) throws IOException {
            calls.add("write");
            written = data.clone();
            if (armed == Step.WRITE) {
                // A torn write: a strict, non-empty prefix really lands in the temp through the creating fd.
                real.write(temp, Arrays.copyOf(data, data.length / 2));
                fire(temp.path());
            }
            real.write(temp, data);
        }

        @Override
        public synchronized void force(Temp temp) throws IOException {
            calls.add("force");
            if (armed == Step.FORCE) {
                fire(temp.path());
            }
            real.force(temp);
        }

        @Override
        public synchronized void close(Temp temp) throws IOException {
            calls.add("close");
            real.close(temp);
            if (armed == Step.CLOSE) {
                fire(temp.path());
            }
        }

        @Override
        public synchronized void move(Temp temp, Path target) throws IOException {
            calls.add("move");
            if (armed == Step.MOVE) {
                fire(temp.path());
            }
            real.move(temp, target);
            movedTo = target;
        }

        @Override
        public synchronized void fsyncDir(Path dir) throws IOException {
            calls.add("fsyncDir");
            if (armed == Step.FSYNC_DIR) {
                // The rename has happened; the directory sync fails without syncing.
                Path temp = temps.get(temps.size() - 1);
                targetAtFault = movedTo != null && Files.exists(movedTo) ? Files.readAllBytes(movedTo) : null;
                fire(temp);
            }
            real.fsyncDir(dir);
        }

        /** Records the temp contents (null when the name is gone), disarms, and throws the armed throwable. */
        private void fire(Path temp) throws IOException {
            tempAtFault = temp != null && Files.exists(temp) ? Files.readAllBytes(temp) : null;
            fired = armed;
            armed = null;
            Throwable t = throwable;
            throwable = null;
            if (t instanceof IOException e) {
                throw e;
            }
            if (t instanceof RuntimeException e) {
                throw e;
            }
            if (t instanceof Error e) {
                throw e;
            }
            throw new AssertionError("unexpected injected throwable", t);
        }

        synchronized List<String> calls() {
            return List.copyOf(calls);
        }

        synchronized int count(String step) {
            return (int) calls.stream().filter(step::equals).count();
        }

        synchronized List<Path> temps() {
            return List.copyOf(temps);
        }

        synchronized List<Set<PosixFilePermission>> modes() {
            return List.copyOf(modes);
        }

        synchronized Step fired() {
            return fired;
        }

        synchronized byte[] written() {
            return written;
        }

        synchronized byte[] tempAtFault() {
            return tempAtFault;
        }

        synchronized byte[] targetAtFault() {
            return targetAtFault;
        }

        synchronized Path movedTo() {
            return movedTo;
        }
    }
}
