package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import java.time.Duration;
import java.util.Map;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicLong;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/**
 * One dispatcher connection across Redis restarts, the F07 negative control (the start copy's client), and a frozen
 * command timeout.
 */
@Timeout(180)
class RedisReconnectIT {

    static final class Events implements AutoCloseable {
        final String name;
        final java.util.List<Map<String, Object>> rows = new java.util.ArrayList<>();

        Events(String name) {
            this.name = name;
        }

        synchronized long add(String kind, Object... values) {
            long now = System.nanoTime();
            rows.add(Map.of("seq", rows.size()+1, "ns", now, "event", kind, "data", List.of(values)));
            return now;
        }

        @Override
        public void close() throws java.io.IOException {
            var directory = java.nio.file.Path.of("target", "redis-reconnect");
            java.nio.file.Files.createDirectories(directory);
            java.nio.file.Files.writeString(directory.resolve(name + ".json"),
                    dev.fleetrelay.core.json.GoJson.write(rows));
        }
    }

    record Reading(long start, long end, Probe.Clients clients) {}
    record Published(String stream, String message, String event) {}

    /** Exclusive owner of the observer connection until close returns. */
    static final class Samples implements AutoCloseable {
        private final Events events;
        private final Probe probe;
        private final java.util.List<Reading> history = new java.util.concurrent.CopyOnWriteArrayList<>();
        /** Inclusive {@code [open, close]} nanoTime pairs. A close of {@link Long#MAX_VALUE} is still open. */
        private final java.util.List<long[]> outageWindows = new java.util.concurrent.CopyOnWriteArrayList<>();
        private final Thread worker;
        private volatile Throwable failure;
        private volatile boolean closed;
        volatile Published wanted, found;

        Samples(Probe probe, Events events) {
            this.probe = probe;
            this.events = events;
            worker = Thread.ofVirtual().name("redis-client-list").start(this::poll);
        }

        private void poll() {
            try {
                while (!closed) {
                    long start = 0;
                    try {
                        synchronized (this) {
                            start = events.add("list-start");
                            // A cutoff cannot pass a returned CLIENT LIST while it awaits registration.
                            var list = probe.clients();
                            long end = events.add("list", start, list.raw());
                            history.add(new Reading(start, end, list));
                        }
                        var target = wanted;
                        if (target != null && !target.equals(found)) {
                            for (var msg : probe.xrange(target.stream())) {
                                if (msg.getId().equals(target.message()) && target.event().equals(msg.getBody().get("event_id"))) {
                                    found = target;
                                    events.add("stream-confirm", target.stream(), msg.getId(), msg.getBody());
                                    break;
                                }
                            }
                        }
                    } catch (io.lettuce.core.RedisException e) {
                        String unavailable = acceptedOutage(e, start, outageWindows);
                        if (unavailable == null) {
                            throw e;
                        }
                        events.add("unavailable", start, unavailable);
                    }
                    java.util.concurrent.locks.LockSupport.parkNanos(Duration.ofMillis(100).toNanos());
                    if (Thread.interrupted()) {
                        throw new InterruptedException();
                    }
                }
            } catch (InterruptedException e) {
                if (!closed) {
                    failure = e;
                }
                Thread.currentThread().interrupt();
            } catch (Throwable t) {
                if (!closed) {
                    failure = t;
                }
            }
        }

        /**
         * Margin around a recorded restart. The window opens this long before {@code stopOwned} is called, because a
         * {@code CLIENT LIST} can fail while the stop is still in progress, and it closes this long after the first
         * successful sample once Redis is back.
         */
        static final long OUTAGE_MARGIN_NS = Duration.ofSeconds(1).toNanos();

        /** Opens an outage window at {@code fromInclusive}. The test closes it when Redis is back. */
        void openOutage(long fromInclusive) {
            outageWindows.add(new long[] {fromInclusive, Long.MAX_VALUE});
        }

        /** Closes the newest open window. An outage after this instant fails the observer. */
        void closeOutage(long toInclusive) {
            for (int i = outageWindows.size() - 1; i >= 0; i--) {
                long[] window = outageWindows.get(i);
                if (window[1] == Long.MAX_VALUE) {
                    outageWindows.set(i, new long[] {window[0], toInclusive});
                    return;
                }
            }
        }

        /**
         * The {@code unavailable} event text when an observer command failed because Redis was unavailable, or null
         * when the observer must fail. A connect failure or a command timeout counts. A command can also race the real
         * shutdown after it obtains a connected handle: Lettuce then reports a "disconnected" message, a
         * RedisException caused by the closed channel (netty's StacklessClosedChannelException, a subclass of
         * ClosedChannelException), the exact rejection {@code Currently not connected. Commands are rejected.}, or a
         * RedisException caused by netty's {@code Errors$NativeIoException} whose message says {@code Connection reset}.
         * Any other exception fails the observer.
         */
        static String unavailability(Throwable e) {
            if (e instanceof io.lettuce.core.RedisConnectionException
                    || e instanceof io.lettuce.core.RedisCommandTimeoutException) {
                return e.getClass().getSimpleName();
            }
            if (!(e instanceof io.lettuce.core.RedisException)) {
                return null;
            }
            if (e.getMessage() != null && e.getMessage().contains("disconnected")) {
                return e.getMessage();
            }
            if ("Currently not connected. Commands are rejected.".equals(e.getMessage())) {
                return e.getMessage();
            }
            var seen = java.util.Collections.newSetFromMap(new java.util.IdentityHashMap<Throwable, Boolean>());
            for (Throwable cause = e.getCause(); cause != null && seen.add(cause); cause = cause.getCause()) {
                if (cause instanceof java.nio.channels.ClosedChannelException || nativeReset(cause)) {
                    return e.getClass().getSimpleName() + "(" + cause.getClass().getSimpleName() + ")";
                }
            }
            return null;
        }

        /** Netty's unix reset, not a plain {@code IOException} with the same words. */
        private static boolean nativeReset(Throwable cause) {
            if (!"io.netty.channel.unix.Errors$NativeIoException".equals(cause.getClass().getName())) {
                return false;
            }
            String message = cause.getMessage();
            return message != null && message.contains("Connection reset");
        }

        /**
         * {@link #unavailability} when {@code at} falls inside a recorded restart window, or null. An empty window
         * list accepts nothing, so the frozen-command test still fails an outage Redis was not restarted for.
         */
        static String acceptedOutage(Throwable e, long at, java.util.List<long[]> windows) {
            String text = unavailability(e);
            if (text == null) {
                return null;
            }
            for (long[] window : windows) {
                if (at >= window[0] && at <= window[1]) {
                    return text;
                }
            }
            return null;
        }

        void wake() {
            java.util.concurrent.locks.LockSupport.unpark(worker);
        }

        java.util.List<Reading> since(long t) {
            check();
            return history.stream().filter(s -> s.start() >= t).toList();
        }

        void check() {
            if (failure != null) {
                throw new AssertionError("Redis observer failed", failure);
            }
        }

        @Override
        public void close() {
            closed = true;
            wake();
            // The probe's command and connect have deadlines. Let an in-progress read finish.
            join(worker, Duration.ofSeconds(5));
            check();
        }
    }

    record Attempt(int restart, String row, int ordinal) {}

    /** Releases a closed route only on the target row's application thread. */
    static final class RestartClient implements RedisOps {
        final RedisRoute route;
        final Events events;
        final StartCopyRedisOps old;
        final LettuceRedisOps fixed;
        final RedisOps real;
        int ordinal, restart, firstEligible;
        String target;
        boolean armed;
        volatile Attempt active, released;
        private Thread application;
        volatile long restored;
        volatile Published publication;
        volatile String failedRow;
        volatile Throwable invalid;

        RestartClient(RedisRoute route, Events events, boolean historical) {
            this.route = route;
            this.events = events;
            old = historical ? new StartCopyRedisOps(route.address(), m -> events.add("handle", m)) : null;
            fixed = historical ? null : new LettuceRedisOps(route.address());
            real = historical ? old : fixed;
            if (old != null) {
                old.beforeReplacement = () -> release(active);
            }
        }

        synchronized void arm(int lap, String row) {
            restart = lap;
            target = row;
            firstEligible = ordinal + 1; // A call in progress at readiness cannot select itself.
            armed = true;
            released = null;
            publication = null;
            restored = 0;
            events.add("armed", lap, row, firstEligible);
        }

        private synchronized void release(Attempt caller) {
            if (!armed || caller == null || caller != active || application != Thread.currentThread() || !caller.row().equals(target)
                    || caller.ordinal() < firstEligible || caller.restart() != restart) {
                return;
            }
            if (fixed != null && fixed.state() != LettuceRedisOps.State.IDLE) {
                throw new AssertionError("fixed Redis client did not reach IDLE after the outage dial");
            }
            route.open();
            released = caller;
            armed = false;
            restored = events.add("release", restart, target, caller.ordinal());
        }

        @Override
        public String xadd(String stream, long maxLen, Map<String, String> fields) {
            Attempt call;
            synchronized (this) {
                if (active != null) {
                    throw new AssertionError("overlapping dispatcher XADDs");
                }
                call = new Attempt(restart, fields.get("event_id"), ++ordinal);
                active = call;
                application = Thread.currentThread();
                events.add("xadd", call.restart(), call.row(), call.ordinal());
            }
            try {
                if (fixed != null) {
                    release(call);
                }
                String message = real.xadd(stream, maxLen, fields);
                events.add("xadd-ok", call.row(), call.ordinal(), message);
                if (released == call) {
                    publication = new Published(stream, message, call.row());
                }
                return message;
            } catch (RuntimeException | Error e) {
                events.add("xadd-error", call.row(), call.ordinal(), e.getClass().getName());
                failedRow = call.row();
                if (e instanceof Error || released == call) {
                    invalid = e;
                }
                throw e;
            } finally {
                synchronized (this) {
                    active = null;
                    application = null;
                }
            }
        }

        @Override public String get(String key) { return real.get(key); }
        @Override public void ping() { real.ping(); }
        @Override public void close() { real.close(); }

        void check() {
            if (invalid != null) {
                throw new AssertionError("selected Redis publication failed", invalid);
            }
        }
    }

    private static void join(Thread worker, Duration limit) {
        boolean interrupted = Thread.interrupted();
        try {
            long end = System.nanoTime()+limit.toNanos();
            while (worker.isAlive() && System.nanoTime()<end) {
                try {
                    worker.join(Duration.ofNanos(Math.max(0,end-System.nanoTime())));
                } catch (InterruptedException e) {
                    interrupted = true;
                }
            }
            assertThat(worker.isAlive()).as(worker.getName() + " stopped").isFalse();
        } finally {
            if (interrupted) {
                Thread.currentThread().interrupt();
            }
        }
    }

    private static void until(long deadline, String condition, java.util.function.BooleanSupplier predicate)
            throws InterruptedException {
        while (System.nanoTime() < deadline) {
            if (predicate.getAsBoolean()) {
                return;
            }
            Thread.sleep(20);
        }
        throw new AssertionError("timed out waiting for " + condition);
    }

    @Test
    void restartsKeepASingleConnection() throws Exception {
        restartSeries(false, false, 3);
    }

    @Test
    void autoReconnectWithoutClosingTheOldConnectionExceedsOne() throws Exception {
        restartSeries(true, true, 1);
    }

    private static void restartSeries(boolean historicalClient, boolean expectExtra, int restarts) throws Exception {
        String name = expectExtra ? "historical" : "fixed";
        try (Events events = new Events(name); Lab lab = Lab.open(); PrivateRedis redis = PrivateRedis.start();
                RedisRoute route = new RedisRoute(redis.hostPort, m -> events.add("route", m))) {
            route.open();
            var ops = new RestartClient(route, events, historicalClient);
            try (var loop = new Support.Loop(DispatchStore.of(lab.store), new Support.NoopLead(), ops, 3, () -> {});
                    var samples = new Samples(redis.probe, events)) {
                String container = redis.container.getContainerId();
                for (int i=1; i<=restarts; i++) {
                    String baseline = insertDue(lab, "before-" + UUID.randomUUID());
                    assertPublished(lab, baseline, Duration.ofSeconds(15));
                    long initial = events.add("baseline-published", i, baseline, container);
                    until(initial + Duration.ofSeconds(5).toNanos(), "one client before stop", () ->
                            samples.since(initial).stream().anyMatch(s -> s.clients().dispatcherIds().size()==1));
                    samples.openOutage(System.nanoTime() - Samples.OUTAGE_MARGIN_NS);
                    redis.stopOwned(container);
                    long stopped = events.add("stopped", i, container);
                    long outageLimit = stopped + Duration.ofSeconds(10).toNanos();
                    until(outageLimit, "old route disconnected", () -> route.pairs()==0
                            && (ops.old==null || ops.old.firstDisconnected));
                    String row = insertDue(lab, "restart-" + UUID.randomUUID());
                    events.add("due", i, row);
                    try (var kicker = new DueKicker(lab, row)) {
                        until(outageLimit, "failed XADD persisted during outage", () -> row.equals(ops.failedRow)
                                && lab.jdbc.sql("SELECT publication_failures>0 AND published_at IS NULL FROM outbox "
                                        + "WHERE outbox_id=?::uuid").param(row).query(Boolean.class).single());
                        events.add("deferred-during-stop", i, row);
                        route.retire();
                        long minDown = stopped + Duration.ofSeconds(2).toNanos();
                        if (System.nanoTime()<minDown) {
                            java.util.concurrent.TimeUnit.NANOSECONDS.sleep(minDown-System.nanoTime());
                        }
                        events.add("start-invoked", i, container);
                        redis.startOwned(container);
                        long started = events.add("started", i, container);
                        until(started + Duration.ofSeconds(10).toNanos(), "direct Redis readiness",
                                () -> !samples.since(started).isEmpty());
                        long ready = samples.since(started).getFirst().end();
                        samples.closeOutage(ready + Samples.OUTAGE_MARGIN_NS);
                        events.add("ready", i, row, ready);
                        ops.arm(i, row);
                        long publishLimit = ready + Duration.ofSeconds(15).toNanos();
                        until(ready + Duration.ofSeconds(10).toNanos(), "dispatcher's route release",
                                () -> { ops.check(); return ops.restored != 0; });
                        until(publishLimit, "selected XADD and SQL publication", () -> {
                            ops.check();
                            return ops.publication != null && lab.jdbc.sql("SELECT published_at IS NOT NULL "
                                    + "FROM outbox WHERE outbox_id=?::uuid").param(row).query(Boolean.class).single();
                        });
                        long published = events.add("published", i, row);
                        assertThat(published).isLessThanOrEqualTo(publishLimit);
                        samples.wanted = ops.publication;
                        observeRestart(i, ready, published, samples, ops, expectExtra, events);
                    }
                }
            }
        }
    }

    record ObservationWindow(long span, int count, long longestSpan, int longestCount, long largestGap) {
        private static final long MAX_GAP = Duration.ofMillis(300).toNanos();

        static ObservationWindow endingAt(List<Reading> readings, long restored, long asOf) {
            long first = 0, last = 0, longestSpan = 0, largestGap = 0;
            int count = 0, longestCount = 0;
            for (Reading reading : readings) {
                if (reading.start() < restored || reading.end() > asOf) {
                    continue;
                }
                // A slow CLIENT LIST call also leaves a period without a successful reply.
                long gap = reading.end() - (last == 0 ? restored : last);
                largestGap = Math.max(largestGap, gap);
                if (count == 0 || gap > MAX_GAP) {
                    first = reading.end();
                    count = 0;
                }
                last = reading.end();
                count++;
                if (last - first > longestSpan || (last - first == longestSpan && count > longestCount)) {
                    longestSpan = last - first;
                    longestCount = count;
                }
            }
            long tail = asOf - (last == 0 ? restored : last);
            if (tail > MAX_GAP) {
                count = 0;
            }
            return new ObservationWindow(count == 0 ? 0 : last - first, count,
                    longestSpan, longestCount, Math.max(largestGap, tail));
        }

        boolean complete() {
            return count >= 50 && span >= Duration.ofSeconds(5).toNanos();
        }
    }

    private static void observeRestart(int lap, long ready, long published, Samples samples, RestartClient ops,
            boolean expectExtra, Events events) throws Exception {
        long until = ops.restored + Duration.ofSeconds(35).toNanos();
        java.util.List<Long> ids = List.of();
        java.util.List<Reading> readings;
        boolean sawHandles;
        ObservationWindow window;
        long asOf;
        boolean crossedDeadline;
        while (true) {
            if (ops.old != null && ids.isEmpty()) {
                ids = ops.old.idsIfConnected();
                if (!ids.isEmpty()) {
                    events.add("handle-ids", lap, ids);
                }
            }
            // The poller owns this monitor from before the bounded call through recording its reply.
            synchronized (samples) {
                long cutoff = Math.min(System.nanoTime(), until);
                var history = samples.since(ready);
                crossedDeadline = history.stream().anyMatch(r -> r.start() <= cutoff && cutoff < r.end());
                readings = history.stream().filter(r -> r.end() <= cutoff).toList();
                asOf = cutoff;
            }
            window = ObservationWindow.endingAt(readings, ops.restored, asOf);
            var observed = ids;
            sawHandles = observed.size() == 2 && readings.stream().anyMatch(r ->
                    r.start() >= ops.restored && r.clients().dispatcherIds().containsAll(observed));
            boolean finalSampleAvailable = !readings.isEmpty() && readings.getLast().start() >= published;
            if (asOf == until || (window.complete() && (expectExtra ? sawHandles : finalSampleAvailable)
                    && ops.publication.equals(samples.found))) {
                break;
            }
            Thread.sleep(40);
        }
        events.add("observation-window", lap, window.span(), window.count(), window.longestSpan(),
                window.longestCount(), window.largestGap(), asOf, readings.isEmpty() ? 0 : readings.getLast().end());
        assertThat(window.complete()).as("continuous post-restoration CLIENT LIST window: "
                + "longest %d ns (%d replies), largest gap %d ns, final %d ns (%d replies)",
                window.longestSpan(), window.longestCount(), window.largestGap(), window.span(), window.count()).isTrue();
        assertThat(samples.found).as("selected stream ID has the target event_id").isEqualTo(ops.publication);
        int maximum = readings.stream().mapToInt(r -> r.clients().dispatcherIds().size()).max().orElseThrow();
        events.add("observed", lap, readings.size(), maximum);
        if (expectExtra) {
            assertThat(maximum).as("historical restart dispatcher connection maximum").isGreaterThan(1);
            assertThat(ids).as("different historical handles").hasSize(2).doesNotHaveDuplicates();
            assertThat(sawHandles).as("old and replacement IDs in the same server reply").isTrue();
        } else {
            assertThat(crossedDeadline).as("CLIENT LIST completion is unambiguous at the observation cutoff").isFalse();
            assertThat(samples.history).allMatch(r -> r.clients().dispatcherIds().size()<=1);
            Reading last = readings.getLast();
            assertThat(last.start()).as("final CLIENT LIST started after publication").isGreaterThanOrEqualTo(published);
            assertThat(last.clients().dispatcherIds()).as("final post-publication dispatcher connection count").hasSize(1);
        }
    }

    static final class DueKicker implements AutoCloseable {
        final Thread thread;
        volatile boolean closing;
        volatile Throwable failure;
        DueKicker(Lab lab, String row) {
            thread = Thread.ofVirtual().name("keep-due").start(() -> {
                try {
                    while (!closing) {
                        lab.exec("UPDATE outbox SET next_publish_at=now() WHERE outbox_id=?::uuid AND published_at IS NULL", row);
                        Thread.sleep(100);
                    }
                } catch (InterruptedException e) {
                    if (!closing) {
                        failure = e;
                    }
                    Thread.currentThread().interrupt();
                } catch (Throwable t) {
                    failure = t;
                }
            });
        }
        @Override public void close() {
            closing = true;
            // The current JDBC update owns a live socket. Let it finish before cancelling a stalled worker.
            try {
                join(thread, Duration.ofSeconds(2));
            } finally {
                if (thread.isAlive()) {
                    thread.interrupt();
                    join(thread, Duration.ofSeconds(1));
                }
            }
            if (failure != null) {
                throw new AssertionError("due row worker failed", failure);
            }
        }
    }

    private static final class TracedStore extends Support.ForwardingStore {
        final Events events;
        final java.util.Map<String, Integer> entries = new java.util.TreeMap<>();
        final java.util.Map<String, Integer> exits = new java.util.TreeMap<>();
        final java.util.IdentityHashMap<dev.fleetrelay.core.model.OutboxItem, List<Integer>> handles =
                new java.util.IdentityHashMap<>();

        TracedStore(Lab lab, Events events, String... ids) {
            super(DispatchStore.of(lab.store));
            this.events = events;
            for (String id : ids) {
                entries.put("mark:" + id, 0);
                entries.put("defer:" + id, 0);
            }
            entries.put("claim", 0);
            exits.putAll(entries);
        }

        private synchronized int enter(String method) {
            return entries.merge(method, 1, Integer::sum);
        }

        private synchronized void exit(String method) {
            exits.merge(method, 1, Integer::sum);
        }

        synchronized void seal() {
            events.add("store-seal", Map.copyOf(entries), Map.copyOf(exits));
            assertThat(entries).isEqualTo(exits);
        }

        @Override
        public List<dev.fleetrelay.core.model.OutboxItem> claimOutbox(int limit) {
            int n = enter("claim");
            events.add("claim-enter", n, limit);
            try {
                var batch = super.claimOutbox(limit);
                synchronized (this) {
                    var rows = new java.util.ArrayList<List<Object>>();
                    for (int i=0; i<batch.size(); i++) {
                        var item = batch.get(i);
                        if (handles.put(item, List.of(n,i)) != null) {
                            throw new IllegalStateException("store reused a retained outbox object");
                        }
                        rows.add(List.of(item.id(),item.publicationFailures()));
                    }
                    events.add("claim-return", n, batch.size(), rows);
                }
                return batch;
            } catch (RuntimeException e) {
                events.add("claim-error", n, diagnostics(e));
                throw e;
            } finally {
                exit("claim");
            }
        }

        @Override
        public void markOutboxPublished(String id, java.time.Instant now) {
            String key = "mark:" + id;
            int n = enter(key);
            events.add("mark-enter", id, n);
            try {
                super.markOutboxPublished(id, now);
                events.add("mark-return", id, n);
            } catch (RuntimeException e) {
                events.add("mark-error", id, n, diagnostics(e));
                throw e;
            } finally {
                exit(key);
            }
        }

        @Override
        public boolean deferOutbox(dev.fleetrelay.core.model.OutboxItem item, Duration delay) {
            String key = "defer:" + item.id();
            int n = enter(key);
            List<Integer> handle;
            synchronized (this) {
                handle = handles.get(item);
            }
            if (handle == null) {
                throw new IllegalStateException("defer did not receive a claimed object");
            }
            events.add("defer-enter", item.id(), n, item.publicationFailures(), delay.toNanos(), handle);
            try {
                boolean changed = super.deferOutbox(item, delay);
                events.add("defer-return", item.id(), n, changed);
                return changed;
            } catch (RuntimeException e) {
                events.add("defer-error", item.id(), n, diagnostics(e));
                throw e;
            } finally {
                exit(key);
            }
        }

        private static List<Map<String,Object>> diagnostics(Throwable error) {
            var pending = new java.util.ArrayDeque<Throwable>();
            var seen = java.util.Collections.newSetFromMap(new java.util.IdentityHashMap<Throwable,Boolean>());
            var chain = new java.util.ArrayList<Map<String,Object>>();
            pending.add(error);
            while (!pending.isEmpty()) {
                var cause = pending.remove();
                if (!seen.add(cause)) {
                    continue;
                }
                var record = new java.util.LinkedHashMap<String,Object>();
                record.put("type", cause.getClass().getName());
                record.put("message", cause.getMessage());
                record.put("stack", java.util.Arrays.stream(cause.getStackTrace()).map(Object::toString).toList());
                if (cause.getCause() != null) {
                    pending.add(cause.getCause());
                }
                if (cause instanceof java.sql.SQLException sql) {
                    record.put("state",sql.getSQLState());
                    if (sql.getNextException() != null) {
                        pending.add(sql.getNextException());
                    }
                }
                if (cause instanceof org.postgresql.util.PSQLException pg && pg.getServerErrorMessage() != null) {
                    var server = pg.getServerErrorMessage();
                    var fields = new java.util.LinkedHashMap<String,String>();
                    fields.put("state",server.getSQLState());
                    fields.put("schema",server.getSchema());
                    fields.put("table",server.getTable());
                    fields.put("constraint",server.getConstraint());
                    fields.put("routine",server.getRoutine());
                    fields.put("detail",server.getDetail());
                    fields.put("context",server.getWhere());
                    record.put("server",fields);
                }
                chain.add(record);
            }
            return chain;
        }
    }

    record Snapshot(long start, long end, java.util.Set<String> published) {}

    private static final class RowObserver implements AutoCloseable {
        final Events events;
        final Thread worker;
        final java.util.List<Snapshot> snapshots = new java.util.concurrent.CopyOnWriteArrayList<>();
        volatile Throwable failure;
        volatile boolean closed;

        RowObserver(Lab lab, Events events, String first, String second) {
            this.events = events;
            worker = Thread.ofVirtual().name("outbox-observer").start(() -> observe(lab,first,second));
        }

        private void observe(Lab lab, String first, String second) {
            String sql = "SELECT outbox_id,published_at IS NOT NULL,publication_failures,next_publish_at::text,"
                    + "created_at::text,statement_timestamp()::text FROM outbox WHERE outbox_id IN (?::uuid,?::uuid) ORDER BY outbox_id";
            try (var connection = lab.store.dataSource().getConnection()) {
                connection.setAutoCommit(true);
                connection.setReadOnly(true);
                connection.setTransactionIsolation(java.sql.Connection.TRANSACTION_READ_COMMITTED);
                try (var setup = connection.createStatement(); var result = setup.executeQuery(
                        "SELECT pg_backend_pid(),current_setting('transaction_isolation'),pg_is_in_recovery()")) {
                    result.next();
                    assertThat(result.getString(2)).isEqualTo("read committed");
                    assertThat(result.getBoolean(3)).isFalse();
                    events.add("observer",result.getInt(1), result.getString(2), result.getBoolean(3),connection.getAutoCommit(),sql);
                }
                try (var statement = connection.prepareStatement(sql)) {
                    statement.setString(1, first);
                    statement.setString(2, second);
                    statement.setQueryTimeout(2);
                    while (!closed) {
                        var rows = new java.util.ArrayList<List<Object>>();
                        var published = new java.util.HashSet<String>();
                        long start = events.add("sql-start");
                        try (var result = statement.executeQuery()) {
                            while (result.next()) {
                                String id = result.getString(1);
                                boolean done = result.getBoolean(2);
                                if (done) {
                                    published.add(id);
                                }
                                rows.add(List.of(id,done,result.getInt(3),result.getString(4),result.getString(5),result.getString(6)));
                            }
                        }
                        long end = events.add("sql", start, rows);
                        assertThat(rows.stream().map(r -> r.getFirst()).toList()).containsExactlyInAnyOrder(first,second);
                        snapshots.add(new Snapshot(start,end,java.util.Set.copyOf(published)));
                        java.util.concurrent.locks.LockSupport.parkNanos(Duration.ofMillis(50).toNanos());
                    }
                }
            } catch (Throwable t) {
                failure = t;
            }
        }

        void check() {
            if (failure != null) {
                throw new AssertionError("outbox observer failed",failure);
            }
        }

        @Override public void close() {
            closed = true;
            java.util.concurrent.locks.LockSupport.unpark(worker);
            join(worker,Duration.ofSeconds(5));
            check();
        }
    }

    @Test
    void frozenCommandsDeferInsideTheTimeoutAndPublishAfterThaw() throws Exception {
        try (Events events = new Events("frozen"); Lab lab = Lab.open(); PrivateRedis redis = PrivateRedis.start();
                dev.fleetrelay.testsupport.FreezingTcpProxy proxy = dev.fleetrelay.testsupport.FreezingTcpProxy.open(
                        new java.net.InetSocketAddress("127.0.0.1", redis.hostPort))) {
            String via = "127.0.0.1:" + proxy.listenAddress().getPort();
            LettuceRedisOps real = new LettuceRedisOps(via);
            var failedRows = java.util.concurrent.ConcurrentHashMap.<String>newKeySet();
            AtomicLong failures = new AtomicLong();
            java.util.List<Long> took = new java.util.concurrent.CopyOnWriteArrayList<>();
            RedisOps timing = new RedisOps() {
                @Override
                public String get(String key) {
                    return real.get(key);
                }

                @Override
                public String xadd(String stream, long maxLen, Map<String, String> fields) {
                    String row = fields.get("event_id");
                    long started = events.add("publish-try", row);
                    try {
                        String message = real.xadd(stream, maxLen, fields);
                        events.add("publish-ok", row, started, message);
                        return message;
                    } catch (RuntimeException e) {
                        long end = events.add("publish-error",row,started,e.getClass().getName());
                        took.add(end - started);
                        failedRows.add(row);
                        failures.incrementAndGet();
                        throw e;
                    }
                }

                @Override
                public void ping() {
                    real.ping();
                }

                @Override
                public void close() {
                    real.close();
                }
            };
            real.ping();
            lab.exec("CREATE TABLE backoff_seen(delta_us bigint)");
            lab.exec("""
                    CREATE FUNCTION record_backoff() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN
                      IF NEW.publication_failures = 1 AND OLD.publication_failures = 0 THEN
                        INSERT INTO backoff_seen(delta_us) VALUES (
                          (EXTRACT(EPOCH FROM (NEW.next_publish_at - clock_timestamp())) * 1000000)::bigint);
                      END IF;
                      RETURN NEW;
                    END $$
                    """);
            lab.exec("CREATE TRIGGER record_backoff BEFORE UPDATE ON outbox "
                    + "FOR EACH ROW EXECUTE FUNCTION record_backoff()");
            String first = insertDue(lab, "frozen-a-" + UUID.randomUUID());
            String second = insertDue(lab, "frozen-b-" + UUID.randomUUID());
            var traced = new TracedStore(lab, events, first, second);
            events.add("targets",first,second);
            try (var samples = new Samples(redis.probe,events); var rows = new RowObserver(lab,events,first,second)) {
                until(System.nanoTime()+Duration.ofSeconds(5).toNanos(), "initial pending rows and direct Redis sample", () -> {
                    rows.check();
                    samples.check();
                    return !rows.snapshots.isEmpty() && !samples.history.isEmpty();
                });
                assertThat(rows.snapshots.getFirst().published()).isEmpty();
                proxy.freeze();
                events.add("freeze");
                try (Support.Loop loop = new Support.Loop(traced, new Support.NoopLead(), timing, 3, () -> {})) {
                    long waited = System.nanoTime() + Duration.ofSeconds(12).toNanos();
                    while (failures.get() < 2 && System.nanoTime() < waited) {
                        Support.sleep(Duration.ofMillis(50));
                    }
                    assertThat(failures.get()).isGreaterThanOrEqualTo(2);
                    assertThat(took).hasSizeGreaterThanOrEqualTo(2);
                    for (int i = 0; i < 2; i++) {
                        assertThat(Duration.ofNanos(took.get(i)))
                                .isBetween(Duration.ofMillis(1500), Duration.ofMillis(3000));
                    }
                    Long delta = lab.jdbc.sql("SELECT delta_us FROM backoff_seen LIMIT 1").query(Long.class).optional()
                            .orElse(null);
                    assertThat(delta).isNotNull();
                    assertThat(delta).isBetween(499_000L, 1_000_000L);
                    assertThat(failedRows).containsExactlyInAnyOrder(first,second);
                    events.add("first-backoff-us",delta);
                    until(waited, "both frozen rows durably deferred", () -> lab.jdbc.sql(
                            "SELECT count(*) FROM outbox WHERE publication_failures > 0 AND published_at IS NULL "
                            + "AND outbox_id IN (?::uuid,?::uuid)").param(first).param(second).query(Integer.class).single()==2);
                    proxy.thaw();
                    long thawed = events.add("thawed");
                    samples.wake();
                    java.util.concurrent.locks.LockSupport.unpark(rows.worker);
                    until(thawed+Duration.ofSeconds(8).toNanos(), "fresh confirmation of both publications", () -> {
                        rows.check();
                        samples.check();
                        return rows.snapshots.stream().anyMatch(r -> r.start()>=thawed && r.published().size()==2);
                    });
                    long confirmed = rows.snapshots.stream().filter(r -> r.start()>=thawed && r.published().size()==2)
                            .findFirst().orElseThrow().end();
                    assertThat(confirmed-thawed).isLessThan(Duration.ofSeconds(8).toNanos());
                    samples.wake();
                    until(System.nanoTime()+Duration.ofSeconds(3).toNanos(),"post-confirmation CLIENT LIST",
                            () -> !samples.since(confirmed).isEmpty());
                    assertThat(samples.history).allMatch(r -> r.clients().dispatcherIds().size()<=1);
                    // The ordinary dispatcher and both observers run independently up to this point.
                    rows.close();
                    samples.close();
                    events.add("observations-ended");
                }
                traced.seal();
            }
        }
    }

    private static String insertDue(Lab lab, String key) {
        String id = UUID.randomUUID().toString();
        lab.exec("INSERT INTO outbox(outbox_id,aggregate_id,kind,payload,business_key) "
                + "VALUES(?::uuid,?, 'lease.changed','{}',?)", id, key, key);
        return id;
    }

    private static void assertPublished(Lab lab, String id, Duration bound) {
        long end = System.nanoTime() + bound.toNanos();
        while (System.nanoTime() < end) {
            Boolean published = lab.jdbc.sql("SELECT published_at IS NOT NULL FROM outbox WHERE outbox_id=?::uuid")
                    .param(id).query(Boolean.class).single();
            if (Boolean.TRUE.equals(published)) {
                return;
            }
            Support.sleep(Duration.ofMillis(50));
        }
        throw new AssertionError("row " + id + " stayed unpublished");
    }
}
