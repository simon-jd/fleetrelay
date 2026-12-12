package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandStatus;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;
import org.springframework.cache.caffeine.CaffeineCache;
import org.springframework.cache.caffeine.CaffeineCacheManager;

class TerminalCommandCacheTest {
    private static Command row(String id, CommandStatus status) {
        return new Command(id, "", "", "", 0, "", 0, "", null, null, null, status, "", null, null);
    }

    @Test
    void onlyRowsWithNoOutgoingTransitionAreRetained() {
        for (CommandStatus state : CommandStatus.values()) {
            AtomicInteger reads = new AtomicInteger();
            Command row = row("command", state);
            TerminalCommandCache cache = new TerminalCommandCache(id -> {
                reads.incrementAndGet();
                return row;
            }, TerminalCommandCache.manager("7"));

            assertThat(cache.getCommand(row.id())).isSameAs(row);
            assertThat(cache.getCommand(row.id())).isSameAs(row);
            boolean mutable = false;
            for (CommandStatus target : CommandStatus.values()) {
                mutable |= CommandStatus.canTransition(state, target);
            }
            assertThat(reads.get()).as("source reads for %s", state).isEqualTo(mutable ? 2 : 1);
        }
    }

    @Test
    void absentRowsAndFailuresDoNotHideLaterReads() {
        AtomicInteger reads = new AtomicInteger();
        Command terminal = row("id", CommandStatus.REJECTED);
        TerminalCommandCache cache = new TerminalCommandCache(id -> switch (reads.incrementAndGet()) {
            case 1 -> null;
            case 2 -> throw new IllegalStateException("source unavailable");
            case 3 -> terminal;
            default -> throw new AssertionError("unexpected read");
        }, TerminalCommandCache.manager("1"));
        assertThat(cache.getCommand("id")).isNull();
        assertThatThrownBy(() -> cache.getCommand("id")).isInstanceOf(IllegalStateException.class)
                .hasMessage("source unavailable");
        assertThat(cache.getCommand("id")).isSameAs(terminal);
        assertThat(cache.getCommand("id")).isSameAs(terminal);
    }

    @Test
    void anEarlierMutableSnapshotCannotOverwriteAConcurrentTerminalFill() throws Exception {
        CountDownLatch snapshotTaken = new CountDownLatch(1);
        CountDownLatch releaseRead = new CountDownLatch(1);
        AtomicInteger reads = new AtomicInteger();
        Command timeout = row("id", CommandStatus.ACK_TIMEOUT);
        Command completed = row("id", CommandStatus.SUCCEEDED);
        TerminalCommandCache cache = new TerminalCommandCache(id -> {
            if (reads.incrementAndGet() == 1) {
                snapshotTaken.countDown();
                await(releaseRead);
                return timeout;
            }
            return completed;
        }, TerminalCommandCache.manager("2"));
        try (ExecutorService executor = Executors.newSingleThreadExecutor()) {
            Future<Command> pending = executor.submit(() -> cache.getCommand("id"));
            try {
                await(snapshotTaken);
                assertThat(cache.getCommand("id")).isSameAs(completed);
            } finally {
                releaseRead.countDown();
            }
            assertThat(pending.get(5, TimeUnit.SECONDS)).isSameAs(timeout);
            assertThat(cache.getCommand("id")).isSameAs(completed);
            assertThat(reads.get()).isEqualTo(2);
        }
    }

    private static void await(CountDownLatch latch) {
        try {
            assertThat(latch.await(5, TimeUnit.SECONDS)).as("concurrent read gate").isTrue();
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new AssertionError(e);
        }
    }

    @Test
    void contextsKeepSeparateCachesAndUseTheQueriedKey() {
        String queried = "alternate-id";
        Command row = row("canonical-id", CommandStatus.EXPIRED);
        AtomicInteger calls = new AtomicInteger();
        CommandReader fetch = id -> {
            calls.incrementAndGet();
            return row;
        };
        CaffeineCacheManager first = TerminalCommandCache.manager("5");
        TerminalCommandCache a = new TerminalCommandCache(fetch, first);
        TerminalCommandCache b = new TerminalCommandCache(fetch, TerminalCommandCache.manager("5"));

        assertThat(first.getCacheNames()).containsExactly(TerminalCommandCache.CACHE_NAME);
        assertThat(first.getCache("other")).isNull();
        assertThat(a.getCommand(queried)).isSameAs(row);
        assertThat(a.getCommand(queried)).isSameAs(row);
        assertThat(calls.get()).isOne();
        assertThat(a.getCommand(row.id())).isSameAs(row);
        assertThat(b.getCommand(queried)).isSameAs(row);
        assertThat(calls.get()).isEqualTo(3);
    }

    @Test
    void sizeDefaultsWhenUnsetAndOtherwiseMustBeAPositiveEntryCount() {
        assertThat(capacity(null)).isEqualTo(TerminalCommandCache.DEFAULT_SIZE).isEqualTo(1024);
        assertThat(capacity("3")).isEqualTo(3);
        for (String invalid : List.of("", "0", "-1", "nan", "1.5", "9223372036854775808")) {
            assertThatThrownBy(() -> TerminalCommandCache.manager(invalid))
                    .isInstanceOf(IllegalArgumentException.class)
                    .hasMessageContaining(TerminalCommandCache.SIZE_PROPERTY);
        }
    }

    @Test
    void theThreadThatFillsTheCacheAlsoEvicts() {
        CaffeineCacheManager manager = TerminalCommandCache.manager("2");
        TerminalCommandCache commands = new TerminalCommandCache(id -> row(id, CommandStatus.SUCCEEDED), manager);
        var entries = ((CaffeineCache) manager.getCache(TerminalCommandCache.CACHE_NAME)).getNativeCache().asMap();
        for (int i = 0; i < 100; i++) {
            commands.getCommand("id-" + i);
            assertThat(entries.size()).isLessThanOrEqualTo(2);
        }
    }

    private static long capacity(String size) {
        var cache = (CaffeineCache) TerminalCommandCache.manager(size).getCache(TerminalCommandCache.CACHE_NAME);
        return cache.getNativeCache().policy().eviction().orElseThrow().getMaximum();
    }
}
