package dev.fleetrelay.loadgen;

import com.google.protobuf.Struct;
import com.google.protobuf.Timestamp;
import com.google.protobuf.Value;
import fleetrelay.v1.DeviceRelayServiceGrpc;
import fleetrelay.v1.Relay;
import io.grpc.ManagedChannel;
import io.grpc.ManagedChannelBuilder;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import io.grpc.stub.ClientCallStreamObserver;
import io.grpc.stub.ClientResponseObserver;
import java.time.Instant;
import java.util.List;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

/**
 * One device on the wire, matching {@code cmd/device-sim/main.go}.
 *
 * <p>Each attempt dials its own {@code ManagedChannel} ({@code main.go:38}, {@code grpc.NewClient}) and closes it
 * before the next attempt. Sessions never share a channel. The first attempt uses gateway
 * {@code addresses[(start + attempt) % n]} so the fleet spreads round-robin and a reconnect advances the same way
 * {@code main.go:36} does. Backoff is 1s, doubled up to 8s, and is not reset ({@code main.go:43-51}).
 *
 * <p>The session sends {@code DeviceHello} with adapter {@code vacuum-sim}, client version {@code 1.0.0} and the
 * simulator capability list ({@code main.go:62}), requires a {@code ServerHello} and keeps its generation
 * ({@code main.go:66-73}). Heartbeats then telemetry follow every 5s with battery starting at 87 and falling by 0.1
 * ({@code main.go:82-99}); sends share one mutex ({@code main.go:75-80}). A {@code Command} is acknowledged after
 * {@link SimJournal} ({@code main.go:112} and {@code main.go:129}). Any other server message, including
 * {@code LeaseUpdate}, {@code ServerHeartbeat} and {@code DisconnectNotice}, is accepted and does not by itself
 * reconnect ({@code main.go:108-111}). The attempt ends when the stream ends or a send fails, and the loop dials
 * again.
 */
final class DeviceSession implements AutoCloseable {

    /** {@code cmd/device-sim/main.go:62}. */
    static final String ADAPTER = "vacuum-sim";
    /** {@code cmd/device-sim/main.go:62}. */
    static final String CLIENT_VERSION = "1.0.0";
    static final List<String> CAPABILITIES = List.of(
            "START_TASK", "PAUSE_TASK", "RESUME_TASK", "RETURN_HOME", "CANCEL_TASK", "QUERY_STATE");
    static final long HEARTBEAT_NANOS = 5_000_000_000L;

    interface Events {
        void commandReceived(String commandId, Instant received);

        default PerCommandRecords perCommandRecords() { return null; }

        /** The status that ended an attempt (code, description and cause as the client saw them). */
        void grpcStatus(Status status);

        /** First server hello on this attempt. {@code monotonicNs} is {@link System#nanoTime()}. */
        default void serverHello(String deviceId, long monotonicNs) {}
    }

    private final String deviceId;
    private final List<String> addresses;
    private final int startIndex;
    private final int adapterDelayMs;
    private final Events events;
    private final AtomicInteger reconnects;
    private final SimJournal journal;
    private final AtomicBoolean closed = new AtomicBoolean();
    private final AtomicReference<Call> current = new AtomicReference<>();
    private volatile Thread loop;

    /**
     * Package-private negative control. Production leaves this false, so a command's receipt time is read in
     * {@code onNext}, when the gRPC call hands the message over, and a command waiting behind the previous one's
     * adapter delay is not late. A test sets it to read the time when the session loop takes the message instead.
     */
    boolean receiptAtDequeue;

    DeviceSession(String deviceId, List<String> addresses, int startIndex, int adapterDelayMs, Events events,
                  AtomicInteger reconnects) {
        this.deviceId = deviceId;
        this.addresses = List.copyOf(addresses);
        this.startIndex = startIndex;
        this.adapterDelayMs = adapterDelayMs;
        this.events = events;
        this.reconnects = reconnects;
        this.journal = new SimJournal(deviceId);
    }

    void start() {
        Thread thread = Thread.ofVirtual().name("loadgen-" + deviceId).unstarted(this::loop);
        loop = thread;
        thread.start();
    }

    @Override
    public void close() {
        closed.set(true);
        Call call = current.get();
        if (call != null) {
            call.cancel();
        }
        Thread thread = loop;
        if (thread != null) {
            thread.interrupt();
            try {
                thread.join(5_000);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        }
    }

    private void loop() {
        long backoffMs = 1_000;
        int attempt = 0;
        while (!closed.get()) {
            if (attempt > 0) {
                reconnects.incrementAndGet();
                if (!sleepMs(backoffMs)) {
                    return;
                }
                if (backoffMs < 8_000) {
                    backoffMs *= 2;
                }
            }
            if (closed.get()) {
                return;
            }
            String addr = addresses.get(Math.floorMod(startIndex + attempt, addresses.size()));
            attempt++;
            Throwable error = attempt(addr);
            if (closed.get()) {
                return;
            }
            if (error instanceof StatusRuntimeException status && events != null) {
                events.grpcStatus(status.getStatus());
            }
        }
    }

    private Throwable attempt(String address) {
        // main.go:38 — a new client for this attempt, not a channel shared with another session.
        ManagedChannel channel = ManagedChannelBuilder.forTarget(address).usePlaintext().build();
        Call call = new Call(channel);
        current.set(call);
        Thread heartbeat = null;
        AtomicBoolean stopHeartbeat = new AtomicBoolean();
        try {
            RelayStream stream = call.stream;
            stream.send(Relay.ConnectRequest.newBuilder()
                    .setHello(Relay.DeviceHello.newBuilder()
                            .setDeviceId(deviceId)
                            .setAdapter(ADAPTER)
                            .setClientVersion(CLIENT_VERSION)
                            .addAllCapabilities(CAPABILITIES))
                    .build());
            Relay.ConnectResponse first = stream.recv();
            if (!first.hasHello()) {
                return new IllegalStateException("missing server hello"); // main.go:70-72
            }
            long generation = first.getHello().getSessionGeneration();
            if (events != null) {
                events.serverHello(deviceId, System.nanoTime());
            }
            heartbeat = Thread.ofVirtual().name("loadgen-hb-" + deviceId).unstarted(
                    () -> heartbeatLoop(stream, generation, stopHeartbeat));
            heartbeat.start();
            while (!closed.get()) {
                Inbound inbound = stream.recvStamped();
                Relay.ConnectResponse message = inbound.message();
                if (!message.hasCommand()) {
                    // main.go:108-111 — lease update, server heartbeat and disconnect notice are accepted.
                    continue;
                }
                Relay.Command command = message.getCommand();
                // Read when the message arrived, not when this loop got to it: the loop sleeps the adapter delay of
                // the previous command before it takes the next one.
                Instant received = receiptAtDequeue ? Instant.now() : inbound.received();
                if (events != null && !command.getCommandId().isEmpty()) {
                    events.commandReceived(command.getCommandId(), received);
                }
                SimJournal.Execution execution = journal.execute(generation, command, adapterDelayMs);
                if (execution.failure() != null) {
                    return execution.failure();
                }
                stream.send(Relay.ConnectRequest.newBuilder().setCommandAck(execution.ack()).build(),
                        events == null ? null : events.perCommandRecords());
            }
            return null;
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return e;
        } catch (RuntimeException e) {
            return e;
        } finally {
            stopHeartbeat.set(true);
            if (heartbeat != null) {
                heartbeat.interrupt();
            }
            call.cancel();
            channel.shutdownNow();
            try {
                channel.awaitTermination(2, TimeUnit.SECONDS);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
            if (heartbeat != null) {
                try {
                    heartbeat.join(2_000);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                }
            }
            current.compareAndSet(call, null);
        }
    }

    /** {@code main.go:82-99}. The first tick is one period after the hello, as {@code time.NewTicker} does. */
    private void heartbeatLoop(RelayStream stream, long generation, AtomicBoolean stop) {
        long next = System.nanoTime() + HEARTBEAT_NANOS;
        double battery = 87;
        while (!stop.get() && !closed.get()) {
            long wait = next - System.nanoTime();
            if (wait > 0 && !sleepNanos(wait)) {
                return;
            }
            if (stop.get() || closed.get()) {
                return;
            }
            try {
                stream.send(Relay.ConnectRequest.newBuilder()
                        .setHeartbeat(Relay.Heartbeat.newBuilder().setSessionGeneration(generation))
                        .build());
                Struct fields = Struct.newBuilder()
                        .putFields("battery_percent", Value.newBuilder().setNumberValue(battery).build())
                        .putFields("state", Value.newBuilder().setStringValue("IDLE").build())
                        .build();
                Instant now = Instant.now();
                stream.send(Relay.ConnectRequest.newBuilder()
                        .setTelemetry(Relay.Telemetry.newBuilder()
                                .setTopic("state")
                                .setFields(fields)
                                .setObservedAt(Timestamp.newBuilder()
                                        .setSeconds(now.getEpochSecond())
                                        .setNanos(now.getNano())))
                        .build());
            } catch (RuntimeException e) {
                // A failed heartbeat send ends the attempt (main.go:90-92). The stream error, not the
                // disconnect notice, is what reconnects.
                Call call = current.get();
                if (call != null) {
                    call.cancel();
                }
                return;
            }
            battery -= 0.1;
            next += HEARTBEAT_NANOS;
            long late = System.nanoTime() - next;
            if (late > 0) {
                next += HEARTBEAT_NANOS * (late / HEARTBEAT_NANOS);
            }
        }
    }

    private boolean sleepMs(long ms) {
        try {
            Thread.sleep(ms);
            return !closed.get();
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return false;
        }
    }

    private boolean sleepNanos(long nanos) {
        try {
            Thread.sleep(nanos / 1_000_000, (int) (nanos % 1_000_000));
            return !closed.get() && !Thread.currentThread().isInterrupted();
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return false;
        }
    }

    private static final class Call {
        final ManagedChannel channel;
        final RelayStream stream;

        Call(ManagedChannel channel) {
            this.channel = channel;
            this.stream = RelayStream.open(channel);
        }

        void cancel() {
            stream.cancel();
        }
    }

    /** A server message and the wall-clock time {@code onNext} handed it over. */
    record Inbound(Relay.ConnectResponse message, Instant received) {}

    /** Blocking {@code Send}/{@code Recv} over one bidi call, with a single send mutex ({@code main.go:75-80}). */
    private static final class RelayStream implements ClientResponseObserver<Relay.ConnectRequest, Relay.ConnectResponse> {

        private static final class EndOfStream extends RuntimeException {
            EndOfStream() {
                super("EOF", null, false, false);
            }
        }

        private record End(RuntimeException error) {}

        private final LinkedBlockingQueue<Object> inbound = new LinkedBlockingQueue<>();
        private final Object sendLock = new Object();
        private volatile ClientCallStreamObserver<Relay.ConnectRequest> requests;
        private volatile RuntimeException ended;

        static RelayStream open(ManagedChannel channel) {
            RelayStream stream = new RelayStream();
            DeviceRelayServiceGrpc.newStub(channel).connect(stream);
            return stream;
        }

        @Override
        public void beforeStart(ClientCallStreamObserver<Relay.ConnectRequest> requestStream) {
            requests = requestStream;
        }

        @Override
        public void onNext(Relay.ConnectResponse value) {
            inbound.add(new Inbound(value, Instant.now()));
        }

        @Override
        public void onError(Throwable t) {
            RuntimeException error = t instanceof RuntimeException r ? r : new StatusRuntimeException(Status.fromThrowable(t));
            ended = error;
            inbound.add(new End(error));
        }

        @Override
        public void onCompleted() {
            RuntimeException error = new EndOfStream();
            ended = error;
            inbound.add(new End(error));
        }

        Relay.ConnectResponse recv() throws InterruptedException {
            return recvStamped().message();
        }

        Inbound recvStamped() throws InterruptedException {
            Object next = inbound.take();
            if (next instanceof End end) {
                inbound.add(end);
                throw end.error();
            }
            return (Inbound) next;
        }

        void send(Relay.ConnectRequest message) {
            send(message, null);
        }

        void send(Relay.ConnectRequest message, PerCommandRecords records) {
            synchronized (sendLock) {
                RuntimeException end = ended;
                if (end != null) {
                    throw end;
                }
                ClientCallStreamObserver<Relay.ConnectRequest> r = requests;
                if (r == null) {
                    throw new IllegalStateException("stream not started");
                }
                Instant sent = records == null ? null : Instant.now();
                r.onNext(message);
                if (records != null) {
                    records.ack(message.getCommandAck().getCommandId(), sent);
                }
            }
        }

        void cancel() {
            synchronized (sendLock) {
                ClientCallStreamObserver<Relay.ConnectRequest> r = requests;
                if (r != null && ended == null) {
                    r.cancel("closed", null);
                }
            }
        }
    }
}
