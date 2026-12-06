package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.config.ListenAddress;
import dev.fleetrelay.core.Store;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.memory.MemoryStore;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.core.model.Role;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Proxy;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Consumer;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

/**
 * AM16: store-backed routes run under a bound counted from the start of the handler; on expiry only that request's
 * thread is interrupted, and the bound is disarmed with the flag cleared before the response is written.
 */
class StoreBoundTest {

    static final String VIEW = "Authorization: Bearer dev-viewer-token";
    static final String OP = "Authorization: Bearer dev-operator-token";
    static final String INT = "X-FleetRelay-Internal-Token: dev-internal-only";

    private final List<Boolean> flagsAtWrite = new CopyOnWriteArrayList<>();

    @AfterEach
    void reset() {
        System.clearProperty(ControlRouter.STORE_BOUND_PROPERTY);
        ControlRouter.writeObserver = null;
    }

    private ControlApiApplication.Running start(Store store, long boundMillis) {
        System.setProperty(ControlRouter.STORE_BOUND_PROPERTY, Long.toString(boundMillis));
        ControlRouter.writeObserver = flagsAtWrite::add;
        return RawHttp.start(store, null);
    }

    /** An interruptible store wait that behaves like PostgresStore.guard: the flag is restored before it throws. */
    static void interruptibleWait(long millis) {
        try {
            Thread.sleep(millis);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("store call cancelled", e);
        }
    }

    @Test
    void defaultBoundIs35Seconds() {
        System.clearProperty(ControlRouter.STORE_BOUND_PROPERTY);
        assertThat(ControlRouter.STORE_BOUND).isEqualTo(Duration.ofSeconds(35));
        ControlRouter router = new ControlRouter(new Wiring(new MemoryStore(), null, null, RawHttp.DEV_TOKENS,
                ListenAddress.parse("127.0.0.1:0")));
        assertThat(router.storeBound()).isEqualTo(Duration.ofSeconds(35));
        assertThat(ControlRouter.boundedRoute(ControlHttp.DEVICES)).isTrue();
        assertThat(ControlRouter.boundedRoute(ControlHttp.COMMANDS)).isTrue();
        for (String p : new String[] {ControlHttp.SESSIONS, ControlHttp.LEASES, ControlHttp.COMMAND,
            ControlHttp.DISPATCHED, ControlHttp.ACK, ControlHttp.HEALTHZ, ControlHttp.READYZ, ControlHttp.METRICS}) {
            assertThat(ControlRouter.boundedRoute(p)).as(p).isFalse();
        }
    }

    /**
     * A store call blocked past the bound is interrupted: 500 internal error. A second GET /v1/devices that is inside
     * its own store call when the first bound fires (asserted) is not interrupted and finishes with the same 200 body
     * as a baseline read taken before the counter is armed. When that 500 has been received, the only timer entry left
     * is the second request's own bound, and the second call returns within 900 ms of entering the store, before that
     * bound (1 s from its handler start) can fire. The stub restores the flag as the real store does (R7-4), so a
     * clear flag at the write is disarm's doing.
     */
    @Test
    void blockedStoreCallFailsAtTheBoundAndOnlyItsThreadIsInterrupted() throws Exception {
        List<Thread> interrupted = new CopyOnWriteArrayList<>();
        AtomicReference<Thread> blockedThread = new AtomicReference<>();
        AtomicLong firedAt = new AtomicLong();
        AtomicLong otherIn = new AtomicLong();
        AtomicLong otherOut = new AtomicLong();
        AtomicBoolean otherInterrupted = new AtomicBoolean();
        AtomicBoolean count = new AtomicBoolean();
        AtomicInteger calls = new AtomicInteger();
        AtomicInteger pendingAtOther = new AtomicInteger(-1);
        AtomicBoolean firstSeenInTime = new AtomicBoolean();
        CountDownLatch firstReceived = new CountDownLatch(1);
        MemoryStore memory = new MemoryStore();
        Store store = ControlHttpContractTest.intercept(memory, "listDevices", args -> {
            if (!count.get()) {
                return memory.listDevices();
            }
            if (calls.incrementAndGet() == 1) {
                blockedThread.set(Thread.currentThread());
                try {
                    Thread.sleep(10_000);
                } catch (InterruptedException e) {
                    firedAt.set(System.nanoTime());
                    interrupted.add(Thread.currentThread());
                    Thread.currentThread().interrupt();
                    throw new IllegalStateException("store call cancelled", e);
                }
                return List.of();
            }
            otherIn.set(System.nanoTime());
            try {
                // The first bound is disarmed before its 500 is written. Waiting until that 500 is received puts
                // the pending() sample after that disarm, and 900 ms is inside the second request's own 1 s bound.
                firstSeenInTime.set(firstReceived.await(900, TimeUnit.MILLISECONDS));
            } catch (InterruptedException e) {
                otherInterrupted.set(true);
                Thread.currentThread().interrupt();
                throw new IllegalStateException(e);
            }
            pendingAtOther.set(ControlRouter.StoreBound.pending());
            otherOut.set(System.nanoTime());
            return memory.listDevices();
        });
        try (ControlApiApplication.Running app = start(store, 1000)) {
            RawHttp.Response baseline = RawHttp.get(app.port(), "/v1/devices", VIEW);
            count.set(true);
            AtomicReference<RawHttp.Response> other = new AtomicReference<>();
            Thread second = Thread.ofVirtual().start(() -> {
                try {
                    Thread.sleep(600);
                    other.set(RawHttp.get(app.port(), "/v1/devices", VIEW));
                } catch (Exception e) {
                    throw new IllegalStateException(e);
                }
            });
            long started = System.nanoTime();
            RawHttp.Response r;
            long millis;
            try {
                r = RawHttp.get(app.port(), "/v1/devices", VIEW);
                millis = Duration.ofNanos(System.nanoTime() - started).toMillis();
            } finally {
                firstReceived.countDown();
            }
            second.join(5000);
            assertThat(r.status()).isEqualTo(500);
            assertThat(r.text()).isEqualTo("{\"error\":\"internal error\"}\n");
            assertThat(millis).isBetween(950L, 4000L);
            assertThat(interrupted).containsExactly(blockedThread.get());
            assertThat(otherIn.get()).as("the second request was in its store call when the bound fired")
                    .isPositive().isLessThan(firedAt.get());
            // otherInterrupted == false is what shows the second request's own bound never fired on its thread.
            assertThat(otherInterrupted).as("the other request's thread").isFalse();
            assertThat(firstSeenInTime).as("first 500 not received within 900 ms of the second call").isTrue();
            assertThat(otherOut.get()).isGreaterThan(firedAt.get());
            assertThat(other.get().status()).isEqualTo(200);
            assertThat(other.get().text()).isEqualTo(baseline.text());
            assertThat(pendingAtOther.get()).as("only the second request's bound is still armed").isEqualTo(1);
            // Capped by the 900 ms await above, so this is a sanity check; the interrupt flag above is the proof.
            assertThat(Duration.ofNanos(otherOut.get() - otherIn.get()).toMillis())
                    .as("the second call returned before its own bound").isLessThanOrEqualTo(900L);
            assertThat(flagsAtWrite).isNotEmpty().containsOnly(false);
        }
    }

    /**
     * A store call that ignores the interrupt and returns after the bound: the flag the bound set is cleared before
     * the response is written, and the next request on the same keep-alive connection is answered normally.
     */
    @Test
    void lateInterruptIsClearedBeforeTheWriteAndTheConnectionStaysUsable() throws Exception {
        AtomicBoolean first = new AtomicBoolean(true);
        AtomicBoolean flagSeenInStore = new AtomicBoolean();
        Store store = ControlHttpContractTest.intercept(new MemoryStore(), "listDevices", args -> {
            if (first.getAndSet(false)) {
                long until = System.nanoTime() + Duration.ofMillis(700).toNanos();
                while (System.nanoTime() < until) {
                    Thread.onSpinWait();
                }
                flagSeenInStore.set(Thread.currentThread().isInterrupted());
            }
            return List.of();
        });
        try (ControlApiApplication.Running app = start(store, 300);
                RawHttp.Conn conn = new RawHttp.Conn(app.port())) {
            byte[] get = RawHttp.request("GET", "/v1/devices", (byte[]) null, VIEW);
            conn.send(get);
            RawHttp.Response r = conn.read("GET");
            assertThat(flagSeenInStore).as("the bound fired during the store call").isTrue();
            assertThat(r.status()).isEqualTo(200);
            assertThat(r.text()).isEqualTo("{\"devices\":[]}\n");
            assertThat(r.close()).isFalse();
            conn.send(get);
            RawHttp.Response next = conn.read("GET");
            assertThat(next.status()).isEqualTo(200);
            assertThat(next.text()).isEqualTo("{\"devices\":[]}\n");
            conn.send(RawHttp.request("GET", "/healthz", (byte[]) null));
            assertThat(conn.read("GET").text()).isEqualTo("{\"status\":\"ok\"}\n");
            assertThat(flagsAtWrite).hasSize(3).containsOnly(false);
        }
    }

    /**
     * R7-3: a bound that is still pending when the response is written never fires. The write is held 700 ms past a
     * 300 ms bound: the thread is never interrupted (an interruptible sleep in the held write would end early), and
     * the next request on the same keep-alive connection is served.
     */
    @Test
    void pendingBoundNeverFiresDuringOrAfterTheWrite() throws Exception {
        AtomicBoolean held = new AtomicBoolean();
        List<Boolean> interruptedDuringHold = new CopyOnWriteArrayList<>();
        try (ControlApiApplication.Running app = start(new MemoryStore(), 300);
                RawHttp.Conn conn = new RawHttp.Conn(app.port())) {
            Consumer<Boolean> hold = flag -> {
                flagsAtWrite.add(flag);
                if (!held.getAndSet(true)) {
                    try {
                        Thread.sleep(700);
                        interruptedDuringHold.add(Thread.currentThread().isInterrupted());
                    } catch (InterruptedException e) {
                        interruptedDuringHold.add(true);
                    }
                }
            };
            ControlRouter.writeObserver = hold;
            byte[] get = RawHttp.request("GET", "/v1/devices", (byte[]) null, VIEW);
            conn.send(get);
            RawHttp.Response r = conn.read("GET");
            assertThat(r.status()).isEqualTo(200);
            assertThat(interruptedDuringHold).containsExactly(false);
            Thread.sleep(500); // past the bound again, with the connection idle
            conn.send(get);
            RawHttp.Response next = conn.read("GET");
            assertThat(next.status()).isEqualTo(200);
            assertThat(next.close()).isFalse();
            assertThat(flagsAtWrite).hasSize(2).containsOnly(false);
            assertThat(ControlRouter.StoreBound.pending()).isZero();
        }
    }

    /**
     * R7-1: a disarmed bound leaves nothing on the timer queue. After 2000 completed store-route requests at the
     * default 35 s bound, no timer entry is left (with cancelled tasks kept until their delay, 2000 would remain).
     */
    @Test
    void disarmedBoundsLeaveNoTimerEntries() throws Exception {
        System.clearProperty(ControlRouter.STORE_BOUND_PROPERTY);
        try (ControlApiApplication.Running app = RawHttp.start(new MemoryStore(), null);
                RawHttp.Conn conn = new RawHttp.Conn(app.port())) {
            byte[] get = RawHttp.request("GET", "/v1/devices", (byte[]) null, VIEW);
            byte[] forbidden = RawHttp.request("GET", "/v1/devices", (byte[]) null);
            for (int i = 0; i < 1000; i++) {
                conn.send(get);
                assertThat(conn.read("GET").status()).isEqualTo(200);
                conn.send(forbidden);
                assertThat(conn.read("GET").status()).isEqualTo(403);
            }
            assertThat(ControlRouter.StoreBound.pending()).isZero();
        }
    }

    /**
     * R7-6: a bound that fires while Tomcat is still reading a slow request body is swallowed by Tomcat's read; the
     * bound keeps interrupting every REINTERRUPT until it is disarmed, so the store call that follows is still
     * bounded: 500 about one REINTERRUPT after the body arrives.
     */
    @Test
    void boundSpentInASlowBodyStillReachesTheStoreCall() throws Exception {
        AtomicBoolean storeInterrupted = new AtomicBoolean();
        Store store = ControlHttpContractTest.intercept(new MemoryStore(), "createCommand", args -> {
            try {
                interruptibleWait(10_000);
            } catch (IllegalStateException e) {
                storeInterrupted.set(true);
                throw e;
            }
            return null;
        });
        try (ControlApiApplication.Running app = start(store, 300);
                RawHttp.Conn conn = new RawHttp.Conn(app.port())) {
            String body = "{\"device_id\":\"slow\",\"lease_id\":\"lease-1\",\"idempotency_key\":\"k\","
                    + "\"command_type\":\"PAUSE_TASK\",\"delivery_policy\":\"QUEUE_UNTIL\","
                    + "\"expires_at\":\"2030-01-01T00:00:00Z\"}";
            byte[] head = ("POST /v1/commands HTTP/1.1\r\nHost: x\r\n" + OP + "\r\nContent-Type: application/json\r\n"
                    + "Content-Length: " + body.length() + "\r\n\r\n" + body.substring(0, 10))
                    .getBytes(StandardCharsets.US_ASCII);
            long started = System.nanoTime();
            conn.send(head);
            Thread.sleep(800); // the 300 ms bound fires inside Tomcat's body read
            conn.send(body.substring(10).getBytes(StandardCharsets.US_ASCII));
            RawHttp.Response r = conn.read("POST");
            long millis = Duration.ofNanos(System.nanoTime() - started).toMillis();
            assertThat(r.status()).isEqualTo(500);
            assertThat(r.text()).isEqualTo("{\"error\":\"internal error\"}\n");
            assertThat(storeInterrupted).isTrue();
            assertThat(millis).as("about one REINTERRUPT after the bound").isBetween(1100L, 4000L);
            assertThat(flagsAtWrite).containsOnly(false);
            assertThat(ControlRouter.StoreBound.REINTERRUPT).isEqualTo(Duration.ofSeconds(1));
        }
    }

    /**
     * V8-RACE-1 / R8-5: expire against disarm under a 1 ms bound. 64 keep-alive connections x 2000 GET /v1/devices
     * against a store stub with a short real wait (parkNanos, which an interrupt ends early without clearing the
     * flag). Every reply is 200 and keeps the connection, no write sees the flag, and no timer entry is left within 5 s
     * of the last reply. A re-interrupt loop that survived its disarm (expire ignoring done, or disarm not setting
     * done) stays on the queue.
     */
    @Test
    void expireAndDisarmRaceLeavesNothingBehind() throws Exception {
        Store store = ControlHttpContractTest.intercept(new MemoryStore(), "listDevices", args -> {
            java.util.concurrent.locks.LockSupport.parkNanos(100_000);
            return List.of();
        });
        java.util.concurrent.ConcurrentHashMap<String, java.util.concurrent.atomic.LongAdder> statuses =
                new java.util.concurrent.ConcurrentHashMap<>();
        java.util.concurrent.atomic.LongAdder flagged = new java.util.concurrent.atomic.LongAdder();
        java.util.concurrent.atomic.LongAdder writes = new java.util.concurrent.atomic.LongAdder();
        System.setProperty(ControlRouter.STORE_BOUND_PROPERTY, "1");
        ControlRouter.writeObserver = f -> {
            writes.increment();
            if (f) {
                flagged.increment();
            }
        };
        int conns = 64;
        int requests = 2000;
        try (ControlApiApplication.Running app = RawHttp.start(store, null)) {
            byte[] get = RawHttp.request("GET", "/v1/devices", (byte[]) null, VIEW);
            List<Thread> clients = new java.util.ArrayList<>();
            for (int c = 0; c < conns; c++) {
                clients.add(Thread.ofPlatform().start(() -> {
                    try (java.net.Socket socket = new java.net.Socket(java.net.InetAddress.getLoopbackAddress(), app.port())) {
                        socket.setSoTimeout(10_000);
                        socket.setTcpNoDelay(true);
                        java.io.InputStream in = new java.io.BufferedInputStream(socket.getInputStream());
                        java.io.OutputStream out = socket.getOutputStream();
                        for (int i = 0; i < requests; i++) {
                            out.write(get);
                            String st = readStatus(in);
                            statuses.computeIfAbsent(st, k -> new java.util.concurrent.atomic.LongAdder()).increment();
                            if (!st.equals("200")) {
                                break;
                            }
                        }
                    } catch (java.io.IOException e) {
                        statuses.computeIfAbsent("io:" + e.getClass().getSimpleName(),
                                k -> new java.util.concurrent.atomic.LongAdder()).increment();
                    }
                }));
            }
            for (Thread t : clients) {
                t.join(120_000);
            }
            long deadline = System.nanoTime() + Duration.ofSeconds(5).toNanos();
            while (System.nanoTime() < deadline && ControlRouter.StoreBound.pending() != 0) {
                Thread.sleep(50);
            }
            java.util.Map<String, Long> seen = new java.util.TreeMap<>();
            statuses.forEach((k, v) -> seen.put(k, v.sum()));
            assertThat(seen).as("reply statuses").containsExactly(java.util.Map.entry("200", (long) conns * requests));
            assertThat(flagged.sum()).as("writes that saw the interrupt flag (of " + writes.sum() + ")").isZero();
            assertThat(ControlRouter.StoreBound.pending()).as("timer entries 5 s after the last reply").isZero();
        }
    }

    /** Status of one response, or EOF / the status plus "+close"; the body is consumed by Content-Length. */
    private static String readStatus(java.io.InputStream in) throws java.io.IOException {
        StringBuilder line = new StringBuilder();
        String status = null;
        int length = -1;
        boolean close = false;
        while (true) {
            int b = in.read();
            if (b < 0) {
                return "EOF";
            }
            if (b == '\n') {
                String l = line.toString().trim();
                line.setLength(0);
                if (status == null) {
                    status = l.length() >= 12 ? l.substring(9, 12) : l;
                    continue;
                }
                if (l.isEmpty()) {
                    break;
                }
                String lower = l.toLowerCase(java.util.Locale.ROOT);
                if (lower.startsWith("content-length:")) {
                    length = Integer.parseInt(l.substring(15).trim());
                }
                if (lower.startsWith("connection:") && lower.contains("close")) {
                    close = true;
                }
            } else {
                line.append((char) b);
            }
        }
        for (int i = 0; i < length; i++) {
            if (in.read() < 0) {
                return "EOF";
            }
        }
        return close ? status + "+close" : status;
    }

    /**
     * R8-5: a store call that swallows the first two interrupts (catching clears the flag) and then blocks again
     * still ends in 500 within the bound plus 3 s: the bound keeps interrupting every REINTERRUPT until disarm. A
     * bound that re-interrupts only once leaves the call blocked.
     */
    @Test
    void swallowedInterruptsStillEndInA500() throws Exception {
        java.util.concurrent.atomic.AtomicInteger swallowed = new java.util.concurrent.atomic.AtomicInteger();
        Store store = ControlHttpContractTest.intercept(new MemoryStore(), "listDevices", args -> {
            while (true) {
                try {
                    Thread.sleep(10_000);
                    return List.of();
                } catch (InterruptedException e) {
                    if (swallowed.incrementAndGet() <= 2) {
                        continue; // the flag is clear again: a careless library swallowed it
                    }
                    Thread.currentThread().interrupt();
                    throw new IllegalStateException("store call cancelled", e);
                }
            }
        });
        try (ControlApiApplication.Running app = start(store, 300)) {
            long started = System.nanoTime();
            RawHttp.Response r = RawHttp.get(app.port(), "/v1/devices", VIEW);
            long millis = Duration.ofNanos(System.nanoTime() - started).toMillis();
            assertThat(r.status()).isEqualTo(500);
            assertThat(r.text()).isEqualTo("{\"error\":\"internal error\"}\n");
            assertThat(swallowed.get()).isEqualTo(3);
            assertThat(millis).as("bound + 3 s").isLessThan(300L + 3000L);
            assertThat(flagsAtWrite).containsOnly(false);
        }
    }

    /**
     * A body that outlasts the bound on a cleared route is answered normally: the body read swallows the interrupt,
     * and nothing re-interrupts the store call that follows. The stub's 1.5 s wait is where a re-interrupt would land
     * if the route were still armed.
     */
    @Test
    void slowBodyOnAClearedRouteIsAnsweredNormally() throws Exception {
        AtomicBoolean interrupted = new AtomicBoolean();
        AtomicReference<DeviceSession> created = new AtomicReference<>();
        MemoryStore memory = new MemoryStore();
        Store store = ControlHttpContractTest.intercept(memory, "registerSession", args -> {
            try {
                interruptibleWait(1500);
            } catch (IllegalStateException e) {
                interrupted.set(true);
                throw e;
            }
            DeviceSession session = memory.registerSession((Device) args[0], (String) args[1], (Instant) args[2]);
            created.set(session);
            return session;
        });
        try (ControlApiApplication.Running app = start(store, 300);
                RawHttp.Conn conn = new RawHttp.Conn(app.port())) {
            String body = "{\"device\":{\"device_id\":\"slow\"},\"gateway_id\":\"g\"}";
            byte[] head = ("POST /v1/sessions HTTP/1.1\r\nHost: x\r\n" + INT + "\r\nContent-Type: application/json\r\n"
                    + "Content-Length: " + body.length() + "\r\n\r\n" + body.substring(0, 10))
                    .getBytes(StandardCharsets.US_ASCII);
            conn.send(head);
            Thread.sleep(800); // the 300 ms bound would fire inside Tomcat's body read if the route were armed
            conn.send(body.substring(10).getBytes(StandardCharsets.US_ASCII));
            RawHttp.Response r = conn.read("POST");
            assertThat(r.status()).isEqualTo(201);
            assertThat(r.text()).isEqualTo(GoBytes.escapeMarkers(GoJson.write(created.get())) + "\n");
            assertThat(interrupted).isFalse();
            assertThat(flagsAtWrite).containsOnly(false);
        }
    }

    /**
     * The five cleared routes arm nothing: a 1.5 s interruptible store call under a 200 ms bound sees no interrupt
     * and an empty timer queue, and the route answers as the memory store does. The same stub on DEVICES and on
     * COMMANDS (QUEUE_UNTIL, so the presence lookup is not the thing that fails) is interrupted and the reply is 500.
     */
    @Test
    void clearedRoutesArmNoBound() throws Exception {
        MemoryStore memory = new MemoryStore();
        Instant now = Instant.now();
        DeviceSession session = memory.registerSession(
                new Device("n2", "n", "sim", List.of("PAUSE_TASK"), null, ""), "gw", now);
        var lease = memory.acquireLease("n2", "dev-operator", Duration.ofMinutes(10), now);
        var created = memory.createCommand(new CreateCommandRequest("dev-operator", Role.OPERATOR, "n2", lease.id(),
                "k", "PAUSE_TASK", "{}", DeliveryPolicy.QUEUE_UNTIL, now.plus(Duration.ofHours(1))), now);
        memory.createAttempt(created.command().id(), "gw", session.generation(), now, now.plusSeconds(3600));
        AtomicReference<String> slow = new AtomicReference<>();
        AtomicBoolean interrupted = new AtomicBoolean();
        AtomicInteger pending = new AtomicInteger(-1);
        Store store = (Store) Proxy.newProxyInstance(Store.class.getClassLoader(), new Class<?>[] {Store.class},
                (proxy, method, args) -> {
                    if (method.getName().equals(slow.get())) {
                        try {
                            interruptibleWait(1500);
                        } catch (IllegalStateException e) {
                            interrupted.set(true);
                            throw e;
                        }
                        pending.set(ControlRouter.StoreBound.pending());
                    }
                    try {
                        return method.invoke(memory, args);
                    } catch (InvocationTargetException e) {
                        throw e.getCause();
                    }
                });
        String command = "{\"device_id\":\"n2\",\"lease_id\":\"" + lease.id() + "\",\"idempotency_key\":\"k-bound\","
                + "\"command_type\":\"PAUSE_TASK\",\"payload\":{},\"delivery_policy\":\"QUEUE_UNTIL\","
                + "\"expires_at\":\"2030-01-01T00:00:00Z\"}";
        String receipt = "{\"device_id\":\"n2\",\"gateway_id\":\"gw\",\"session_generation\":" + session.generation()
                + "}";
        String ack = "{\"device_id\":\"n2\",\"gateway_id\":\"gw\",\"session_generation\":" + session.generation()
                + ",\"lease_epoch\":" + created.command().leaseEpoch() + ",\"device_sequence\":"
                + created.command().deviceSequence() + ",\"result\":\"SUCCEEDED\"}";
        try (ControlApiApplication.Running app = start(store, 200)) {
            assertCleared(slow, "registerSession", interrupted, pending, () -> RawHttp.post(app.port(), "/v1/sessions",
                    "{\"device\":{\"device_id\":\"n2s\"},\"gateway_id\":\"gw\"}", INT), 201);
            assertCleared(slow, "acquireLease", interrupted, pending, () -> RawHttp.post(app.port(),
                    "/v1/leases/acquire", "{\"device_id\":\"n2\"}", OP), 201);
            assertCleared(slow, "getCommand", interrupted, pending, () -> RawHttp.get(app.port(),
                    "/v1/commands/" + created.command().id(), VIEW), 200);
            assertCleared(slow, "markDispatched", interrupted, pending, () -> RawHttp.post(app.port(),
                    "/v1/commands/" + created.command().id() + "/dispatched", receipt, INT), 200);
            assertCleared(slow, "acknowledge", interrupted, pending, () -> RawHttp.post(app.port(),
                    "/v1/commands/" + created.command().id() + "/ack", ack, INT), 200);
            slow.set("listDevices");
            interrupted.set(false);
            RawHttp.Response devices = RawHttp.get(app.port(), "/v1/devices", VIEW);
            assertThat(interrupted).as("DEVICES").isTrue();
            assertThat(devices.status()).as("DEVICES").isEqualTo(500);
            assertThat(devices.text()).isEqualTo("{\"error\":\"internal error\"}\n");
            slow.set("createCommand");
            interrupted.set(false);
            RawHttp.Response commands = RawHttp.post(app.port(), "/v1/commands", command, OP);
            assertThat(interrupted).as("COMMANDS").isTrue();
            assertThat(commands.status()).as("COMMANDS").isEqualTo(500);
            assertThat(commands.text()).isEqualTo("{\"error\":\"internal error\"}\n");
        }
    }

    private static void assertCleared(AtomicReference<String> slow, String method, AtomicBoolean interrupted,
            AtomicInteger pending, Io io, int status) throws Exception {
        interrupted.set(false);
        pending.set(-1);
        slow.set(method);
        RawHttp.Response response = io.run();
        assertThat(interrupted).as(method).isFalse();
        assertThat(pending.get()).as(method).isZero();
        assertThat(response.status()).as(method + " " + response.text()).isEqualTo(status);
    }

    @FunctionalInterface
    private interface Io {
        RawHttp.Response run() throws Exception;
    }
}
