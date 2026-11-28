package dev.fleetrelay.gateway.ws;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.gateway.connect.ControlClient.ControlCallException;
import dev.fleetrelay.relay.SlowConsumerException;
import dev.fleetrelay.runtime.Ctx;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/**
 * Go {@code watchCommand} (main.go:320-350): a GET error continues; a change is pushed with the GET's device_id;
 * a failed push returns at once with no further GET; the bearer is the token captured at start (A4, §15.17).
 */
@Timeout(30)
class WatchLoopTest {

    static String command(String id, String device, String status, String expires) {
        return "{\"command_id\":\"" + id + "\",\"idempotency_key\":\"k\",\"operator_id\":\"dev-operator\","
                + "\"device_id\":\"" + device + "\",\"device_sequence\":1,\"lease_id\":\"l\",\"lease_epoch\":1,"
                + "\"command_type\":\"PAUSE_TASK\",\"payload\":{},\"delivery_policy\":\"QUEUE_UNTIL\","
                + "\"expires_at\":\"" + expires + "\",\"status\":\"" + status + "\","
                + "\"created_at\":\"2030-01-01T00:00:00Z\",\"updated_at\":\"2030-01-01T00:00:00Z\"}";
    }

    static Command parse(String json) {
        return GoJson.read(json, Command.class);
    }

    /** GETs answer from a script; null means a 500, "transport" a transport error. */
    static class Script implements ConsoleControl {
        final List<String> answers;
        final AtomicInteger gets = new AtomicInteger();
        final List<String> bearers = Collections.synchronizedList(new ArrayList<>());

        Script(List<String> answers) {
            this.answers = answers;
        }

        @Override
        public <T> T post(Ctx ctx, String path, byte[] body, String actorId, String actorRole, Class<T> type) {
            throw new AssertionError("no POST");
        }

        @Override
        @SuppressWarnings("unchecked")
        public <T> T get(Ctx ctx, String path, String bearerToken, Class<T> type) {
            bearers.add(bearerToken);
            int n = gets.getAndIncrement();
            String answer = answers.get(Math.min(n, answers.size() - 1));
            if (answer == null) {
                throw new ControlCallException("control-api 500 Internal Server Error: boom");
            }
            if (answer.equals("transport")) {
                throw new ControlCallException("Get \"http://x/v1/commands/c\": connection refused");
            }
            return (T) parse(answer);
        }
    }

    @Test
    void getErrorsContinueAndThePushCarriesTheGetsDeviceId() throws Exception {
        String far = "2031-01-01T00:00:00Z";
        Script script = new Script(java.util.Arrays.asList(
                null,
                "transport",
                command("c", "device-from-get", "DISPATCHED", far),
                command("c", "device-from-get", "DISPATCHED", far)));
        List<String> pushed = Collections.synchronizedList(new ArrayList<>());
        Ctx ctx = Ctx.background().withCancel();
        WatchLoop loop = new WatchLoop(frame -> pushed.add(new String(frame, StandardCharsets.UTF_8)), script, ctx,
                "dev-operator-token", parse(command("c", "device-from-request", "PENDING_TRANSPORT", far)));
        Thread t = Thread.ofVirtual().start(loop);
        long deadline = System.nanoTime() + Duration.ofSeconds(5).toNanos();
        while (script.gets.get() < 6 && System.nanoTime() < deadline) {
            Thread.sleep(20);
        }
        ctx.cancel();
        t.join(Duration.ofSeconds(2));
        assertTrue(script.gets.get() >= 6, "polling continued after two GET errors: " + script.gets.get());
        assertEquals(1, pushed.size(), pushed.toString());
        assertTrue(pushed.get(0).startsWith("{\"device_id\":\"device-from-get\","), pushed.get(0));
        assertTrue(pushed.get(0).contains("\"status\":\"DISPATCHED\""));
    }

    @Test
    void aFailedPushStopsTheWatcherWithNoFurtherGet() throws Exception {
        String far = "2031-01-01T00:00:00Z";
        Script script = new Script(List.of(command("c", "d", "DISPATCHED", far)));
        AtomicInteger pushes = new AtomicInteger();
        WatchLoop loop = new WatchLoop(frame -> {
            pushes.incrementAndGet();
            throw new SlowConsumerException();
        }, script, Ctx.background().withCancel(), "t", parse(command("c", "d", "PENDING_TRANSPORT", far)));
        Thread t = Thread.ofVirtual().start(loop);
        t.join(Duration.ofSeconds(3));
        assertTrue(!t.isAlive(), "watcher returned");
        assertEquals(1, pushes.get());
        int gets = script.gets.get();
        Thread.sleep(600);
        assertEquals(1, gets);
        assertEquals(gets, script.gets.get());
    }

    @Test
    void zeroExpiryReturnsAtOnceAndTerminalStops() throws Exception {
        Script script = new Script(List.of(command("c", "d", "SUCCEEDED", "2031-01-01T00:00:00Z")));
        WatchLoop zero = new WatchLoop(frame -> true, script, Ctx.background().withCancel(), "t",
                parse(command("c", "d", "PENDING_TRANSPORT", "0001-01-01T00:00:00Z")));
        Thread t = Thread.ofVirtual().start(zero);
        t.join(Duration.ofSeconds(1));
        assertTrue(!t.isAlive());
        assertEquals(0, script.gets.get());
        List<byte[]> pushed = new ArrayList<>();
        WatchLoop terminal = new WatchLoop(frame -> pushed.add(frame), script, Ctx.background().withCancel(), "t",
                parse(command("c", "d", "PENDING_TRANSPORT", "2031-01-01T00:00:00Z")));
        Thread u = Thread.ofVirtual().start(terminal);
        u.join(Duration.ofSeconds(2));
        assertTrue(!u.isAlive());
        assertEquals(1, pushed.size());
        assertEquals(1, script.gets.get());
    }

    /** The deadline is expires_at + 10 s, checked between GETs (main.go:323, 332-333). */
    @Test
    void deadlineStopsAWatcherThatNeverSeesATerminalStatus() throws Exception {
        String far = "2031-01-01T00:00:00Z";
        Script script = new Script(List.of(command("c", "d", "PENDING_TRANSPORT", far)));
        String expires = java.time.Instant.now().minusMillis(9_500).toString();
        WatchLoop loop = new WatchLoop(frame -> true, script, Ctx.background().withCancel(), "t",
                parse(command("c", "d", "PENDING_TRANSPORT", expires)));
        long t0 = System.nanoTime();
        Thread t = Thread.ofVirtual().start(loop);
        t.join(Duration.ofSeconds(3));
        long took = System.nanoTime() - t0;
        assertTrue(!t.isAlive(), "watcher returned at its deadline");
        assertTrue(took >= Duration.ofMillis(300).toNanos() && took < Duration.ofMillis(1500).toNanos(),
                "returned near expires_at + 10 s: " + took / 1_000_000 + " ms");
        assertTrue(script.gets.get() <= 3, "GETs before the deadline: " + script.gets.get());
    }

    /** One GET per 200 ms tick (time.NewTicker(200 * time.Millisecond)); the first tick is at 200 ms. */
    @Test
    void pollsEvery200Milliseconds() throws Exception {
        String far = "2031-01-01T00:00:00Z";
        List<Long> at = Collections.synchronizedList(new ArrayList<>());
        long[] t0 = new long[1];
        Script script = new Script(List.of(command("c", "d", "PENDING_TRANSPORT", far))) {
            @Override
            public <T> T get(Ctx ctx, String path, String bearerToken, Class<T> type) {
                at.add((System.nanoTime() - t0[0]) / 1_000_000);
                return super.get(ctx, path, bearerToken, type);
            }
        };
        Ctx ctx = Ctx.background().withCancel();
        WatchLoop loop = new WatchLoop(frame -> true, script, ctx, "t",
                parse(command("c", "d", "PENDING_TRANSPORT", far)));
        // The reference time is taken after the script, the command and the loop are built (cold-start work such as
        // Jackson's first use must not shift the tick times), right before the loop starts.
        t0[0] = System.nanoTime();
        Thread t = Thread.ofVirtual().start(loop);
        Thread.sleep(1100);
        ctx.cancel();
        t.join(Duration.ofSeconds(2));
        assertEquals(5, at.size(), "GETs at 200, 400, 600, 800 and 1000 ms: " + at);
        for (int k = 0; k < at.size(); k++) {
            long expected = 200L * (k + 1);
            assertTrue(Math.abs(at.get(k) - expected) <= 60, "GET " + (k + 1) + " at " + at.get(k) + " ms: " + at);
        }
    }

    /** No watcher starts when the created command is already UI-terminal (main.go:443). */
    @Test
    void noWatcherForACommandCreatedTerminal() throws Exception {
        String far = "2031-01-01T00:00:00Z";
        List<String> getLog = Collections.synchronizedList(new ArrayList<>());
        ConsoleControl control = new ConsoleControl() {
            @Override
            @SuppressWarnings("unchecked")
            public <T> T post(Ctx ctx, String path, byte[] body, String actorId, String actorRole, Class<T> type) {
                return (T) parse(command("c1", "d", "SUCCEEDED", far));
            }

            @Override
            public <T> T get(Ctx ctx, String path, String bearerToken, Class<T> type) {
                getLog.add(path);
                throw new AssertionError("no GET expected");
            }
        };
        ConsoleSession session = new ConsoleSession("terminal", new EnvelopeReplayTest.NoSink(), control,
                "dev-operator-token", "dev-viewer-token");
        try {
            session.handle(WsLab.auth("dev-operator-token").getBytes(StandardCharsets.UTF_8));
            session.handle(WsLab.command("d").getBytes(StandardCharsets.UTF_8));
            Thread.sleep(600);
            assertTrue(session.watcherThreads().isEmpty());
            assertEquals(List.of(), getLog);
        } finally {
            session.closed();
        }
    }

    /** A4: a watcher keeps the bearer it started with; a command after the re-auth uses the viewer's. */
    @Test
    void watcherKeepsItsTokenAcrossReauth() throws Exception {
        String far = "2031-01-01T00:00:00Z";
        List<String> getLog = Collections.synchronizedList(new ArrayList<>());
        AtomicInteger created = new AtomicInteger();
        ConsoleControl control = new ConsoleControl() {
            @Override
            @SuppressWarnings("unchecked")
            public <T> T post(Ctx ctx, String path, byte[] body, String actorId, String actorRole, Class<T> type) {
                return (T) parse(command("c" + created.incrementAndGet(), "d", "PENDING_TRANSPORT", far));
            }

            @Override
            @SuppressWarnings("unchecked")
            public <T> T get(Ctx ctx, String path, String bearerToken, Class<T> type) {
                getLog.add(path + " " + bearerToken);
                return (T) parse(command(path.substring(path.lastIndexOf('/') + 1), "d", "PENDING_TRANSPORT", far));
            }
        };
        ConsoleSession session = new ConsoleSession("a4", new EnvelopeReplayTest.NoSink(), control,
                "dev-operator-token", "dev-viewer-token");
        try {
            session.handle(WsLab.auth("dev-operator-token").getBytes(StandardCharsets.UTF_8));
            session.handle(WsLab.command("d").getBytes(StandardCharsets.UTF_8));
            Thread.sleep(500);
            session.handle(WsLab.auth("dev-viewer-token").getBytes(StandardCharsets.UTF_8));
            session.handle(WsLab.command("d").getBytes(StandardCharsets.UTF_8));
            Thread.sleep(700);
        } finally {
            session.closed();
        }
        List<String> first = getLog.stream().filter(l -> l.startsWith("/v1/commands/c1 ")).toList();
        List<String> second = getLog.stream().filter(l -> l.startsWith("/v1/commands/c2 ")).toList();
        assertTrue(first.size() >= 4, getLog.toString());
        assertTrue(second.size() >= 2, getLog.toString());
        assertTrue(first.stream().allMatch(l -> l.endsWith(" dev-operator-token")), first.toString());
        assertTrue(second.stream().allMatch(l -> l.endsWith(" dev-viewer-token")), second.toString());
    }
}
