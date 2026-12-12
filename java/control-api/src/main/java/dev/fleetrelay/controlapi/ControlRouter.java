package dev.fleetrelay.controlapi;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;
import dev.fleetrelay.core.ControlException;
import dev.fleetrelay.core.ControlService;
import dev.fleetrelay.core.ErrorKind;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.model.Ack;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.CreateResult;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.DispatchReceipt;
import dev.fleetrelay.core.model.Role;
import dev.fleetrelay.core.model.StateResult;
import dev.fleetrelay.runtime.GoMux;
import dev.fleetrelay.store.PostgresStore;
import jakarta.servlet.ServletOutputStream;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import jakarta.servlet.http.HttpServletResponseWrapper;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.locks.ReentrantLock;
import java.util.function.Consumer;
import java.util.function.Supplier;

/**
 * {@code controlhttp.Server}: auth wrappers, handlers and {@code writeErr}. Handlers call the frozen service and
 * store and do not re-check leases, capabilities or transitions. Error mapping uses only {@link ControlException};
 * anything else, including any {@code DataAccessException}, is 500 {@code internal error} (F26).
 */
final class ControlRouter {

    /** Go's {@code bufferBeforeChunkingSize}: a body up to this size gets {@code Content-Length}. */
    static final int BUFFER_BEFORE_CHUNKING = 2048;

    /** AM3: {@code /readyz} waits at most this long for the readiness check. */
    static final Duration READY_BOUND = Duration.ofSeconds(5);

    /** Test hook: called on the request thread right after a {@code /readyz} response is written. */
    static volatile Consumer<Thread> readyzObserver;

    /**
     * AM16: every request on a route that also makes a Redis presence lookup (DEVICES, COMMANDS) runs under this
     * bound, counted from the start of the handler. The other store routes are bounded by the store's call bound
     * (P4-6). Longer than Hikari's 30 s connectionTimeout, so a stopped PostgreSQL keeps its 500 after 30 s.
     */
    static final Duration STORE_BOUND = Duration.ofSeconds(35);

    /** Lowers ({@code > 0}) or disables ({@code <= 0}) {@link #STORE_BOUND}: tests and the negative control only. */
    static final String STORE_BOUND_PROPERTY = "fleetrelay.control-api.store-bound-ms";

    /** Test hook: called on the request thread just before a response body is written, with its interrupt flag. */
    static volatile Consumer<Boolean> writeObserver;

    private final ControlService service;
    private final CommandReader commandReader;
    private final Supplier<List<Device>> deviceList;
    private final Wiring.ReadyCheck ready;
    private final Wiring.Tokens tokens;
    private final GoMux mux;
    /** Go's memory store and PostgreSQL order and store strings differently from the frozen Java memory store. */
    private final boolean durable;
    private final Duration storeBound;

    ControlRouter(Wiring wiring) {
        this(wiring, wiring.store()::getCommand);
    }

    ControlRouter(Wiring wiring, CommandReader commandReader) {
        this.service = new ControlService(wiring.store(), wiring.presenceOrNull(), wiring.leaseTtl(), wiring.clock());
        this.commandReader = commandReader;
        this.deviceList = DeviceListCache.wrap(service::listDevices, System.getProperty(DeviceListCache.TTL_PROPERTY));
        this.ready = wiring.ready();
        this.tokens = wiring.tokens();
        this.mux = ControlHttp.mux();
        this.durable = wiring.store() instanceof PostgresStore;
        this.storeBound = Duration.ofMillis(Long.getLong(STORE_BOUND_PROPERTY, STORE_BOUND.toMillis()));
    }

    /** The bound in effect (test visibility). */
    Duration storeBound() {
        return storeBound;
    }

    /**
     * Routes that also make a Redis presence lookup. Those keep {@link #STORE_BOUND}, counted from the handler
     * start, because the store's call bound does not cover the lookup. Every other store route has exactly one
     * public store call and is bounded by that call (P4-6).
     */
    static boolean boundedRoute(String pattern) {
        return switch (pattern) {
            case ControlHttp.DEVICES, ControlHttp.COMMANDS -> true;
            default -> false;
        };
    }

    /**
     * AM16: the store's call bound ends a hung store call. StoreBound remains for the presence lookups the store
     * does not cover. A client disconnect does not cancel the call (D-3); Go cancels it when its client gives up
     * and pgx closes the connection. On expiry a scheduler interrupts the request thread, and only it: the store
     * treats the interrupt as cancellation, the virtual thread's socket read closes the socket and Hikari evicts
     * the connection. {@link #disarm} runs on the request thread before anything is written and clears the flag
     * under the same lock, so a late interrupt never reaches Tomcat's write or a later request.
     */
    static final class StoreBound {
        static final StoreBound NONE = new StoreBound();
        /**
         * Once fired, the bound interrupts again at this interval until it is disarmed: Tomcat's blocking body read
         * swallows an interrupt (NioSocketWrapper.fillReadBuffer), so a bound that fires while the body is still
         * arriving must still reach the store call that follows (R7-6).
         */
        static final Duration REINTERRUPT = Duration.ofSeconds(1);
        /** Cancelled entries leave the queue at once, so a disarmed bound keeps nothing (R7-1). */
        private static final ScheduledThreadPoolExecutor TIMER = timer();

        private static ScheduledThreadPoolExecutor timer() {
            ScheduledThreadPoolExecutor t = new ScheduledThreadPoolExecutor(1,
                    Thread.ofPlatform().daemon().name("store-bound").factory());
            t.setRemoveOnCancelPolicy(true);
            return t;
        }

        /** Scheduled entries (test visibility): only bounds still armed. */
        static int pending() {
            return TIMER.getQueue().size();
        }

        private final ReentrantLock lock = new ReentrantLock();
        private final Thread target;
        private ScheduledFuture<?> timer;
        private boolean done;
        private boolean fired;

        private StoreBound() {
            this.target = null;
            this.timer = null;
            this.done = true;
        }

        private StoreBound(Duration bound) {
            this.target = Thread.currentThread();
            lock.lock();
            try {
                this.timer = TIMER.schedule(this::expire, bound.toNanos(), TimeUnit.NANOSECONDS);
            } finally {
                lock.unlock();
            }
        }

        static StoreBound arm(Duration bound) {
            return bound.isZero() || bound.isNegative() ? NONE : new StoreBound(bound);
        }

        private void expire() {
            lock.lock();
            try {
                if (!done) {
                    fired = true;
                    target.interrupt();
                    timer = TIMER.schedule(this::expire, REINTERRUPT.toNanos(), TimeUnit.NANOSECONDS);
                }
            } finally {
                lock.unlock();
            }
        }

        /** Idempotent; on the request thread. */
        void disarm() {
            if (timer == null) {
                return;
            }
            lock.lock();
            try {
                if (done) {
                    return;
                }
                done = true;
                timer.cancel(false);
                if (fired && Thread.currentThread() == target) {
                    Thread.interrupted();
                }
            } finally {
                lock.unlock();
            }
        }
    }

    /** Disarms the bound before the first status, byte, flush or error reaches the container. */
    static final class BoundResponse extends HttpServletResponseWrapper {
        private final StoreBound bound;

        BoundResponse(HttpServletResponse response, StoreBound bound) {
            super(response);
            this.bound = bound;
        }

        @Override
        public void setStatus(int sc) {
            bound.disarm();
            super.setStatus(sc);
        }

        @Override
        public void sendError(int sc) throws IOException {
            bound.disarm();
            super.sendError(sc);
        }

        @Override
        public void sendError(int sc, String msg) throws IOException {
            bound.disarm();
            super.sendError(sc, msg);
        }

        @Override
        public void sendRedirect(String location) throws IOException {
            bound.disarm();
            super.sendRedirect(location);
        }

        @Override
        public ServletOutputStream getOutputStream() throws IOException {
            bound.disarm();
            return super.getOutputStream();
        }

        @Override
        public java.io.PrintWriter getWriter() throws IOException {
            bound.disarm();
            return super.getWriter();
        }

        @Override
        public void flushBuffer() throws IOException {
            bound.disarm();
            super.flushBuffer();
        }
    }

    record Actor(String id, Role role) {}

    @JsonPropertyOrder({"status"})
    record StatusJson(@JsonProperty("status") String status) {}

    @JsonPropertyOrder({"error"})
    record ErrorJson(@JsonProperty("error") String error) {}

    @JsonPropertyOrder({"devices"})
    record DevicesJson(@JsonProperty("devices") List<Device> devices) {}

    @JsonPropertyOrder({"command", "duplicate"})
    record StateJson(@JsonProperty("command") Command command, @JsonProperty("duplicate") boolean duplicate) {}

    void handle(HttpServletRequest request, HttpServletResponse response) throws IOException {
        String path = ControlHttp.escapedPath(request);
        GoMux.Decision decision = mux.decide(request.getMethod(), path, request.getQueryString());
        if (decision.kind != GoMux.Kind.MATCH) {
            // GoMuxFilter answers every non-match before the chain; reaching here is a wiring bug.
            writeErr(response, new IllegalStateException("unrouted " + request.getMethod() + " " + path));
            return;
        }
        StoreBound bound = boundedRoute(decision.pattern) ? StoreBound.arm(storeBound) : StoreBound.NONE;
        HttpServletResponse plain = response;
        if (bound != StoreBound.NONE) {
            response = new BoundResponse(plain, bound);
        }
        try {
            route(request, response, path, decision);
        } finally {
            bound.disarm();
        }
    }

    private void route(HttpServletRequest request, HttpServletResponse response, String path, GoMux.Decision decision)
            throws IOException {
        try {
            switch (decision.pattern) {
                case ControlHttp.HEALTHZ -> write(response, 200, new StatusJson("ok"));
                case ControlHttp.READYZ -> readyz(response);
                case ControlHttp.METRICS -> writeBytes(response, 200, "text/plain; version=0.0.4",
                        ControlHttp.METRICS_BODY);
                case ControlHttp.DEVICES -> query(request, response, a -> devices(response));
                case ControlHttp.SESSIONS -> internal(request, response, () -> session(request, response));
                case ControlHttp.LEASES -> mutation(request, response, a -> acquire(request, response, a));
                case ControlHttp.COMMANDS -> mutation(request, response, a -> command(request, response, a));
                case ControlHttp.COMMAND -> query(request, response, a -> getCommand(response, path));
                case ControlHttp.DISPATCHED -> internal(request, response, () -> dispatched(request, response, path));
                case ControlHttp.ACK -> internal(request, response, () -> ack(request, response, path));
                default -> writeErr(response, new IllegalStateException("unknown pattern " + decision.pattern));
            }
        } catch (GoDecode.InvalidRequest e) {
            writeErr(response, ControlException.of(ErrorKind.INVALID));
        } catch (IOException e) {
            throw e;
        } catch (RuntimeException e) {
            if (response.isCommitted()) {
                throw e;
            }
            writeErr(response, e);
        }
    }

    // --- auth wrappers (server.go:47-122)

    interface ActorHandler {
        void run(Actor actor) throws IOException, GoDecode.InvalidRequest;
    }

    interface PlainHandler {
        void run() throws IOException, GoDecode.InvalidRequest;
    }

    /**
     * {@code same} on raw bytes: Tomcat decodes header octets as ISO-8859-1, so {@code headerValue} maps back to
     * the exact bytes Go compares; {@code token} holds the raw environment bytes.
     */
    static boolean same(String headerValue, byte[] token) {
        byte[] a = headerValue.getBytes(StandardCharsets.ISO_8859_1);
        return a.length == token.length && MessageDigest.isEqual(a, token);
    }

    /**
     * The operator id Go keeps: the raw header bytes ({@code server.go} uses the header string unchanged). Invalid
     * UTF-8 stays distinct ({@link GoBytes#keepHeaderBytes}); {@link #write} escapes it as Go's encoder does, and in
     * durable mode it takes the form PostgreSQL refuses, as PostgreSQL refuses the raw bytes from pgx.
     */
    String actorId(String headerValue) {
        String id = GoBytes.keepHeaderBytes(headerValue);
        return durable && GoBytes.hasMarkers(id) ? GoBytes.refusedByPostgres(id) : id;
    }

    static String bearer(HttpServletRequest request) {
        String value = header(request, "Authorization");
        return value.startsWith("Bearer ") ? value.substring("Bearer ".length()) : "";
    }

    /** {@code r.Header.Get}: the first value, or {@code ""}. */
    static String header(HttpServletRequest request, String name) {
        String value = request.getHeader(name);
        return value == null ? "" : value;
    }

    private Actor bearerActor(HttpServletRequest request) {
        String token = bearer(request);
        if (!(tokens.operator().length == 0) && same(token, tokens.operator())) {
            return new Actor("dev-operator", Role.OPERATOR);
        }
        if (!(tokens.viewer().length == 0) && same(token, tokens.viewer())) {
            return new Actor("dev-viewer", Role.VIEWER);
        }
        return null;
    }

    private void query(HttpServletRequest request, HttpServletResponse response, ActorHandler next)
            throws IOException, GoDecode.InvalidRequest {
        Actor actor = bearerActor(request);
        if (actor == null) {
            writeErr(response, ControlException.of(ErrorKind.FORBIDDEN));
            return;
        }
        next.run(actor);
    }

    private void mutation(HttpServletRequest request, HttpServletResponse response, ActorHandler next)
            throws IOException, GoDecode.InvalidRequest {
        Actor actor = bearerActor(request);
        if (actor != null) {
            if (actor.role() != Role.OPERATOR) {
                writeErr(response, ControlException.of(ErrorKind.FORBIDDEN));
                return;
            }
            next.run(actor);
            return;
        }
        if (tokens.internal().length == 0 || !same(header(request, "X-FleetRelay-Internal-Token"), tokens.internal())) {
            writeErr(response, ControlException.of(ErrorKind.FORBIDDEN));
            return;
        }
        String role = header(request, "X-FleetRelay-Actor-Role");
        String id = header(request, "X-FleetRelay-Actor-ID");
        if (id.isEmpty() || !(role.equals("operator") || role.equals("admin"))) {
            writeErr(response, ControlException.of(ErrorKind.FORBIDDEN));
            return;
        }
        next.run(new Actor(actorId(id), Role.parse(role)));
    }

    private void internal(HttpServletRequest request, HttpServletResponse response, PlainHandler next)
            throws IOException, GoDecode.InvalidRequest {
        String got = header(request, "X-FleetRelay-Internal-Token");
        if (tokens.internal().length == 0 || !same(got, tokens.internal())) {
            writeErr(response, ControlException.of(ErrorKind.FORBIDDEN));
            return;
        }
        next.run();
    }

    // --- handlers (server.go:154-262)

    private void readyz(HttpServletResponse response) throws IOException {
        boolean ok = true;
        if (ready != null) {
            AtomicBoolean passed = new AtomicBoolean();
            Thread worker = Thread.ofVirtual().name("readyz").unstarted(() -> {
                try {
                    ready.check();
                    passed.set(true);
                } catch (Throwable ignored) {
                    // any failure is 503
                }
            });
            worker.start();
            boolean finished;
            try {
                finished = worker.join(READY_BOUND);
            } catch (InterruptedException e) {
                finished = false;
            }
            if (!finished) {
                worker.interrupt();
            }
            ok = finished && passed.get();
        }
        if (ok) {
            write(response, 200, new StatusJson("ok"));
        } else {
            write(response, 503, new StatusJson("unavailable"));
        }
        Consumer<Thread> observer = readyzObserver;
        if (observer != null) {
            observer.accept(Thread.currentThread());
        }
    }

    /**
     * Go's memory store sorts by {@code out[i].ID < out[j].ID}, byte order of the UTF-8 strings; the frozen Java
     * {@code MemoryStore} sorts by UTF-16 code units, which puts U+E000..U+FFFF (U+FFFD included) after supplementary
     * characters. Code point order equals UTF-8 byte order, so memory mode re-sorts by code point. PostgreSQL orders
     * both durable services the same way.
     */
    private void devices(HttpServletResponse response) throws IOException {
        List<Device> devices = deviceList.get();
        if (!durable) {
            devices = new java.util.ArrayList<>(devices);
            devices.sort((a, b) -> compareCodePoints(a.id(), b.id()));
        }
        write(response, 200, new DevicesJson(devices));
    }

    static int compareCodePoints(String a, String b) {
        int i = 0;
        int j = 0;
        while (i < a.length() && j < b.length()) {
            int ca = a.codePointAt(i);
            int cb = b.codePointAt(j);
            if (ca != cb) {
                return Integer.compare(ca, cb);
            }
            i += Character.charCount(ca);
            j += Character.charCount(cb);
        }
        return Integer.compare(a.length() - i, b.length() - j);
    }

    private void session(HttpServletRequest request, HttpServletResponse response)
            throws IOException, GoDecode.InvalidRequest {
        Requests.SessionIn in = GoDecode.decode(request, Requests.SessionIn.class, true);
        if (in == null) {
            in = new Requests.SessionIn();
        }
        write(response, 201, service.registerSession(in.device.toDevice(), in.gatewayId));
    }

    private void acquire(HttpServletRequest request, HttpServletResponse response, Actor actor)
            throws IOException, GoDecode.InvalidRequest {
        Requests.LeaseIn in = GoDecode.decode(request, Requests.LeaseIn.class, false);
        in = in == null ? new Requests.LeaseIn() : in;
        if (in.ttlSeconds != null && (in.ttlSeconds < 1 || in.ttlSeconds > 300)) {
            writeErr(response, ControlException.of(ErrorKind.INVALID));
            return;
        }
        write(response, 201, service.acquireLease(actor.role(), in.deviceId, actor.id()));
    }

    private void command(HttpServletRequest request, HttpServletResponse response, Actor actor)
            throws IOException, GoDecode.InvalidRequest {
        Requests.CommandIn in = GoDecode.decode(request, Requests.CommandIn.class, false);
        in = in == null ? new Requests.CommandIn() : in;
        CreateResult result = service.createCommand(new CreateCommandRequest(actor.id(), actor.role().wire(),
                in.deviceId, in.leaseId, in.idempotencyKey, in.type, in.payload, in.deliveryPolicy, in.expiresAt));
        write(response, result.duplicate() ? 200 : 201, result.command());
    }

    private void getCommand(HttpServletResponse response, String path) throws IOException {
        write(response, 200, commandReader.getCommand(ControlHttp.pathId(path)));
    }

    private void dispatched(HttpServletRequest request, HttpServletResponse response, String path)
            throws IOException, GoDecode.InvalidRequest {
        Requests.DispatchIn in = GoDecode.decode(request, Requests.DispatchIn.class, true);
        in = in == null ? new Requests.DispatchIn() : in;
        StateResult result = service.markDispatched(
                new DispatchReceipt(ControlHttp.pathId(path), in.deviceId, in.gatewayId, in.generation));
        write(response, 200, new StateJson(result.command(), result.duplicate()));
    }

    private void ack(HttpServletRequest request, HttpServletResponse response, String path)
            throws IOException, GoDecode.InvalidRequest {
        Requests.AckIn in = GoDecode.decode(request, Requests.AckIn.class, true);
        in = in == null ? new Requests.AckIn() : in;
        StateResult result = service.acknowledge(new Ack(ControlHttp.pathId(path), in.deviceId, in.gatewayId,
                in.generation, in.leaseEpoch, in.deviceSequence, in.result, in.detail));
        write(response, 200, new StateJson(result.command(), result.duplicate()));
    }

    // --- write and writeErr (server.go:133-153)

    /**
     * {@code write}: Go sets the status before {@code Encode}, and an encoding error (a {@code time.Time} whose
     * offset or year {@code MarshalJSON} rejects) leaves the committed status with an empty body.
     */
    static void write(HttpServletResponse response, int status, Object value) throws IOException {
        byte[] body;
        try {
            body = (GoBytes.escapeMarkers(GoJson.write(value)) + "\n").getBytes(StandardCharsets.UTF_8);
        } catch (RuntimeException e) {
            body = new byte[0];
        }
        writeBytes(response, status, "application/json", body);
    }

    /**
     * Go buffers the first 2048 bytes: a body that fits gets {@code Content-Length}; a larger one is chunked (GET)
     * or has neither field (HEAD). Flushing before the write makes Tomcat commit without a length.
     */
    static void writeBytes(HttpServletResponse response, int status, String contentType, byte[] body)
            throws IOException {
        response.setContentType(contentType);
        response.setStatus(status);
        ServletOutputStream out = response.getOutputStream();
        Consumer<Boolean> observer = writeObserver;
        if (observer != null) {
            observer.accept(Thread.currentThread().isInterrupted());
        }
        if (body.length <= BUFFER_BEFORE_CHUNKING) {
            response.setContentLength(body.length);
            out.write(body);
        } else {
            out.flush();
            out.write(body);
        }
    }

    static void writeErr(HttpServletResponse response, Throwable error) throws IOException {
        write(response, ControlException.httpStatus(error), new ErrorJson(ControlException.httpMessage(error)));
    }
}
