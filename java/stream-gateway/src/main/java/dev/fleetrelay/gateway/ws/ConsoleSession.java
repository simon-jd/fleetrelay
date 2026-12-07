package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.contract.ws.WsFrame;
import dev.fleetrelay.contract.ws.WsPayloads;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.Lease;
import dev.fleetrelay.gateway.GatewayThreads;
import dev.fleetrelay.gateway.ThreadModel;
import dev.fleetrelay.gateway.connect.ControlClient.ControlCallException;
import dev.fleetrelay.gateway.delivery.DeliveryLoop;
import dev.fleetrelay.relay.Outbound;
import dev.fleetrelay.relay.SlowConsumerException;
import dev.fleetrelay.runtime.Ctx;
import com.fasterxml.jackson.annotation.JsonProperty;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.atomic.AtomicReference;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * One console connection: the read loop of main.go:369-458 on the container thread, the {@link SessionWriter} and
 * the status watchers. Phases move forward only (OPEN, CLOSING, ABORTING, ENDED) by compare-and-set. Once the phase
 * is not OPEN, inbound frames are dropped, no control-api call starts, the session {@link Ctx} is cancelled and no
 * queued frame is sent.
 *
 * <p>Thread model ({@link GatewayThreads}): in the default mode the writer is a virtual thread and each watcher a
 * virtual thread of a per-session executor, as always. In platform mode the writer is a platform thread from the
 * gateway's session permit budget, and each watcher is a {@link WatchTask} on the gateway's shared tick scheduler and
 * GET pool, so watchers hold no thread of their own.
 */
public class ConsoleSession {

    static final String ATTRIBUTE = ConsoleSession.class.getName();
    private static final Logger LOG = LoggerFactory.getLogger(ConsoleSession.class);
    static final long CLOSE_BUDGET_NANOS = 5_000_000_000L;

    enum Kind { OPEN, CLOSING, ABORTING, ENDED }

    record Phase(Kind kind, int code, String reason, long deadlineNanos) {
        static final Phase OPEN = new Phase(Kind.OPEN, 0, "", 0);
        static final Phase ABORTING = new Phase(Kind.ABORTING, 0, "", 0);
        static final Phase ENDED = new Phase(Kind.ENDED, 0, "", 0);
    }

    private final String id;
    private final SessionSink sink;
    private final ConsoleControl control;
    private final String operatorToken;
    private final String viewerToken;
    private final Outbound outbound = new Outbound(64);
    private final Ctx ctx = Ctx.background().withCancel();
    private final AtomicReference<Phase> phase = new AtomicReference<>(Phase.OPEN);
    private final InboundAssembler assembler = new InboundAssembler();
    private final GatewayThreads threads;
    /** Default mode: one virtual thread per watcher. Null in platform mode. */
    private final ExecutorService watchers;
    /** Platform mode: the live watcher tasks; closed (no new task) once the session has ended. */
    private final java.util.Set<WatchTask> watchTasks = java.util.concurrent.ConcurrentHashMap.newKeySet();
    private boolean watchTasksClosed;
    private final java.util.Set<Thread> watcherThreads = java.util.concurrent.ConcurrentHashMap.newKeySet();
    private final SessionWriter writer;
    private volatile Thread writerThread;
    private volatile long closeRequestedNanos;
    private volatile long sendDoneAtCloseNanos;

    // Identity: read and written on the container thread (one message at a time per connection).
    private volatile String operator = "";
    private volatile String authToken = "";
    private volatile String role = "";
    private volatile boolean subscribed;

    /** A session in the default thread model (virtual writer and watchers). */
    ConsoleSession(String id, SessionSink sink, ConsoleControl control, String operatorToken, String viewerToken) {
        this(id, sink, control, operatorToken, viewerToken, new GatewayThreads(ThreadModel.VIRTUAL, null));
    }

    ConsoleSession(String id, SessionSink sink, ConsoleControl control, String operatorToken, String viewerToken,
            GatewayThreads threads) {
        this.id = id;
        this.sink = sink;
        this.control = control;
        this.operatorToken = operatorToken;
        this.viewerToken = viewerToken;
        this.threads = threads;
        this.watchers = threads.model().isVirtual()
                ? Executors.newThreadPerTaskExecutor(Thread.ofVirtual().name("ws-watch-" + id + "-", 1).factory())
                : null;
        this.writer = new SessionWriter(this, sink, outbound);
    }

    public String id() {
        return id;
    }

    /**
     * Starts the writer. Platform mode: a session thread of the gateway's budget; no permit left or a failed start
     * throws {@link dev.fleetrelay.gateway.ThreadLimitException}, which the handler turns into its fault path.
     */
    void start() {
        if (threads.model().isVirtual()) {
            writerThread = Thread.ofVirtual().name("ws-writer-" + id).start(writer::run);
            return;
        }
        GatewayThreads.SessionThread thread = threads.sessionThread("ws-writer-" + id, writer::run);
        thread.start();
        writerThread = thread.thread();
    }

    // ------------------------------------------------------------------ inbound (container thread)

    void onText(String chunk, boolean last) {
        if (phase.get() != Phase.OPEN) {
            return;
        }
        complete(assembler.text(chunk, last), false);
    }

    void onBinary(ByteBuffer chunk, boolean last) {
        if (phase.get() != Phase.OPEN) {
            return;
        }
        complete(assembler.binary(chunk, last), true);
    }

    private void complete(InboundAssembler.Result result, boolean binary) {
        if (result.overflow()) {
            requestClose(1009, InboundAssembler.LIMIT_REASON);
            return;
        }
        if (result.message() != null) {
            handle(binary ? GoUtf8.sanitize(result.message()) : result.message());
        }
    }

    /** One message of the Go read loop. {@code b} is valid UTF-8 (text, or a sanitized binary message). */
    void handle(byte[] b) {
        if (phase.get() != Phase.OPEN) {
            return;
        }
        EnvelopeDecoder.Envelope msg = EnvelopeDecoder.decode(b);
        if (!msg.valid()) {
            pushQuiet(frame("error", "", new WsPayloads.ErrorMessage("invalid envelope")));
            return;
        }
        RuntimeException e = null;
        switch (msg.type()) {
            case "authenticate" -> {
                String token = AuthToken.extract(msg.payload());
                if (token.equals(operatorToken)) {
                    operator = "dev-operator";
                    authToken = token;
                    role = "operator";
                } else if (token.equals(viewerToken)) {
                    operator = "dev-viewer";
                    authToken = token;
                    role = "viewer";
                } else {
                    pushQuiet(frame("error", "", new WsPayloads.ErrorMessage("invalid development token")));
                    return;
                }
                pushQuiet(frame("authenticated", "", new WsPayloads.Authenticated(operator, role)));
            }
            case "subscribe" -> {
                if (operator.isEmpty()) {
                    pushQuiet(frame("error", "", new WsPayloads.ErrorMessage("authenticate first")));
                    return;
                }
                subscribed = true;
                DevicesBody devices;
                try {
                    devices = control.get(ctx, "/v1/devices", authToken, DevicesBody.class);
                } catch (ControlCallException failure) {
                    pushQuiet(frame("error", "", new WsPayloads.ErrorMessage(failure.getMessage())));
                    return;
                }
                pushQuiet(frame("snapshot", "", devices == null ? new DevicesBody(null) : devices));
            }
            case "resume" -> {
                if (!subscribed) {
                    pushQuiet(frame("error", "", new WsPayloads.ErrorMessage("subscribe first")));
                    return;
                }
                pushQuiet(frame("resume.complete", "", WsPayloads.ResumeComplete.GO_DEFAULT));
            }
            case "lease.acquire", "command.request" -> {
                String device = msg.deviceId();
                if (operator.isEmpty()) {
                    pushQuiet(frame("error", device, new WsPayloads.ErrorMessage("authenticate first")));
                    return;
                }
                byte[] payload;
                try {
                    payload = GoMapJson.withDevice(msg.payload(), device);
                } catch (GoMapJson.DeviceIdRequired required) {
                    payload = null;
                }
                if (payload == null || device.isEmpty()) {
                    pushQuiet(frame("error", device, new WsPayloads.ErrorMessage("device_id is required")));
                    return;
                }
                String actor = operator;
                String actorRole = role;
                if (msg.type().equals("lease.acquire")) {
                    try {
                        Lease lease = orZero(control.post(ctx, "/v1/leases/acquire", payload, actor, actorRole,
                                Lease.class));
                        beforeRequestPush();
                        pushStrict(frame("lease.changed", device, new WsPayloads.LeaseChanged<>(lease)));
                    } catch (ControlCallException | SlowConsumerException failure) {
                        e = failure;
                    }
                } else {
                    try {
                        Command command = orZero(control.post(ctx, "/v1/commands", payload, actor, actorRole,
                                Command.class));
                        beforeRequestPush();
                        pushStrict(frame("command.status", device, command));
                        if (!DeliveryLoop.terminalForUi(command.status())) {
                            startWatcher(authToken, command);
                        }
                    } catch (ControlCallException | SlowConsumerException failure) {
                        e = failure;
                    }
                }
                if (e != null) {
                    pushQuiet(frame("error", device, new WsPayloads.ErrorMessage(e.getMessage())));
                }
            }
            default -> pushQuiet(frame("error", msg.deviceId(), new WsPayloads.ErrorMessage("unsupported message type")));
        }
        if (e instanceof SlowConsumerException) {
            requestClose(1013, "resume required");
        }
    }

    /** {@code struct{ Devices []control.Device `json:"devices"` }}. */
    record DevicesBody(@JsonProperty("devices") List<Device> devices) {}

    /** Go decodes a JSON {@code null} body into the zero value of the struct; GoJson returns null. */
    static Lease orZero(Lease lease) {
        return lease != null ? lease : new Lease(null, null, null, 0, null, null);
    }

    static Command orZero(Command command) {
        return command != null ? command
                : new Command(null, null, null, null, 0, null, 0, null, null, null, null, null, null, null, null);
    }

    /** A watcher whose push failed: when the push failed and when its thread finished. */
    record WatchDrop(String commandId, long droppedNanos, long exitedNanos) {}

    static byte[] frame(String type, String device, Object payload) {
        return GoJson.write(WsFrame.push(type, device, payload)).getBytes(StandardCharsets.UTF_8);
    }

    /** Push whose overflow is ignored (Go drops the error). Nothing is queued once the phase is not OPEN. */
    void pushQuiet(byte[] frame) {
        if (phase.get() != Phase.OPEN) {
            return;
        }
        try {
            outbound.pushReliable(frame);
        } catch (SlowConsumerException dropped) {
            // Go ignores push's error here.
        }
    }

    /** Test seam before a lease or command push (the pushes that close with 1013 on overflow). */
    private void beforeRequestPush() {
        java.util.function.Consumer<ConsoleSession> hook = ConsoleHooks.beforeStrictPush;
        if (hook != null) {
            hook.accept(this);
        }
    }

    /** Push whose overflow is reported. Returns false (nothing queued) once the phase is not OPEN. */
    boolean pushStrict(byte[] frame) {
        if (phase.get() != Phase.OPEN) {
            return false;
        }
        outbound.pushReliable(frame);
        return true;
    }

    private void startWatcher(String token, Command command) {
        if (phase.get() != Phase.OPEN) {
            return;
        }
        if (!threads.model().isVirtual()) {
            startWatchTask(token, command);
            return;
        }
        WatchLoop loop = new WatchLoop(this, control, ctx, token, command);
        try {
            watchers.execute(() -> {
                Thread self = Thread.currentThread();
                watcherThreads.add(self);
                try {
                    loop.run();
                } finally {
                    watcherThreads.remove(self);
                    java.util.function.Consumer<WatchDrop> hook = ConsoleHooks.onWatcherDrop;
                    if (hook != null && loop.droppedNanos() != 0) {
                        hook.accept(new WatchDrop(command.id(), loop.droppedNanos(), System.nanoTime()));
                    }
                }
            });
        } catch (RejectedExecutionException closed) {
            // The session ended while the command was being created.
        }
    }

    /** Platform mode: the watcher as a task on the gateway's shared pools; ignored once the session has ended. */
    private void startWatchTask(String token, Command command) {
        WatchTask task = new WatchTask(this::pushStrict, control, ctx, token, command, threads.watchTick(),
                threads.watchGets(), finished -> {
                    watchTasks.remove(finished);
                    java.util.function.Consumer<WatchDrop> hook = ConsoleHooks.onWatcherDrop;
                    if (hook != null && finished.droppedNanos() != 0) {
                        hook.accept(new WatchDrop(command.id(), finished.droppedNanos(), System.nanoTime()));
                    }
                });
        synchronized (watchTasks) {
            if (watchTasksClosed) {
                // The session ended while the command was being created.
                return;
            }
            watchTasks.add(task);
        }
        task.start();
    }

    // ------------------------------------------------------------------ phase transitions

    /** 1013 or 1009: OPEN to CLOSING with a 5 s close budget. */
    void requestClose(int code, String reason) {
        Phase closing = new Phase(Kind.CLOSING, code, reason, System.nanoTime() + CLOSE_BUDGET_NANOS);
        long sendDone = writer.lastSendDoneNanos();
        if (phase.compareAndSet(Phase.OPEN, closing)) {
            sendDoneAtCloseNanos = sendDone;
            closeRequestedNanos = System.nanoTime();
            ctx.cancel();
        }
    }

    /** An unexpected Throwable in a callback: abort the transport through the writer (Go: panic, CloseNow). */
    void fault(Throwable failure) {
        LOG.warn("ws.handler.fault session={}", id, failure);
        while (true) {
            Phase current = phase.get();
            if (current.kind() == Kind.ABORTING || current.kind() == Kind.ENDED) {
                break;
            }
            if (phase.compareAndSet(current, Phase.ABORTING)) {
                break;
            }
        }
        ctx.cancel();
        if (writerThread == null) {
            // No writer was ever started, so nothing else can touch the transport: abort it here.
            writer.abortTransport();
        }
    }

    /** Writer: a send failed. */
    void sendFailed() {
        end();
    }

    void transportError(Throwable failure) {
        LOG.debug("ws transport error session={}", id, failure);
        end();
    }

    void closed() {
        end();
        ConsoleHooks.LIVE.remove(id);
    }

    private void end() {
        phase.set(Phase.ENDED);
        ctx.cancel();
        if (watchers != null) {
            watchers.shutdownNow();
            return;
        }
        List<WatchTask> live;
        synchronized (watchTasks) {
            watchTasksClosed = true;
            live = new ArrayList<>(watchTasks);
        }
        for (WatchTask task : live) {
            task.cancel();
        }
    }

    Phase phase() {
        return phase.get();
    }

    boolean open() {
        return phase.get() == Phase.OPEN;
    }

    // ------------------------------------------------------------------ test views

    Outbound outbound() {
        return outbound;
    }

    Thread writerThread() {
        return writerThread;
    }

    /** Live watcher threads (each removes itself when it returns); always empty in platform mode. */
    List<Thread> watcherThreads() {
        return List.copyOf(watcherThreads);
    }

    /** Platform mode: the live watcher tasks; always empty in the default mode. */
    List<WatchTask> watchTasks() {
        return List.copyOf(watchTasks);
    }

    /** Live watchers: watcher threads (default mode) plus watcher tasks (platform mode). */
    int liveWatchers() {
        return watcherThreads.size() + watchTasks.size();
    }

    GatewayThreads threads() {
        return threads;
    }

    SessionSink sink() {
        return sink;
    }

    Ctx ctx() {
        return ctx;
    }

    SessionWriter writer() {
        return writer;
    }

    long closeRequestedNanos() {
        return closeRequestedNanos;
    }

    /** {@link SessionWriter#lastSendDoneNanos()} as it was when the close was requested. */
    long sendDoneAtCloseNanos() {
        return sendDoneAtCloseNanos;
    }
}
