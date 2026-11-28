package dev.fleetrelay.devicesim;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.runtime.CanceledException;
import dev.fleetrelay.runtime.Ctx;
import fleetrelay.v1.Relay;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;

/**
 * S1: the five tests of {@code cmd/device-sim/journal_test.go}, one method each, named after the Go test. Each asserts
 * at least what Go asserts, plus the exact texts the design pins (owner lock, refusal prefix, persist failure).
 */
@Timeout(value = 30, unit = TimeUnit.SECONDS)
class JournalTest {

    private static final String DEVICE = "sim-1";
    private static final String ALREADY_OWNED = "journal already owned: resource temporarily unavailable";
    private static final String REFUSING = "invalid journal; refusing execution: ";

    @TempDir
    Path tmp;

    /** TestJournalReplayAfterReopenAndFingerprintConflict. */
    @Test
    void replayAfterReopenAndFingerprintConflict() throws Exception {
        String path = tmp.resolve("journal.json").toString();
        Relay.Command c = TestFixtures.testCommand();

        DeviceState s = DeviceState.open(path, DEVICE);
        try {
            DeviceState.Execution first = s.execute(Ctx.background(), DEVICE, 1, c, 0);
            assertThat(first.failure()).isNull();
            assertThat(first.fresh()).isTrue();
            assertSucceeded(first.ack(), c, 1);
            assertThat(s.snapshot().effects()).isEqualTo(1);
        } finally {
            s.close();
        }

        s = DeviceState.open(path, DEVICE);
        try {
            assertThat(s.snapshot().effects()).as("effects after reopen").isEqualTo(1);
            Relay.Command gen2 = c.toBuilder().setSessionGeneration(2).build();
            DeviceState.Execution replay = s.execute(Ctx.background(), DEVICE, 2, gen2, 0);
            assertThat(replay.failure()).isNull();
            assertThat(replay.fresh()).as("restart replay is not fresh").isFalse();
            assertSucceeded(replay.ack(), gen2, 2);
            assertThat(s.snapshot().effects()).as("restart replay retains the original effect").isEqualTo(1);

            Relay.Command changed = gen2.toBuilder().setCommandType("RETURN_HOME").build();
            DeviceState.Execution conflict = s.execute(Ctx.background(), DEVICE, 2, changed, 0);
            assertThat(conflict.failure()).isNull();
            assertThat(conflict.fresh()).isFalse();
            assertThat(conflict.ack().getResult()).isEqualTo(Relay.AckResult.ACK_RESULT_REJECTED);
            assertThat(conflict.ack().getDetail()).isEqualTo("command_fingerprint_conflict");
            assertThat(conflict.ack().getCommandId()).isEqualTo("cmd-1");
            assertThat(s.snapshot().effects()).as("same id with changed content was accepted").isEqualTo(1);
        } finally {
            s.close();
        }
        assertThat(journalText(Path.of(path))).contains("\"simulated_effects\":1,");
    }

    /** TestJournalRejectsCorruptionWrongDeviceAndConcurrentOwner. */
    @Test
    void rejectsCorruptionWrongDeviceAndConcurrentOwner() throws Exception {
        Path journal = tmp.resolve("journal.json");
        String path = journal.toString();
        DeviceState s = DeviceState.open(path, DEVICE);
        try {
            assertThatThrownBy(() -> DeviceState.open(path, DEVICE))
                    .as("second owner accepted")
                    .isInstanceOf(DeviceState.JournalException.class)
                    .hasMessage(ALREADY_OWNED);
            // The refused second open closed only its own descriptor: the first owner still holds the flock.
            assertThatThrownBy(() -> DeviceState.open(path, DEVICE))
                    .isInstanceOf(DeviceState.JournalException.class)
                    .hasMessage(ALREADY_OWNED);
            DeviceState.Execution e = s.execute(Ctx.background(), DEVICE, 1, TestFixtures.testCommand(), 0);
            assertThat(e.failure()).isNull();
            assertThat(e.fresh()).isTrue();
            assertSucceeded(e.ack(), TestFixtures.testCommand(), 1);
        } finally {
            s.close();
        }
        byte[] good = Files.readAllBytes(journal);

        assertThatThrownBy(() -> DeviceState.open(path, "sim-2"))
                .as("wrong device accepted existing journal")
                .isInstanceOf(DeviceState.JournalException.class)
                .hasMessage(REFUSING + "journal header/count mismatch");
        // The refusal released the owner lock: the right device opens the same file.
        DeviceState again = DeviceState.open(path, DEVICE);
        try {
            assertThat(again.snapshot().effects()).isEqualTo(1);
        } finally {
            again.close();
        }
        assertThat(Files.readAllBytes(journal)).isEqualTo(good);

        byte[] truncated = "{\"version\":1,\"executed\":".getBytes(StandardCharsets.UTF_8);
        Files.write(journal, truncated);
        for (int attempt = 0; attempt < 2; attempt++) {
            // Twice: a leaked lock fd would turn the second refusal into "journal already owned".
            assertThatThrownBy(() -> DeviceState.open(path, DEVICE))
                    .as("corrupt journal silently reset")
                    .isInstanceOf(DeviceState.JournalException.class)
                    .hasMessageStartingWith(REFUSING);
        }
        assertThat(Files.readAllBytes(journal)).as("a refused journal is not rewritten").isEqualTo(truncated);
    }

    /** TestJournalPersistenceFailureRequiresRestart. */
    @Test
    void persistenceFailureRequiresRestart() throws Exception {
        Path good = tmp.resolve("journal.json");
        DeviceState s = DeviceState.open(good.toString(), DEVICE);
        try {
            // Point the write path at a missing directory, leaving the owned lock open.
            s.setPath(tmp.resolve("missing").resolve("journal.json"));
            DeviceState.Execution first = s.execute(Ctx.background(), DEVICE, 1, TestFixtures.testCommand(), 0);
            assertThat(first.ack()).as("failed disk write acknowledged").isNull();
            assertThat(first.fresh()).isFalse();
            assertThat(first.failure()).isNotNull();
            assertThat(first.failure().getMessage()).contains("no such file or directory");
            assertThat(s.failed()).as("failed write must set failed").isTrue();
            assertThat(s.snapshot().effects()).as("failed write mutated execution state").isZero();
            assertThat(s.snapshot().executed()).isEmpty();
            assertThat(s.snapshot().lastSequence()).isZero();
            assertThat(s.snapshot().leaseEpoch()).isZero();

            s.setPath(good);
            DeviceState.Execution second = s.execute(Ctx.background(), DEVICE, 1, TestFixtures.testCommand(), 0);
            assertThat(second.ack()).as("continued after ambiguous persistence failure").isNull();
            assertThat(second.fresh()).isFalse();
            assertThat(second.failure()).hasMessage(DeviceState.PERSIST_FAILED);
            assertThat(s.failed()).isTrue();
            assertThat(s.snapshot().effects()).isZero();

            // The failed check comes before validation: even an invalid command gets no ACK.
            Relay.Command invalid = TestFixtures.testCommand().toBuilder().setCommandId("").build();
            DeviceState.Execution third = s.execute(Ctx.background(), DEVICE, 1, invalid, 0);
            assertThat(third.ack()).isNull();
            assertThat(third.failure()).hasMessage(DeviceState.PERSIST_FAILED);
        } finally {
            s.close();
        }
        assertThat(good).as("nothing was published").doesNotExist();
        assertThat(tempEntries(tmp)).isEmpty();
    }

    /** TestJournalConcurrentDuplicateHasOneSimulatedEffect. */
    @Test
    void concurrentDuplicateHasOneSimulatedEffect() throws Exception {
        Path journal = tmp.resolve("journal.json");
        DeviceState s = DeviceState.open(journal.toString(), DEVICE);
        Relay.Command c = TestFixtures.testCommand();
        int threads = 16;
        ExecutorService pool = Executors.newFixedThreadPool(threads);
        try {
            CountDownLatch start = new CountDownLatch(1);
            List<Future<DeviceState.Execution>> futures = new ArrayList<>();
            for (int i = 0; i < threads; i++) {
                futures.add(pool.submit(() -> {
                    start.await();
                    return s.execute(Ctx.background(), DEVICE, 1, c, 0);
                }));
            }
            start.countDown();
            int fresh = 0;
            for (Future<DeviceState.Execution> f : futures) {
                DeviceState.Execution e = f.get(20, TimeUnit.SECONDS);
                assertThat(e.failure()).as("duplicate failed").isNull();
                assertSucceeded(e.ack(), c, 1);
                if (e.fresh()) {
                    fresh++;
                }
            }
            assertThat(fresh).as("concurrent duplicate executed twice").isEqualTo(1);
            assertThat(s.snapshot().effects()).isEqualTo(1);
            assertThat(s.snapshot().executed()).containsOnlyKeys("cmd-1");
            assertThat(s.failed()).isFalse();
        } finally {
            pool.shutdownNow();
            assertThat(pool.awaitTermination(10, TimeUnit.SECONDS)).isTrue();
            s.close();
        }
        assertThat(journalText(journal)).contains("\"simulated_effects\":1,");
    }

    /** TestJournalCancellationAndFences. {@code newDeviceState()} is {@link DeviceState#memory(String)}. */
    @Test
    void cancellationAndFences() {
        DeviceState s = DeviceState.memory(DEVICE);
        Relay.Command c = TestFixtures.testCommand();
        Ctx ctx = Ctx.background().withCancel();
        ctx.cancel();

        long started = System.nanoTime();
        DeviceState.Execution cancelled = s.execute(ctx, DEVICE, 1, c, Duration.ofSeconds(1).toNanos());
        long elapsed = System.nanoTime() - started;
        assertThat(cancelled.ack()).as("cancelled execution succeeded").isNull();
        assertThat(cancelled.fresh()).isFalse();
        assertThat(cancelled.failure()).isInstanceOf(CanceledException.class).hasMessage("context canceled");
        assertThat(Duration.ofNanos(elapsed)).as("a done ctx wins over a pending timer").isLessThan(Duration.ofSeconds(1));
        assertThat(s.snapshot().effects()).as("cancelled command changed effect count").isZero();
        assertThat(s.snapshot().executed()).isEmpty();
        assertThat(s.failed()).isFalse();

        DeviceState.Execution ok = s.execute(Ctx.background(), DEVICE, 1, c, 0);
        assertThat(ok.failure()).isNull();
        assertThat(ok.fresh()).isTrue();
        assertSucceeded(ok.ack(), c, 1);
        assertThat(s.snapshot().effects()).isEqualTo(1);

        Relay.Command stale = c.toBuilder().setCommandId("cmd-2").build();
        DeviceState.Execution fence = s.execute(Ctx.background(), DEVICE, 1, stale, 0);
        assertThat(fence.failure()).isNull();
        assertThat(fence.fresh()).isFalse();
        assertThat(fence.ack().getResult()).as("sequence fence bypassed").isEqualTo(Relay.AckResult.ACK_RESULT_REJECTED);
        assertThat(fence.ack().getDetail()).isEqualTo("stale_sequence");
        assertThat(fence.ack().getCommandId()).isEqualTo("cmd-2");

        Relay.Command oldSession = c.toBuilder().setSessionGeneration(0).build();
        DeviceState.Execution session = s.execute(Ctx.background(), DEVICE, 1, oldSession, 0);
        assertThat(session.failure()).isNull();
        assertThat(session.fresh()).isFalse();
        assertThat(session.ack().getResult()).as("cached result bypassed session fence")
                .isEqualTo(Relay.AckResult.ACK_RESULT_REJECTED);
        assertThat(session.ack().getDetail()).isEqualTo("stale_session");
        assertThat(session.ack().getSessionGeneration()).isEqualTo(1);
        assertThat(s.snapshot().effects()).isEqualTo(1);
    }

    private static void assertSucceeded(Relay.CommandAck ack, Relay.Command c, long generation) {
        assertThat(ack).isNotNull();
        assertThat(ack.getResult()).isEqualTo(Relay.AckResult.ACK_RESULT_SUCCEEDED);
        assertThat(ack.getDetail()).isEqualTo(DeviceState.SUCCEEDED_DETAIL);
        assertThat(ack.getCommandId()).isEqualTo(c.getCommandId());
        assertThat(ack.getDeviceId()).isEqualTo(DEVICE);
        assertThat(ack.getSessionGeneration()).isEqualTo(generation);
        assertThat(ack.getLeaseEpoch()).isEqualTo(c.getLeaseEpoch());
        assertThat(ack.getDeviceSequence()).isEqualTo(c.getDeviceSequence());
    }

    private static String journalText(Path journal) throws IOException {
        return Files.readString(journal, StandardCharsets.UTF_8);
    }

    private static List<String> tempEntries(Path dir) throws IOException {
        try (Stream<Path> entries = Files.walk(dir)) {
            return entries.map(p -> p.getFileName().toString())
                    .filter(n -> n.startsWith(NioJournalDisk.TEMP_PREFIX))
                    .toList();
        }
    }
}
