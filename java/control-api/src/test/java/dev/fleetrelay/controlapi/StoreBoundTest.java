package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.config.ListenAddress;
import dev.fleetrelay.core.Store;
import dev.fleetrelay.core.memory.MemoryStore;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicBoolean;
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
        for (String p : new String[] {ControlHttp.DEVICES, ControlHttp.SESSIONS, ControlHttp.LEASES,
            ControlHttp.COMMANDS, ControlHttp.COMMAND, ControlHttp.DISPATCHED, ControlHttp.ACK}) {
            assertThat(ControlRouter.storeRoute(p)).as(p).isTrue();
        }
        for (String p : new String[] {ControlHttp.HEALTHZ, ControlHttp.READYZ, ControlHttp.METRICS}) {
            assertThat(ControlRouter.storeRoute(p)).as(p).isFalse();
        }
    }

    /**
     * A store call blocked past the bound is interrupted: 500 internal error. A second request that is inside its own
     * store call when the first bound fires (asserted) is not interrupted and finishes with the store's own 404; its
     * own bound is 400 ms away when it finishes (R7-7). The stub restores the flag as the real store does (R7-4), so
     * a clear flag at the write is disarm's doing.
     */
    @Test
    void blockedStoreCallFailsAtTheBoundAndOnlyItsThreadIsInterrupted() throws Exception {
        List<Thread> interrupted = new CopyOnWriteArrayList<>();
        AtomicReference<Thread> blockedThread = new AtomicReference<>();
        AtomicLong firedAt = new AtomicLong();
        AtomicLong otherIn = new AtomicLong();
        AtomicLong otherOut = new AtomicLong();
        AtomicBoolean otherInterrupted = new AtomicBoolean();
        MemoryStore memory = new MemoryStore();
        Store blocking = ControlHttpContractTest.intercept(memory, "listDevices", args -> {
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
        });
        Store store = ControlHttpContractTest.intercept(blocking, "getCommand", args -> {
            otherIn.set(System.nanoTime());
            try {
                Thread.sleep(600);
            } catch (InterruptedException e) {
                otherInterrupted.set(true);
                Thread.currentThread().interrupt();
                throw new IllegalStateException(e);
            }
            otherOut.set(System.nanoTime());
            return memory.getCommand((String) args[0]);
        });
        try (ControlApiApplication.Running app = start(store, 1000)) {
            AtomicReference<RawHttp.Response> other = new AtomicReference<>();
            Thread second = Thread.ofVirtual().start(() -> {
                try {
                    Thread.sleep(600);
                    other.set(RawHttp.get(app.port(), "/v1/commands/nope", VIEW));
                } catch (Exception e) {
                    throw new IllegalStateException(e);
                }
            });
            long started = System.nanoTime();
            RawHttp.Response r = RawHttp.get(app.port(), "/v1/devices", VIEW);
            long millis = Duration.ofNanos(System.nanoTime() - started).toMillis();
            second.join(5000);
            assertThat(r.status()).isEqualTo(500);
            assertThat(r.text()).isEqualTo("{\"error\":\"internal error\"}\n");
            assertThat(millis).isBetween(950L, 4000L);
            assertThat(interrupted).containsExactly(blockedThread.get());
            assertThat(otherIn.get()).as("the second request was in its store call when the bound fired")
                    .isPositive().isLessThan(firedAt.get());
            assertThat(otherOut.get()).isGreaterThan(firedAt.get());
            assertThat(otherInterrupted).as("the other request's thread").isFalse();
            assertThat(other.get().status()).isEqualTo(404);
            assertThat(other.get().text()).isEqualTo("{\"error\":\"not found\"}\n");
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
        Store store = ControlHttpContractTest.intercept(new MemoryStore(), "registerSession", args -> {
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
            String body = "{\"device\":{\"device_id\":\"slow\"},\"gateway_id\":\"g\"}";
            byte[] head = ("POST /v1/sessions HTTP/1.1\r\nHost: x\r\n" + INT + "\r\nContent-Type: application/json\r\n"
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
}
