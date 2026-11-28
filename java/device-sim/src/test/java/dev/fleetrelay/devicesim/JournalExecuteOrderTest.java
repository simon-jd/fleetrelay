package dev.fleetrelay.devicesim;

import static org.assertj.core.api.Assertions.assertThat;

import com.google.protobuf.Struct;
import com.google.protobuf.Timestamp;
import com.google.protobuf.Value;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.runtime.CanceledException;
import dev.fleetrelay.runtime.Ctx;
import fleetrelay.v1.Relay;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.Set;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.stream.LongStream;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.MethodSource;
import org.junit.jupiter.params.provider.ValueSource;

/**
 * S6: every branch of {@code execute} in Go's order (design "Execute order", amendment A7), each on its own prepared
 * journal, plus the capacity edge, cancel during the delay, the forced {@code select} tie, and the concurrency runs for
 * distinct ids and for one duplicate id behind a barrier with a positive delay.
 *
 * <p>Expiry uses a fixed {@link Clock} passed through {@link DeviceState#open}. Every {@code execute} passes
 * {@link #DEVICE_ARG}, which differs from the journal's device, so the ACK shell is shown to copy the argument.
 */
@Timeout(value = 30, unit = TimeUnit.SECONDS)
class JournalExecuteOrderTest {

    private static final String DEVICE = "dev-1";
    private static final String DEVICE_ARG = "ack-device-<&>";
    private static final Instant NOW = Instant.parse("2031-05-06T07:08:09.123456789Z");
    private static final Clock CLOCK = Clock.fixed(NOW, ZoneOffset.UTC);
    private static final Timestamp LIVE = ts(NOW.plusSeconds(60));
    private static final Timestamp PAST = ts(NOW.minusSeconds(1));
    /** Passed to the recording waiter, which never sleeps. */
    private static final long DELAY = 7_000_000L;
    /** 2^63 as an unsigned bit pattern. */
    private static final long TWO_63 = Long.MIN_VALUE;
    private static final long MIN_SECONDS = -62_135_596_800L;
    private static final long MAX_SECONDS = 253_402_300_799L;
    private static final String CUSTOM_DETAIL = "replayed detail from the journal";

    // Base journal: "old" and "past" sit below the header fences, "new" is the highest entry.
    private static final Relay.Command OLD = cmd("old", 2, 1, 1);
    private static final Relay.Command PAST_CMD = cmd("past", 3, 2, 1).toBuilder().setExpiresAt(PAST).build();
    private static final Relay.Command NEW = cmd("new", 10, 4, 1);
    // Unsigned journal: one entry at sequence 2^63+5 and epoch 2^63.
    private static final Relay.Command BIG = cmd("big", TWO_63 + 5, TWO_63, 1);

    @TempDir
    Path tmp;

    // ---------------------------------------------------------------- table

    sealed interface Outcome permits Rejected, Replayed, Fresh {}

    record Rejected(String detail) implements Outcome {}

    record Replayed(String detail) implements Outcome {}

    record Fresh() implements Outcome {}

    record Row(String name, Snapshot prepared, Relay.Command command, long generation, Outcome outcome) {
        @Override
        public String toString() {
            return name;
        }
    }

    static Stream<Row> rows() {
        Snapshot base = snapshot(entry(OLD, CUSTOM_DETAIL), entry(PAST_CMD, DeviceState.SUCCEEDED_DETAIL),
                entry(NEW, DeviceState.SUCCEEDED_DETAIL));
        Snapshot big = snapshot(entry(BIG, DeviceState.SUCCEEDED_DETAIL));
        Snapshot empty = Snapshot.fresh(DEVICE);
        Relay.Command next = cmd("n", 11, 4, 1);
        return Stream.of(
                // 2. invalid_command, before everything that follows.
                row("invalid: empty id", base, cmd("", 11, 4, 1), 1, reject("invalid_command")),
                row("invalid: sequence 0", base, cmd("n", 0, 4, 1), 1, reject("invalid_command")),
                row("invalid: epoch 0", base, cmd("n", 11, 0, 1), 1, reject("invalid_command")),
                row("invalid: absent expires_at", base, next.toBuilder().clearExpiresAt().build(), 1,
                        reject("invalid_command")),
                row("invalid: nanos 1000000000", base, expiring(next, NOW.getEpochSecond() + 60, 1_000_000_000), 1,
                        reject("invalid_command")),
                row("invalid: nanos -1", base, expiring(next, NOW.getEpochSecond() + 60, -1), 1,
                        reject("invalid_command")),
                row("invalid: seconds before 0001-01-01", base, expiring(next, MIN_SECONDS - 1, 0), 1,
                        reject("invalid_command")),
                row("invalid: seconds after 9999-12-31T23:59:59", base, expiring(next, MAX_SECONDS + 1, 0), 1,
                        reject("invalid_command")),
                row("invalid: seconds Long.MAX_VALUE", base, expiring(next, Long.MAX_VALUE, 0), 1,
                        reject("invalid_command")),
                row("invalid before stale_session", base, cmd("", 11, 4, 2), 1, reject("invalid_command")),
                row("invalid before the cache", base, OLD.toBuilder().clearExpiresAt().build(), 1,
                        reject("invalid_command")),
                row("valid: last valid timestamp is not expired", base, expiring(next, MAX_SECONDS, 999_999_999), 1,
                        fresh()),
                row("valid: first valid timestamp is expired", base, expiring(next, MIN_SECONDS, 0), 1,
                        reject("expired")),
                // 3. stale_session, before the cache.
                row("stale_session: new id", base, cmd("n", 11, 4, 2), 1, reject("stale_session")),
                row("stale_session: cached id, session_generation 0", base,
                        NEW.toBuilder().setSessionGeneration(0).build(), 1, reject("stale_session")),
                row("stale_session: cached id at another generation", base, NEW, 2, reject("stale_session")),
                row("stale_session before fingerprint conflict", base,
                        NEW.toBuilder().setCommandType("RETURN_HOME").setSessionGeneration(0).build(), 1,
                        reject("stale_session")),
                // 5. cache: conflict, before lease and sequence.
                row("conflict: changed command_type", base, NEW.toBuilder().setCommandType("RETURN_HOME").build(), 1,
                        reject("command_fingerprint_conflict")),
                row("conflict: changed payload", base, NEW.toBuilder().setPayload(Struct.newBuilder()
                        .putFields("task", Value.newBuilder().setStringValue("other").build())).build(), 1,
                        reject("command_fingerprint_conflict")),
                row("conflict: changed expires_at", base,
                        OLD.toBuilder().setExpiresAt(ts(NOW.plusSeconds(61))).build(), 1,
                        reject("command_fingerprint_conflict")),
                row("conflict before stale_lease and stale_sequence", base,
                        OLD.toBuilder().setIdempotencyKey("idem-other").build(), 1,
                        reject("command_fingerprint_conflict")),
                // 5. cache: replay, bypassing lease, sequence and expiry, with the cached detail.
                row("replay: lower epoch and lower sequence", base, OLD, 1, new Replayed(CUSTOM_DETAIL)),
                row("replay: new session generation", base, OLD.toBuilder().setSessionGeneration(9).build(), 9,
                        new Replayed(CUSTOM_DETAIL)),
                row("replay: expired command", base, PAST_CMD, 1, new Replayed(DeviceState.SUCCEEDED_DETAIL)),
                row("replay: highest entry", base, NEW, 1, new Replayed(DeviceState.SUCCEEDED_DETAIL)),
                // 6. stale_lease.
                row("stale_lease: lower epoch", base, cmd("n", 11, 3, 1), 1, reject("stale_lease")),
                row("stale_lease before stale_sequence", base, cmd("n", 5, 3, 1), 1, reject("stale_lease")),
                row("stale_lease before expired", base, cmd("n", 11, 3, 1).toBuilder().setExpiresAt(PAST).build(), 1,
                        reject("stale_lease")),
                // 7. stale_sequence.
                row("stale_sequence: equal", base, cmd("n", 10, 4, 1), 1, reject("stale_sequence")),
                row("stale_sequence: lower", base, cmd("n", 9, 4, 1), 1, reject("stale_sequence")),
                row("stale_sequence: higher epoch does not lift it", base, cmd("n", 10, 5, 1), 1,
                        reject("stale_sequence")),
                row("stale_sequence before expired", base, cmd("n", 10, 4, 1).toBuilder().setExpiresAt(PAST).build(),
                        1, reject("stale_sequence")),
                // 8. expired against the fixed clock.
                row("expired: expires_at == clock", base, next.toBuilder().setExpiresAt(ts(NOW)).build(), 1,
                        reject("expired")),
                row("expired: before clock", base, next.toBuilder().setExpiresAt(PAST).build(), 1, reject("expired")),
                row("fresh: expires_at == clock + 1 ns", base, next.toBuilder().setExpiresAt(ts(NOW.plusNanos(1)))
                        .build(), 1, fresh()),
                // 10. success.
                row("fresh: equal epoch, next sequence", base, next, 1, fresh()),
                row("fresh: higher epoch raises the fence", base, cmd("n", 11, 5, 1), 1, fresh()),
                row("fresh: sequence gap", base, cmd("n", 1000, 4, 1), 1, fresh()),
                row("fresh: generation 2^64-1", base, cmd("n", 11, 4, -1L), -1L, fresh()),
                row("fresh: first command on an empty journal", empty, cmd("n", 1, 1, 1), 1, fresh()),
                // Unsigned comparisons.
                row("unsigned: sequence and epoch 2^63 above a low fence", base, cmd("n", TWO_63, TWO_63, 1), 1,
                        fresh()),
                row("unsigned: sequence 5 below 2^63+5", big, cmd("n", 5, TWO_63, 1), 1, reject("stale_sequence")),
                row("unsigned: sequence 2^63+5 equal", big, cmd("n", TWO_63 + 5, TWO_63, 1), 1,
                        reject("stale_sequence")),
                row("unsigned: sequence 2^63+6 above 2^63+5", big, cmd("n", TWO_63 + 6, TWO_63, 1), 1, fresh()),
                row("unsigned: epoch 1 below 2^63", big, cmd("n", TWO_63 + 6, 1, 1), 1, reject("stale_lease")),
                row("unsigned: sequence and epoch 2^64-1", big, cmd("n", -1L, -1L, 1), 1, fresh()),
                row("unsigned: cached 2^63+5 replays", big, BIG, 1, new Replayed(DeviceState.SUCCEEDED_DETAIL)));
    }

    @ParameterizedTest(name = "[{index}] {0}")
    @MethodSource("rows")
    void branch(Row row) throws Exception {
        RecordingWaiter waiter = new RecordingWaiter((ctx, delay) -> true);
        Path journal = tmp.resolve("journal.json");
        DeviceState s = prepare(journal, row.prepared(), waiter);
        Snapshot expected;
        try {
            byte[] fileBefore = Files.readAllBytes(journal);
            Snapshot before = s.snapshot();
            Ctx ctx = Ctx.background();
            DeviceState.Execution e = s.execute(ctx, DEVICE_ARG, row.generation(), row.command(), DELAY);

            assertThat(e.failure()).as("no branch in the table is an execute error").isNull();
            assertShell(e.ack(), row.command(), row.generation());
            assertThat(s.failed()).isFalse();
            switch (row.outcome()) {
                case Rejected r -> {
                    assertThat(e.fresh()).isFalse();
                    assertThat(e.ack().getResult()).isEqualTo(Relay.AckResult.ACK_RESULT_REJECTED);
                    assertThat(e.ack().getDetail()).isEqualTo(r.detail());
                    assertThat(waiter.delays).as("a reject never waits").isEmpty();
                    expected = before;
                }
                case Replayed r -> {
                    assertThat(e.fresh()).isFalse();
                    assertThat(e.ack().getResult()).isEqualTo(Relay.AckResult.ACK_RESULT_SUCCEEDED);
                    assertThat(e.ack().getDetail()).isEqualTo(r.detail());
                    assertThat(waiter.delays).as("a cached replay never waits").isEmpty();
                    expected = before;
                }
                case Fresh f -> {
                    assertThat(e.fresh()).isTrue();
                    assertThat(e.ack().getResult()).isEqualTo(Relay.AckResult.ACK_RESULT_SUCCEEDED);
                    assertThat(e.ack().getDetail()).isEqualTo(DeviceState.SUCCEEDED_DETAIL);
                    assertThat(waiter.delays).as("a fresh execution waits once").containsExactly(DELAY);
                    assertThat(waiter.contexts).containsExactly(ctx);
                    expected = after(before, row.command());
                }
            }
            assertThat(s.snapshot()).isEqualTo(expected);
            if (expected == before) {
                assertThat(Files.readAllBytes(journal)).as("no persist without a new effect").isEqualTo(fileBefore);
            }
        } finally {
            s.close();
        }
        assertThat(reopen(journal)).as("the file holds the in-memory snapshot").isEqualTo(expected);
    }

    // ---------------------------------------------------------------- capacity

    @Test
    void capacityAllowsThe10000thInsertAndRefusesThe10001st() throws Exception {
        Map<String, CachedResult> seeds = new HashMap<>();
        for (int i = 1; i <= 9_999; i++) {
            Relay.Command c = cmd(seedId(i), i, 1, 1);
            seeds.put(c.getCommandId(), entry(c, DeviceState.SUCCEEDED_DETAIL).getValue());
        }
        Snapshot prepared = new Snapshot(1, DEVICE, 9_999, 1, 9_999, seeds);
        RecordingWaiter waiter = new RecordingWaiter((ctx, delay) -> true);
        Path journal = tmp.resolve("journal.json");
        DeviceState s = prepare(journal, prepared, waiter);
        Snapshot full;
        try {
            Relay.Command fill = cmd("fill", 10_000, 1, 1);
            DeviceState.Execution tenThousandth = s.execute(Ctx.background(), DEVICE_ARG, 1, fill, DELAY);
            assertThat(tenThousandth.failure()).as("the 10000th insert is allowed").isNull();
            assertThat(tenThousandth.fresh()).isTrue();
            assertShell(tenThousandth.ack(), fill, 1);
            assertThat(tenThousandth.ack().getResult()).isEqualTo(Relay.AckResult.ACK_RESULT_SUCCEEDED);
            full = s.snapshot();
            assertThat(full).isEqualTo(after(prepared, fill));
            assertThat(full.executed()).hasSize(JournalCodec.MAX_ENTRIES);
            byte[] fullBytes = Files.readAllBytes(journal);
            waiter.delays.clear();

            Relay.Command over = cmd("over", 10_001, 1, 1);
            for (int attempt = 0; attempt < 2; attempt++) {
                DeviceState.Execution refused = s.execute(Ctx.background(), DEVICE_ARG, 1, over, DELAY);
                assertThat(refused.ack()).isNull();
                assertThat(refused.fresh()).isFalse();
                assertThat(refused.failure()).hasMessage(DeviceState.CAPACITY_REACHED);
                assertThat(s.failed()).as("capacity does not set failed").isFalse();
                assertThat(s.snapshot()).isEqualTo(full);
                assertThat(Files.readAllBytes(journal)).isEqualTo(fullBytes);
            }

            for (Relay.Command cached : List.of(cmd(seedId(17), 17, 1, 1), fill)) {
                DeviceState.Execution replay = s.execute(Ctx.background(), DEVICE_ARG, 1, cached, DELAY);
                assertThat(replay.failure()).as("a cached id still replays at capacity").isNull();
                assertThat(replay.fresh()).isFalse();
                assertShell(replay.ack(), cached, 1);
                assertThat(replay.ack().getResult()).isEqualTo(Relay.AckResult.ACK_RESULT_SUCCEEDED);
                assertThat(replay.ack().getDetail()).isEqualTo(DeviceState.SUCCEEDED_DETAIL);
            }
            // Rejects are decided before the capacity check, and capacity left no failed state behind.
            assertRejected(s, over.toBuilder().setExpiresAt(ts(NOW)).build(), "expired");
            assertRejected(s, cmd("over", 10_000, 1, 1), "stale_sequence");
            assertRejected(s, cmd("over", 10_001, 0, 1), "invalid_command");
            assertThat(waiter.delays).as("nothing at capacity waits").isEmpty();
            assertThat(s.snapshot()).isEqualTo(full);
            assertThat(Files.readAllBytes(journal)).isEqualTo(fullBytes);
        } finally {
            s.close();
        }
        assertThat(reopen(journal)).isEqualTo(full);
    }

    // ---------------------------------------------------------------- cancellation and the select tie

    @Test
    void cancelDuringPositiveDelayFailsAndLeavesTheSnapshot() throws Exception {
        AtomicReference<Thread> worker = new AtomicReference<>();
        CountDownLatch entered = new CountDownLatch(1);
        DeviceState.Waiter real = DeviceState.waiter(() -> true);
        DeviceState.Waiter waiter = (ctx, delay) -> {
            worker.set(Thread.currentThread());
            entered.countDown();
            return real.await(ctx, delay);
        };
        Path journal = tmp.resolve("journal.json");
        Snapshot prepared = snapshot(entry(NEW, DeviceState.SUCCEEDED_DETAIL));
        DeviceState s = prepare(journal, prepared, waiter);
        ExecutorService pool = Executors.newSingleThreadExecutor();
        try {
            byte[] fileBefore = Files.readAllBytes(journal);
            Ctx ctx = Ctx.background().withCancel();
            Relay.Command c = cmd("slow", 11, 4, 1);
            long started = System.nanoTime();
            Future<DeviceState.Execution> f =
                    pool.submit(() -> s.execute(ctx, DEVICE_ARG, 1, c, Duration.ofSeconds(20).toNanos()));
            assertThat(entered.await(10, TimeUnit.SECONDS)).isTrue();
            awaitParked(worker.get());
            ctx.cancel();
            DeviceState.Execution e = f.get(10, TimeUnit.SECONDS);
            assertThat(Duration.ofNanos(System.nanoTime() - started)).isLessThan(Duration.ofSeconds(15));
            assertThat(e.ack()).isNull();
            assertThat(e.fresh()).isFalse();
            assertThat(e.failure()).isInstanceOf(CanceledException.class).hasMessage("context canceled");
            assertThat(s.snapshot()).as("a cancelled wait changes nothing").isEqualTo(prepared);
            assertThat(Files.readAllBytes(journal)).isEqualTo(fileBefore);
            assertThat(s.failed()).as("cancel is not a persistence failure").isFalse();

            DeviceState.Execution retry = s.execute(Ctx.background(), DEVICE_ARG, 1, c, 0);
            assertThat(retry.failure()).isNull();
            assertThat(retry.fresh()).isTrue();
            assertThat(s.snapshot()).isEqualTo(after(prepared, c));
        } finally {
            pool.shutdownNow();
            assertThat(pool.awaitTermination(10, TimeUnit.SECONDS)).isTrue();
            s.close();
        }
    }

    @Test
    void selectTieWithAnAlreadyCancelledContextIsDecidedBothWays() {
        Ctx cancelled = Ctx.background().withCancel();
        cancelled.cancel();
        Relay.Command c = cmd("tie", 11, 4, 1);
        for (long delay : new long[] {0, -1, Long.MIN_VALUE}) {
            AtomicInteger asked = new AtomicInteger();
            DeviceState timerWins = DeviceState.memory(DEVICE, CLOCK, DeviceState.waiter(() -> {
                asked.incrementAndGet();
                return true;
            }));
            DeviceState.Execution won = timerWins.execute(cancelled, DEVICE_ARG, 1, c, delay);
            assertThat(won.failure()).as("timer wins the tie at delay %d", delay).isNull();
            assertThat(won.fresh()).isTrue();
            assertShell(won.ack(), c, 1);
            assertThat(won.ack().getResult()).isEqualTo(Relay.AckResult.ACK_RESULT_SUCCEEDED);
            assertThat(timerWins.snapshot().effects()).isEqualTo(1);
            assertThat(asked).hasValue(1);

            AtomicInteger askedLost = new AtomicInteger();
            DeviceState ctxWins = DeviceState.memory(DEVICE, CLOCK, DeviceState.waiter(() -> {
                askedLost.incrementAndGet();
                return false;
            }));
            DeviceState.Execution lost = ctxWins.execute(cancelled, DEVICE_ARG, 1, c, delay);
            assertThat(lost.ack()).as("ctx wins the tie at delay %d", delay).isNull();
            assertThat(lost.fresh()).isFalse();
            assertThat(lost.failure()).isInstanceOf(CanceledException.class).hasMessage("context canceled");
            assertThat(ctxWins.snapshot()).isEqualTo(Snapshot.fresh(DEVICE));
            assertThat(askedLost).hasValue(1);
        }

        // No tie: a live context at delay 0 never consults the tie breaker.
        AtomicInteger askedLive = new AtomicInteger();
        DeviceState live = DeviceState.memory(DEVICE, CLOCK, DeviceState.waiter(() -> {
            askedLive.incrementAndGet();
            return false;
        }));
        assertThat(live.execute(Ctx.background(), DEVICE_ARG, 1, c, 0).fresh()).isTrue();
        assertThat(askedLive).hasValue(0);

        // No tie either: a positive delay has not fired, so a cancelled context wins whatever the tie breaker says.
        AtomicInteger askedPending = new AtomicInteger();
        DeviceState pending = DeviceState.memory(DEVICE, CLOCK, DeviceState.waiter(() -> {
            askedPending.incrementAndGet();
            return true;
        }));
        DeviceState.Execution e = pending.execute(cancelled, DEVICE_ARG, 1, c, Duration.ofSeconds(5).toNanos());
        assertThat(e.failure()).isInstanceOf(CanceledException.class).hasMessage("context canceled");
        assertThat(askedPending).hasValue(0);
        assertThat(pending.snapshot().effects()).isZero();
    }

    // ---------------------------------------------------------------- concurrency

    @ParameterizedTest(name = "{0} threads")
    @ValueSource(ints = {32, 64})
    void distinctIdsAreSerializedAndCommitInIncreasingSequenceOrder(int threads) throws Exception {
        long seed = System.nanoTime();
        List<Long> sequences = new ArrayList<>(LongStream.rangeClosed(1, threads).boxed().toList());
        Collections.shuffle(sequences, new Random(seed));
        Relay.Command[] commands = new Relay.Command[threads];
        for (int i = 0; i < threads; i++) {
            commands[i] = cmd("d-" + i, sequences.get(i), 1, 1);
        }
        CommitRecordingDisk disk = new CommitRecordingDisk();
        Path journal = tmp.resolve("journal.json");
        DeviceState s = DeviceState.open(journal.toString(), DEVICE, disk, CLOCK, DeviceState.waiter(() -> true));
        Snapshot finalSnapshot;
        ExecutorService pool = Executors.newFixedThreadPool(threads);
        try {
            CyclicBarrier barrier = new CyclicBarrier(threads);
            List<Future<DeviceState.Execution>> futures = new ArrayList<>();
            for (int i = 0; i < threads; i++) {
                Relay.Command c = commands[i];
                futures.add(pool.submit(() -> {
                    barrier.await(10, TimeUnit.SECONDS);
                    return s.execute(Ctx.background(), DEVICE_ARG, 1, c, 0);
                }));
            }
            List<Long> succeeded = new ArrayList<>();
            Set<String> freshIds = new HashSet<>();
            for (int i = 0; i < threads; i++) {
                DeviceState.Execution e = futures.get(i).get(20, TimeUnit.SECONDS);
                String why = "seed " + seed + ", command " + commands[i].getCommandId();
                assertThat(e.failure()).as(why).isNull();
                assertShell(e.ack(), commands[i], 1);
                if (e.fresh()) {
                    assertThat(e.ack().getResult()).as(why).isEqualTo(Relay.AckResult.ACK_RESULT_SUCCEEDED);
                    assertThat(e.ack().getDetail()).as(why).isEqualTo(DeviceState.SUCCEEDED_DETAIL);
                    succeeded.add(commands[i].getDeviceSequence());
                    freshIds.add(commands[i].getCommandId());
                } else {
                    assertThat(e.ack().getResult()).as(why).isEqualTo(Relay.AckResult.ACK_RESULT_REJECTED);
                    assertThat(e.ack().getDetail()).as(why).isEqualTo("stale_sequence");
                }
            }
            finalSnapshot = s.snapshot();
            assertThat(finalSnapshot.effects()).as("seed %d", seed).isEqualTo(succeeded.size());
            assertThat(finalSnapshot.executed()).hasSize(succeeded.size());
            assertThat(finalSnapshot.executed().keySet()).isEqualTo(freshIds);
            for (Relay.Command c : commands) {
                if (freshIds.contains(c.getCommandId())) {
                    assertThat(finalSnapshot.executed().get(c.getCommandId())).isEqualTo(entry(c,
                            DeviceState.SUCCEEDED_DETAIL).getValue());
                }
            }
            long highest = Collections.max(succeeded);
            assertThat(highest).as("sequence %d always succeeds", threads).isEqualTo(threads);
            assertThat(finalSnapshot.lastSequence()).isEqualTo(highest);
            assertThat(finalSnapshot.leaseEpoch()).isEqualTo(1);
            List<Long> commits = List.copyOf(disk.committed);
            assertThat(commits).as("seed %d: commit order", seed).isSorted().doesNotHaveDuplicates();
            assertThat(commits).containsExactlyElementsOf(succeeded.stream().sorted().toList());
            assertThat(disk.maxInFlight).as("persists never overlap").hasValue(1);
            assertThat(s.failed()).isFalse();
        } finally {
            pool.shutdownNow();
            assertThat(pool.awaitTermination(10, TimeUnit.SECONDS)).isTrue();
            s.close();
        }
        assertThat(reopen(journal)).isEqualTo(finalSnapshot);
    }

    @ParameterizedTest(name = "{0} threads")
    @ValueSource(ints = {16, 64})
    void duplicateIdBehindBarrierWithPositiveDelayHasOneEffectAndEveryAckSucceeds(int threads) throws Exception {
        Relay.Command c = cmd("dup", 11, 4, 1);
        CommitRecordingDisk disk = new CommitRecordingDisk();
        RecordingWaiter waiter = new RecordingWaiter(DeviceState.waiter(() -> true));
        Path journal = tmp.resolve("journal.json");
        DeviceState s = DeviceState.open(journal.toString(), DEVICE, disk, CLOCK, waiter);
        ExecutorService pool = Executors.newFixedThreadPool(threads);
        try {
            CyclicBarrier barrier = new CyclicBarrier(threads);
            List<Future<DeviceState.Execution>> futures = new ArrayList<>();
            for (int i = 0; i < threads; i++) {
                futures.add(pool.submit(() -> {
                    barrier.await(10, TimeUnit.SECONDS);
                    return s.execute(Ctx.background(), DEVICE_ARG, 1, c, Duration.ofMillis(50).toNanos());
                }));
            }
            int fresh = 0;
            for (Future<DeviceState.Execution> f : futures) {
                DeviceState.Execution e = f.get(20, TimeUnit.SECONDS);
                assertThat(e.failure()).isNull();
                assertShell(e.ack(), c, 1);
                assertThat(e.ack().getResult()).isEqualTo(Relay.AckResult.ACK_RESULT_SUCCEEDED);
                assertThat(e.ack().getDetail()).isEqualTo(DeviceState.SUCCEEDED_DETAIL);
                if (e.fresh()) {
                    fresh++;
                }
            }
            assertThat(fresh).as("exactly one fresh result").isEqualTo(1);
            assertThat(s.snapshot().effects()).isEqualTo(1);
            assertThat(s.snapshot().executed()).containsOnlyKeys("dup");
            assertThat(waiter.delays).as("only the winner waited").hasSize(1);
            assertThat(disk.committed).containsExactly(11L);
            assertThat(s.failed()).isFalse();
        } finally {
            pool.shutdownNow();
            assertThat(pool.awaitTermination(10, TimeUnit.SECONDS)).isTrue();
            s.close();
        }
        assertThat(reopen(journal).effects()).isEqualTo(1);
    }

    // ---------------------------------------------------------------- helpers

    /** Records every wait, then delegates. */
    static final class RecordingWaiter implements DeviceState.Waiter {
        final List<Long> delays = new CopyOnWriteArrayList<>();
        final List<Ctx> contexts = new CopyOnWriteArrayList<>();
        private final DeviceState.Waiter delegate;

        RecordingWaiter(DeviceState.Waiter delegate) {
            this.delegate = delegate;
        }

        @Override
        public boolean await(Ctx ctx, long delayNanos) {
            delays.add(delayNanos);
            contexts.add(ctx);
            return delegate.await(ctx, delayNanos);
        }
    }

    /**
     * Delegates every step to the production disk. In {@code move} it first reads the temp file's
     * {@code last_sequence}, so the list is the commit order. It also counts persists in flight.
     */
    static final class CommitRecordingDisk implements JournalDisk {
        final List<Long> committed = new CopyOnWriteArrayList<>();
        final AtomicInteger maxInFlight = new AtomicInteger();
        private final AtomicInteger inFlight = new AtomicInteger();

        @Override
        public Temp create(Path dir) throws IOException {
            Temp t = NioJournalDisk.INSTANCE.create(dir);
            maxInFlight.accumulateAndGet(inFlight.incrementAndGet(), Math::max);
            return t;
        }

        @Override
        public void write(Temp temp, byte[] data) throws IOException {
            NioJournalDisk.INSTANCE.write(temp, data);
        }

        @Override
        public void force(Temp temp) throws IOException {
            NioJournalDisk.INSTANCE.force(temp);
        }

        @Override
        public void close(Temp temp) throws IOException {
            NioJournalDisk.INSTANCE.close(temp);
        }

        @Override
        public void move(Temp temp, Path target) throws IOException {
            byte[] bytes = Files.readAllBytes(temp.path());
            committed.add(GoJson.mapper().readTree(bytes).get("last_sequence").asLong());
            NioJournalDisk.INSTANCE.move(temp, target);
        }

        @Override
        public void fsyncDir(Path dir) throws IOException {
            try {
                NioJournalDisk.INSTANCE.fsyncDir(dir);
            } finally {
                inFlight.decrementAndGet();
            }
        }
    }

    private static Row row(String name, Snapshot prepared, Relay.Command c, long generation, Outcome outcome) {
        return new Row(name, prepared, c, generation, outcome);
    }

    private static Outcome reject(String detail) {
        return new Rejected(detail);
    }

    private static Outcome fresh() {
        return new Fresh();
    }

    private static Timestamp ts(Instant t) {
        return Timestamp.newBuilder().setSeconds(t.getEpochSecond()).setNanos(t.getNano()).build();
    }

    /** A valid command that expires a minute after the fixed clock. */
    private static Relay.Command cmd(String id, long sequence, long epoch, long generation) {
        return TestFixtures.command(id, sequence, epoch, generation).toBuilder().setExpiresAt(LIVE).build();
    }

    private static Relay.Command expiring(Relay.Command c, long seconds, int nanos) {
        return c.toBuilder().setExpiresAt(Timestamp.newBuilder().setSeconds(seconds).setNanos(nanos)).build();
    }

    private static String seedId(int i) {
        return String.format("seed-%05d", i);
    }

    /** The journal entry a successful execution of {@code c} stores; the fingerprint ignores the generation. */
    private static Map.Entry<String, CachedResult> entry(Relay.Command c, String detail) {
        String fingerprint = CommandDigest.hex(c.toBuilder().setSessionGeneration(0).build());
        return Map.entry(c.getCommandId(), new CachedResult(Relay.AckResult.ACK_RESULT_SUCCEEDED_VALUE, detail,
                fingerprint, c.getDeviceSequence(), c.getLeaseEpoch()));
    }

    /** A valid snapshot holding {@code entries}: fences are the unsigned maxima, effects the size. */
    @SafeVarargs
    private static Snapshot snapshot(Map.Entry<String, CachedResult>... entries) {
        Map<String, CachedResult> executed = new HashMap<>();
        long maxSeq = 0;
        long maxEpoch = 0;
        for (Map.Entry<String, CachedResult> e : entries) {
            executed.put(e.getKey(), e.getValue());
            if (Long.compareUnsigned(e.getValue().sequence(), maxSeq) > 0) {
                maxSeq = e.getValue().sequence();
            }
            if (Long.compareUnsigned(e.getValue().leaseEpoch(), maxEpoch) > 0) {
                maxEpoch = e.getValue().leaseEpoch();
            }
        }
        return new Snapshot(1, DEVICE, maxSeq, maxEpoch, executed.size(), executed);
    }

    /** What a fresh success of {@code c} must leave: fences from the command, one more effect, one more entry. */
    private static Snapshot after(Snapshot before, Relay.Command c) {
        Map<String, CachedResult> executed = new HashMap<>(before.executed());
        Map.Entry<String, CachedResult> e = entry(c, DeviceState.SUCCEEDED_DETAIL);
        executed.put(e.getKey(), e.getValue());
        return new Snapshot(1, before.deviceId(), c.getDeviceSequence(), c.getLeaseEpoch(), before.effects() + 1,
                executed);
    }

    /** Writes {@code prepared} as the journal file and opens it with the fixed clock and {@code waiter}. */
    private static DeviceState prepare(Path journal, Snapshot prepared, DeviceState.Waiter waiter) throws Exception {
        Files.write(journal, JournalCodec.encode(prepared));
        DeviceState s = DeviceState.open(journal.toString(), DEVICE, NioJournalDisk.INSTANCE, CLOCK, waiter);
        assertThat(s.snapshot()).as("prepared journal loads as written").isEqualTo(prepared);
        return s;
    }

    private static Snapshot reopen(Path journal) throws Exception {
        try (DeviceState s = DeviceState.open(journal.toString(), DEVICE)) {
            return s.snapshot();
        }
    }

    private static void assertShell(Relay.CommandAck ack, Relay.Command c, long generation) {
        assertThat(ack).isNotNull();
        assertThat(ack.getCommandId()).isEqualTo(c.getCommandId());
        assertThat(ack.getDeviceId()).as("device_id is the device argument").isEqualTo(DEVICE_ARG);
        assertThat(ack.getSessionGeneration()).as("session_generation is the generation argument")
                .isEqualTo(generation);
        assertThat(ack.getLeaseEpoch()).isEqualTo(c.getLeaseEpoch());
        assertThat(ack.getDeviceSequence()).isEqualTo(c.getDeviceSequence());
    }

    private static void assertRejected(DeviceState s, Relay.Command c, String detail) {
        DeviceState.Execution e = s.execute(Ctx.background(), DEVICE_ARG, 1, c, DELAY);
        assertThat(e.failure()).isNull();
        assertThat(e.fresh()).isFalse();
        assertShell(e.ack(), c, 1);
        assertThat(e.ack().getResult()).isEqualTo(Relay.AckResult.ACK_RESULT_REJECTED);
        assertThat(e.ack().getDetail()).isEqualTo(detail);
    }

    /** Waits until {@code t} is parked in the timed wait of the delay. */
    private static void awaitParked(Thread t) throws InterruptedException {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(10);
        while (t.getState() != Thread.State.TIMED_WAITING) {
            assertThat(System.nanoTime() - deadline).as("worker never parked in the delay").isNegative();
            Thread.sleep(1);
        }
    }
}
