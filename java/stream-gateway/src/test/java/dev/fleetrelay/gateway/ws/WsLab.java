package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.HttpStub;
import dev.fleetrelay.gateway.support.HttpStub.ConsoleRequest;
import dev.fleetrelay.gateway.support.HttpStub.ConsoleResponse;
import dev.fleetrelay.gateway.support.RawWs;
import java.io.IOException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Function;

/** Shared helpers for the console ITs: a scripted control-api and frame helpers. */
final class WsLab {

    static final String FAR = "2031-01-01T00:00:00Z";

    private WsLab() {}

    static int port() {
        return GatewayLab.current.httpPort;
    }

    static HttpStub stub() {
        return GatewayLab.current.stub;
    }

    /** Scripted control-api: leases and commands succeed; GET /v1/commands/{id} answers from {@code statuses}. */
    static class Console implements Function<ConsoleRequest, ConsoleResponse> {
        final AtomicInteger commands = new AtomicInteger();
        final Map<String, Function<Integer, String>> statuses = new ConcurrentHashMap<>();
        final Map<String, AtomicInteger> gets = new ConcurrentHashMap<>();
        volatile String createStatus = "PENDING_TRANSPORT";
        volatile String commandDevice = "vac-1";
        volatile String payloadPad = "";
        volatile Function<Integer, String> defaultStatus = n -> "PENDING_TRANSPORT";
        volatile String devicesBody = "{\"devices\":[]}";
        volatile long getDelayMs;
        volatile RuntimeException throwOnPost;
        /** Appended after every 2xx JSON body (Go's Decoder reads only the first value). */
        volatile String trailing = "";
        /** POST answers are the JSON literal null (Go decodes the zero value). */
        volatile boolean nullBodies;
        /** POST answers are a null body cut short: Content-Length over-declared, then the connection drops. */
        volatile boolean nullBodiesTruncated;
        /** GET /v1/devices body chars are sent as raw bytes (invalid UTF-8 rows). */
        volatile boolean devicesLatin1;
        /** POST /v1/commands answers over-declare Content-Length and keep the connection open this long. */
        volatile long commandHoldAfterMs;

        @Override
        public ConsoleResponse apply(ConsoleRequest request) {
            String path = request.path();
            if ("POST".equals(request.method()) && nullBodiesTruncated) {
                return new ConsoleResponse(201, "Created", "null", 0, false, false, 10, 300);
            }
            if ("POST".equals(request.method()) && nullBodies) {
                return ConsoleResponse.ok(201, "null");
            }
            if ("POST".equals(request.method()) && path.equals("/v1/leases/acquire")) {
                return ConsoleResponse.ok(201, "{\"lease_id\":\"lease-1\",\"device_id\":\"vac-1\",\"operator_id\":\""
                        + request.headers().getOrDefault("x-fleetrelay-actor-id", "")
                        + "\",\"lease_epoch\":1,\"expires_at\":\"" + FAR + "\",\"status\":\"ACTIVE\"}" + trailing);
            }
            if ("POST".equals(request.method()) && path.equals("/v1/commands")) {
                String id = "cmd-" + commands.incrementAndGet();
                if (commandHoldAfterMs > 0) {
                    return new ConsoleResponse(201, "Created", command(id, createStatus), 0, false, false, 100,
                            commandHoldAfterMs);
                }
                return ConsoleResponse.ok(201, command(id, createStatus) + trailing);
            }
            if ("GET".equals(request.method()) && path.equals("/v1/devices")) {
                if (devicesLatin1) {
                    return new ConsoleResponse(200, "OK", devicesBody, 0, false, true, 0, 0);
                }
                return ConsoleResponse.ok(200, devicesBody + trailing);
            }
            if ("GET".equals(request.method()) && path.startsWith("/v1/commands/")) {
                String id = path.substring("/v1/commands/".length());
                int n = gets.computeIfAbsent(id, k -> new AtomicInteger()).incrementAndGet();
                String status = statuses.getOrDefault(id, defaultStatus).apply(n);
                if (status == null) {
                    return ConsoleResponse.error(500, "Internal Server Error", "boom\n");
                }
                return new ConsoleResponse(200, "OK", command(id, status), getDelayMs, false);
            }
            return null;
        }

        String command(String id, String status) {
            return "{\"command_id\":\"" + id + "\",\"idempotency_key\":\"k-" + id + "\",\"operator_id\":\"dev-operator\","
                    + "\"device_id\":\"" + commandDevice + "\",\"device_sequence\":1,\"lease_id\":\"lease-1\","
                    + "\"lease_epoch\":1,\"command_type\":\"PAUSE_TASK\",\"payload\":{\"pad\":\"" + pad(id) + "\"},"
                    + "\"delivery_policy\":\"QUEUE_UNTIL\",\"expires_at\":\"" + FAR + "\",\"status\":\"" + status
                    + "\",\"created_at\":\"" + FAR + "\",\"updated_at\":\"" + FAR + "\"}";
        }

        /** Payload filler for a command answer; tests override it. */
        String pad(String id) {
            return payloadPad;
        }

        long getsFor(String id) {
            AtomicInteger n = gets.get(id);
            return n == null ? 0 : n.get();
        }
    }

    static Console install() {
        Console console = new Console();
        stub().reset();
        stub().console = console;
        return console;
    }

    static String auth(String token) {
        return "{\"schema_version\":1,\"type\":\"authenticate\",\"payload\":{\"token\":\"" + token + "\"}}";
    }

    static String lease(String device) {
        return "{\"schema_version\":1,\"type\":\"lease.acquire\",\"device_id\":\"" + device
                + "\",\"payload\":{\"ttl_seconds\":30}}";
    }

    static String command(String device) {
        return "{\"schema_version\":1,\"type\":\"command.request\",\"device_id\":\"" + device
                + "\",\"payload\":{\"command_type\":\"PAUSE_TASK\",\"idempotency_key\":\"k\"}}";
    }

    /** Reads the next data message (text), failing on close/EOF/timeout. */
    static String next(RawWs ws, int timeoutMs) throws IOException {
        RawWs.Message m = ws.message(timeoutMs);
        if (m.opcode() != 1) {
            throw new AssertionError("expected a text message, got opcode " + m.opcode() + " end=" + m.end()
                    + (m.isClose() ? " close=" + m.closeCode() + " " + m.closeReason() : ""));
        }
        return m.text();
    }

    /** Collects text messages until {@code quiet} passes with nothing new. */
    static List<String> drain(RawWs ws, Duration quiet) throws IOException {
        List<String> out = new ArrayList<>();
        while (true) {
            RawWs.Message m = ws.message((int) quiet.toMillis());
            if (m.opcode() != 1) {
                return out;
            }
            out.add(m.text());
        }
    }

    static ConsoleSession onlySession() {
        long deadline = System.nanoTime() + Duration.ofSeconds(5).toNanos();
        while (System.nanoTime() < deadline) {
            Map<String, ConsoleSession> live = ConsoleHooks.live();
            if (live.size() == 1) {
                return live.values().iterator().next();
            }
            try {
                Thread.sleep(10);
            } catch (InterruptedException e) {
                throw new AssertionError(e);
            }
        }
        throw new AssertionError("expected exactly one live console session, got " + ConsoleHooks.live().size());
    }

    static void awaitNoSessions(Duration bound) {
        GatewayLab.waitUntil(bound, () -> ConsoleHooks.live().isEmpty(), "no live console sessions");
    }

    /** Joins every session thread and waits for every watcher; true when all ended within {@code bound}. */
    static boolean threadsEnded(ConsoleSession session, Duration bound) throws InterruptedException {
        long deadline = System.nanoTime() + bound.toNanos();
        List<Thread> threads = new ArrayList<>(session.watcherThreads());
        if (session.writerThread() != null) {
            threads.add(session.writerThread());
        }
        for (Thread t : threads) {
            long left = deadline - System.nanoTime();
            if (left > 0) {
                t.join(Duration.ofNanos(left));
            }
            if (t.isAlive()) {
                return false;
            }
        }
        // Platform mode: watchers are tasks, not threads; wait until none is live (always zero in the default mode).
        while (session.liveWatchers() != 0) {
            if (deadline - System.nanoTime() <= 0) {
                return false;
            }
            Thread.sleep(5);
        }
        return true;
    }
}
