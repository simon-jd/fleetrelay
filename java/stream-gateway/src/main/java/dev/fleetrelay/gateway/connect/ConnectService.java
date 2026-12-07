package dev.fleetrelay.gateway.connect;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;
import com.google.protobuf.Timestamp;
import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.gateway.GatewayEnvironment;
import dev.fleetrelay.gateway.GatewayThreads;
import dev.fleetrelay.gateway.ThreadLimitException;
import dev.fleetrelay.gateway.redis.GatewayRedis;
import dev.fleetrelay.relay.DeviceConnection;
import dev.fleetrelay.relay.Registry;
import dev.fleetrelay.relay.RoutedCommand;
import dev.fleetrelay.runtime.Ctx;
import fleetrelay.v1.DeviceRelayServiceGrpc;
import fleetrelay.v1.Relay;
import io.grpc.Context;
import io.grpc.Status;
import io.grpc.stub.ServerCallStreamObserver;
import io.grpc.stub.StreamObserver;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;
import java.util.concurrent.atomic.LongAdder;
import java.util.concurrent.locks.LockSupport;
import org.springframework.stereotype.Service;

/** Device Connect stream. One {@code connect-*} thread calls every outbound {@code onNext}. */
@Service
public class ConnectService extends DeviceRelayServiceGrpc.DeviceRelayServiceImplBase {

    private static final AtomicLong CONNECT_IDS = new AtomicLong();

    private final GatewayEnvironment environment;
    private final GatewayRedis redis;
    private final Registry registry;
    private final ControlClient control;
    private final GatewayThreads threads;

    public ConnectService(GatewayEnvironment environment, GatewayRedis redis, Registry registry, ControlClient control,
            GatewayThreads threads) {
        this.environment = environment;
        this.redis = redis;
        this.registry = registry;
        this.control = control;
        this.threads = threads;
    }

    @Override
    public StreamObserver<Relay.ConnectRequest> connect(StreamObserver<Relay.ConnectResponse> responseObserver) {
        ServerCallStreamObserver<Relay.ConnectResponse> server =
                (ServerCallStreamObserver<Relay.ConnectResponse>) responseObserver;
        Session session = new Session(server);
        if (threads.model().isVirtual()) {
            session.installHandlers();
            Thread thread = Thread.ofVirtual().name("connect-" + CONNECT_IDS.incrementAndGet()).unstarted(session);
            session.parked.set(thread);
            thread.start();
            return session.inbound;
        }
        // Platform mode: one platform thread per stream from the gateway's permit budget. Without a permit (or when
        // the thread cannot start) the stream is refused before run(): no openSession, registry entry or presence.
        GatewayThreads.SessionThread thread;
        try {
            thread = threads.sessionThread("connect-" + CONNECT_IDS.incrementAndGet(), session);
        } catch (ThreadLimitException rejected) {
            return session.reject();
        }
        session.installHandlers();
        session.parked.set(thread.thread());
        try {
            thread.start();
        } catch (ThreadLimitException rejected) {
            return session.reject();
        }
        return session.inbound;
    }

    private static final StreamObserver<Relay.ConnectRequest> REJECTED_INBOUND = new StreamObserver<>() {
        @Override
        public void onNext(Relay.ConnectRequest value) {
        }

        @Override
        public void onError(Throwable error) {
        }

        @Override
        public void onCompleted() {
        }
    };

    private final class Session implements Runnable {
        private final ServerCallStreamObserver<Relay.ConnectResponse> server;
        private final DeviceOutbound outbound;
        private final AtomicBoolean cancel = new AtomicBoolean();
        private final AtomicReference<Thread> parked = new AtomicReference<>();
        private final Ctx streamCtx = Ctx.background().withCancel();
        private final ConcurrentLinkedQueue<Relay.ConnectRequest> early = new ConcurrentLinkedQueue<>();
        private final ConcurrentLinkedQueue<Throwable> recvErr = new ConcurrentLinkedQueue<>();
        private final AtomicBoolean inboundClosed = new AtomicBoolean();
        private final AtomicBoolean accepted = new AtomicBoolean();
        private final AtomicBoolean finished = new AtomicBoolean();
        private final Object inboundLock = new Object();
        private volatile DeviceConnection connection;
        private volatile boolean registered;
        private volatile String deviceId = "";
        private volatile long generation;
        private volatile String presenceKey;
        private volatile String presenceRaw;
        private volatile Throwable pending;

        private final StreamObserver<Relay.ConnectRequest> inbound = new StreamObserver<>() {
            @Override
            public void onNext(Relay.ConnectRequest value) {
                boolean direct;
                synchronized (inboundLock) {
                    direct = accepted.get();
                    if (!direct) {
                        early.offer(value);
                    }
                }
                if (direct) {
                    handleInbound(value);
                } else {
                    LockSupport.unpark(parked.get());
                }
            }

            @Override
            public void onError(Throwable error) {
                offerRecv(error);
            }

            @Override
            public void onCompleted() {
                offerRecv(Status.UNKNOWN.withDescription("EOF").asRuntimeException());
            }
        };

        private Session(ServerCallStreamObserver<Relay.ConnectResponse> server) {
            this.server = server;
            ConnectHooks.DeviceOutboundFactory factory = ConnectHooks.factory;
            if (factory != null) {
                this.outbound = factory.create(server);
            } else {
                ServerOutbound production = new ServerOutbound(server);
                ConnectHooks.currentServer = production;
                this.outbound = production;
            }
        }

        /** Platform mode only: the stream got no session thread. */
        private StreamObserver<Relay.ConnectRequest> reject() {
            if (finished.compareAndSet(false, true)) {
                try {
                    server.onError(Status.RESOURCE_EXHAUSTED.withDescription("stream thread limit reached")
                            .asRuntimeException());
                } catch (RuntimeException ignored) {
                    // The call may already be closed.
                }
            }
            streamCtx.cancel();
            return REJECTED_INBOUND;
        }

        private void installHandlers() {
            LongAdder unparks = new LongAdder();
            ConnectHooks.cancelUnparks = unparks;
            Context.current().addListener(context -> {
                cancel.set(true);
                streamCtx.cancel();
                LockSupport.unpark(parked.get());
                unparks.increment();
                Runnable observed = ConnectHooks.cancelObserved;
                if (observed != null) {
                    observed.run();
                }
            }, Runnable::run);
            Runnable ready = () -> LockSupport.unpark(parked.get());
            Runnable lateCancel = () -> cancel.set(true);
            if (outbound instanceof ServerOutbound production) {
                production.setOnReadyHandler(ready);
                production.setOnCancelHandler(lateCancel);
            } else {
                server.setOnReadyHandler(ready);
                server.setOnCancelHandler(lateCancel);
                outbound.setOnReadyHandler(ready);
            }
        }

        @Override
        public void run() {
            try {
                body();
            } catch (Throwable failure) {
                pending = failure;
            } finally {
                cleanup();
                Throwable status = pending == null
                        ? Status.UNKNOWN.withDescription("EOF").asRuntimeException()
                        : pending;
                if (finished.compareAndSet(false, true)) {
                    try {
                        server.onError(status);
                    } catch (RuntimeException ignored) {
                        // The call may already be closed.
                    }
                }
            }
        }

        private void body() {
            Relay.ConnectRequest first = awaitFirst();
            Relay.DeviceHello hello = first.hasHello() ? first.getHello() : null;
            if (hello == null || hello.getDeviceId().isEmpty()) {
                throw Status.INVALID_ARGUMENT.withDescription("first message must be DeviceHello").asRuntimeException();
            }
            deviceId = hello.getDeviceId();
            List<String> capabilities = hello.getCapabilitiesList().isEmpty() ? null : hello.getCapabilitiesList();
            Device device = new Device(deviceId, deviceId, hello.getAdapter(), capabilities, GoTime.ZERO, "");
            DeviceSession opened;
            try {
                opened = control.openSession(streamCtx, device, environment.gatewayId());
            } catch (ControlClient.ControlCallException failure) {
                throw Status.UNAVAILABLE.withDescription(failure.getMessage()).asRuntimeException();
            }
            generation = opened.generation();
            PresenceBody presence = new PresenceBody(
                    environment.gatewayId(), environment.instance(), opened.id(), generation);
            presenceRaw = GoJson.write(presence);
            presenceKey = RedisKeys.presence(deviceId);
            try {
                redis.setPresence(presenceKey, presenceRaw);
            } catch (RuntimeException failure) {
                throw Status.UNAVAILABLE.withDescription("redis presence unavailable").asRuntimeException();
            }
            connection = new DeviceConnection(generation);
            registry.register(deviceId, connection);
            registered = true;
            send(serverHello(opened), false, null);
            synchronized (inboundLock) {
                accepted.set(true);
            }
            Relay.ConnectRequest queued;
            while ((queued = early.poll()) != null) {
                handleInbound(queued);
            }
            Pulse ticker = new Pulse(parked, Duration.ofSeconds(5), threads);
            try {
                sendLoop(ticker);
            } finally {
                ticker.stop();
            }
        }

        private Relay.ConnectRequest awaitFirst() {
            while (true) {
                Relay.ConnectRequest message = early.poll();
                if (message != null) {
                    return message;
                }
                Throwable error = recvErr.poll();
                if (error != null) {
                    throw asRuntime(error);
                }
                if (cancel.get() || streamCtx.isDone()) {
                    throw cancelStatus();
                }
                LockSupport.parkNanos(2_000_000L);
            }
        }

        private void sendLoop(Pulse ticker) {
            while (true) {
                Runnable choice = ConnectHooks.beforeSendChoice;
                if (choice != null) {
                    choice.run();
                }
                List<Arm> ready = new ArrayList<>(5);
                if (streamCtx.isDone() || cancel.get()) {
                    ready.add(Arm.CTX);
                }
                if (connection.isReplaced()) {
                    ready.add(Arm.REPLACED);
                }
                if (recvErr.peek() != null) {
                    ready.add(Arm.RECV);
                }
                if (connection.commandSize() > 0) {
                    ready.add(Arm.CMD);
                }
                if (ticker.poll()) {
                    ready.add(Arm.TICK);
                }
                if (ready.isEmpty()) {
                    LockSupport.parkNanos(5_000_000L);
                    continue;
                }
                // Cancel, replacement, and receive errors win over a queued command. Go's select is random and can
                // finish one command that was already ready. A command already inside send() still finishes.
                Arm arm = preferred(ready);
                switch (arm) {
                    case CTX -> throw cancelStatus();
                    case REPLACED -> throw Status.ABORTED
                            .withDescription("superseded by newer session generation")
                            .asRuntimeException();
                    case RECV -> throw asRuntime(recvErr.poll());
                    case CMD -> {
                        RoutedCommand routed = connection.pollCommand();
                        if (routed != null) {
                            Relay.ConnectResponse frame = Relay.ConnectResponse.newBuilder()
                                    .setCommand(routed.command())
                                    .build();
                            send(frame, true, routed);
                        }
                    }
                    case TICK -> {
                        if (ticker.take()) {
                            send(serverHeartbeat(), false, null);
                        }
                    }
                }
            }
        }

        private static Arm preferred(List<Arm> ready) {
            for (Arm arm : List.of(Arm.CTX, Arm.REPLACED, Arm.RECV)) {
                if (ready.contains(arm)) {
                    return arm;
                }
            }
            return ready.get(ThreadLocalRandom.current().nextInt(ready.size()));
        }

        /**
         * Shared gate for ServerHello, ServerHeartbeat, and commands. Steps 4 and 5 run only for a command.
         * A failure leaves the Redis id pending.
         */
        private void send(Relay.ConnectResponse message, boolean command, RoutedCommand routed) {
            if (cancel.get() || streamCtx.isDone()) {
                throw cancelStatus();
            }
            while (true) {
                if (cancel.get() || streamCtx.isDone()) {
                    throw cancelStatus();
                }
                boolean ready;
                synchronized (outbound) {
                    ready = outbound.isReady();
                }
                if (ready) {
                    break;
                }
                LockSupport.parkNanos(50_000_000L);
            }
            hook(ConnectHooks.beforeOnNext);
            if (cancel.get() || streamCtx.isDone()) {
                throw cancelStatus();
            }
            try {
                synchronized (outbound) {
                    outbound.onNext(message);
                }
            } catch (Throwable failure) {
                cancel.set(true);
                if (failure instanceof RuntimeException runtime) {
                    throw runtime;
                }
                throw new IllegalStateException(failure);
            }
            if (!command) {
                return;
            }
            hook(ConnectHooks.afterOnNext);
            if (cancel.get() || streamCtx.isDone()) {
                throw cancelStatus();
            }
            try {
                control.markDispatched(
                        streamCtx.withTimeout(Duration.ofSeconds(3)),
                        routed.command().getCommandId(),
                        deviceId,
                        environment.gatewayId(),
                        generation);
            } catch (ControlClient.ControlCallException failure) {
                throw Status.UNKNOWN.withDescription("persist DISPATCHED: " + failure.getMessage()).asRuntimeException();
            }
            hook(ConnectHooks.afterDispatched);
            if (cancel.get() || streamCtx.isDone()) {
                throw cancelStatus();
            }
            try {
                redis.ackDelivery(dev.fleetrelay.contract.RedisKeys.gatewayCommands(environment.gatewayId()),
                        routed.redisMessageId());
            } catch (RuntimeException failure) {
                throw Status.UNKNOWN.withDescription("ack Redis delivery: " + failure.getMessage()).asRuntimeException();
            }
        }

        private void handleInbound(Relay.ConnectRequest message) {
            if (inboundClosed.get()) {
                return;
            }
            if (message.hasHeartbeat()) {
                if (message.getHeartbeat().getSessionGeneration() == generation && presenceKey != null) {
                    try {
                        redis.refresh(presenceKey, presenceRaw, "20000");
                    } catch (RuntimeException ignored) {
                        // Heartbeat refresh errors are ignored, including a lost key.
                    }
                }
                return;
            }
            if (message.hasCommandAck()) {
                Relay.CommandAck ack = message.getCommandAck();
                if (!deviceId.equals(ack.getDeviceId())) {
                    offerRecv(Status.UNKNOWN.withDescription("ACK device mismatch").asRuntimeException());
                    return;
                }
                String result = ack.getResult() == fleetrelay.v1.Relay.AckResult.ACK_RESULT_SUCCEEDED
                        ? "SUCCEEDED"
                        : "FAILED";
                ControlClient.AckBody body = new ControlClient.AckBody(
                        ack.getDetail(),
                        ack.getDeviceId(),
                        ack.getDeviceSequence(),
                        environment.gatewayId(),
                        ack.getLeaseEpoch(),
                        result,
                        ack.getSessionGeneration());
                try {
                    control.ack(streamCtx.withTimeout(Duration.ofSeconds(3)), ack.getCommandId(), body);
                } catch (ControlClient.ControlCallException failure) {
                    offerRecv(Status.UNKNOWN.withDescription("persist ACK: " + failure.getMessage()).asRuntimeException());
                }
                return;
            }
            if (message.hasTelemetry()) {
                Relay.Telemetry telemetry = message.getTelemetry();
                redis.xadd(dev.fleetrelay.contract.RedisKeys.TELEMETRY, java.util.Map.of(
                        "device_id", deviceId,
                        "topic", telemetry.getTopic(),
                        "payload", GoStructText.format(telemetry.getFields())));
                return;
            }
            if (message.hasAlert()) {
                Relay.DeviceAlert alert = message.getAlert();
                redis.xadd(dev.fleetrelay.contract.RedisKeys.FLEET_EVENTS, java.util.Map.of(
                        "kind", "device.alert",
                        "device_id", deviceId,
                        "code", alert.getCode(),
                        "detail", alert.getDetail()));
            }
        }

        private void offerRecv(Throwable error) {
            if (inboundClosed.compareAndSet(false, true)) {
                recvErr.offer(error);
                LockSupport.unpark(parked.get());
            }
        }

        private void cleanup() {
            Runnable hook = ConnectHooks.beforeExitCleanup;
            if (hook != null) {
                hook.run();
            }
            DeviceConnection current = connection;
            if (current != null) {
                while (current.pollCommand() != null) {
                    // Drop queued commands. They stay in the PEL.
                }
            }
            if (registered) {
                registry.remove(deviceId, generation);
            }
            if (presenceKey != null && presenceRaw != null) {
                redis.deleteIfMatch(presenceKey, presenceRaw);
            }
        }

        private Relay.ConnectResponse serverHello(DeviceSession opened) {
            return Relay.ConnectResponse.newBuilder()
                    .setHello(Relay.ServerHello.newBuilder()
                            .setSessionId(opened.id())
                            .setSessionGeneration(opened.generation())
                            .setHeartbeatIntervalSeconds(5)
                            .setServerTime(now())
                            .build())
                    .build();
        }

        private static Relay.ConnectResponse serverHeartbeat() {
            return Relay.ConnectResponse.newBuilder()
                    .setHeartbeat(Relay.ServerHeartbeat.newBuilder().setServerTime(now()).build())
                    .build();
        }

        private static Timestamp now() {
            Instant instant = Instant.now();
            return Timestamp.newBuilder().setSeconds(instant.getEpochSecond()).setNanos(instant.getNano()).build();
        }

        private RuntimeException cancelStatus() {
            if (streamCtx.err() == Ctx.DEADLINE_EXCEEDED) {
                return Status.DEADLINE_EXCEEDED.withDescription("context deadline exceeded").asRuntimeException();
            }
            return Status.CANCELLED.withDescription("context canceled").asRuntimeException();
        }

        private static RuntimeException asRuntime(Throwable error) {
            if (error instanceof RuntimeException runtime) {
                return runtime;
            }
            return new IllegalStateException(error);
        }

        private static void hook(Runnable hook) {
            if (hook != null) {
                hook.run();
            }
        }
    }

    private enum Arm {
        CTX, REPLACED, RECV, CMD, TICK
    }

    /**
     * One-slot ticker. The first fire is one period after start. A fire into a full slot is dropped. Default mode: one
     * virtual {@code connect-heartbeat} thread per stream. Platform mode: a fixed-delay task on the gateway's shared
     * heartbeat scheduler; when that scheduler is already shut down the stream runs without a ticker.
     */
    static final class Pulse {
        private final AtomicBoolean pending = new AtomicBoolean();
        private final AtomicBoolean stopped = new AtomicBoolean();
        private final Thread thread;
        private final ScheduledFuture<?> scheduled;

        Pulse(AtomicReference<Thread> parked, Duration period, GatewayThreads threads) {
            long nanos = period.toNanos();
            if (threads.model().isVirtual()) {
                scheduled = null;
                thread = Thread.ofVirtual().name("connect-heartbeat").start(() -> {
                    while (!stopped.get()) {
                        LockSupport.parkNanos(nanos);
                        if (stopped.get()) {
                            return;
                        }
                        pending.set(true);
                        LockSupport.unpark(parked.get());
                    }
                });
                return;
            }
            thread = null;
            ScheduledFuture<?> future;
            try {
                future = threads.heartbeat().scheduleWithFixedDelay(() -> {
                    if (stopped.get()) {
                        return;
                    }
                    pending.set(true);
                    LockSupport.unpark(parked.get());
                }, nanos, nanos, TimeUnit.NANOSECONDS);
            } catch (RejectedExecutionException shutDown) {
                future = null;
            }
            scheduled = future;
        }

        boolean poll() {
            return pending.get() && !stopped.get();
        }

        boolean take() {
            return pending.compareAndSet(true, false);
        }

        void stop() {
            stopped.set(true);
            pending.set(false);
            if (thread != null) {
                LockSupport.unpark(thread);
            }
            if (scheduled != null) {
                scheduled.cancel(false);
            }
        }
    }

    @JsonPropertyOrder({"gateway_id", "gateway_instance", "session_id", "generation"})
    private record PresenceBody(
            @JsonProperty("gateway_id") String gatewayId,
            @JsonProperty("gateway_instance") String gatewayInstance,
            @JsonProperty("session_id") String sessionId,
            @JsonProperty("generation") long generation) {}
}
