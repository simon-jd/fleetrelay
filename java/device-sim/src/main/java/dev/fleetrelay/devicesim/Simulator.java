package dev.fleetrelay.devicesim;

import com.google.protobuf.Struct;
import com.google.protobuf.Timestamp;
import com.google.protobuf.Value;
import dev.fleetrelay.config.GoConfig;
import dev.fleetrelay.runtime.Ctx;
import fleetrelay.v1.Relay;
import io.grpc.ManagedChannel;
import io.grpc.ManagedChannelBuilder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Objects;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * {@code main} and {@code run} of {@code cmd/device-sim/main.go}: the reconnect loop across {@code GATEWAY_GRPC_ADDR}
 * and one {@code Connect} session.
 *
 * <p>Loop: dial {@code addresses[i % n]}, run the session, log WARN {@code device disconnected}, wait the backoff
 * (1 s, 2 s, 4 s, 8 s, then 8 s; never reset), or return when the signal context is done. Building the channel, starting
 * the call and the hello are all inside the attempt; their failures are the attempt's error. An execute error ends the
 * session and the loop dials again; the process does not exit.
 *
 * <p>Session: send {@code DeviceHello}, require {@code ServerHello} first, keep its generation, and send
 * {@code Heartbeat} then {@code Telemetry} on a fixed 5 s ticker ({@code heartbeat_interval_seconds} is never read).
 * The session context is cancelled only by a failed heartbeat or telemetry send, by the signal context, or by the
 * session returning. The server ending the stream does not cancel it: an execute already in its delay finishes and
 * persists, and the next send or receive then fails.
 */
final class Simulator {

    static final Duration HEARTBEAT_PERIOD = Duration.ofSeconds(5);
    static final Duration FIRST_BACKOFF = Duration.ofSeconds(1);
    static final Duration MAX_BACKOFF = Duration.ofSeconds(8);
    /**
     * When this system property names a path, the first {@code ServerHello} writes that file once. Unset: nothing is
     * written. The device-sim image sets it; no environment variable is added.
     */
    static final String READY_FILE_PROPERTY = "fleetrelay.devicesim.readyFile";
    static final List<String> CAPABILITIES =
            List.of("START_TASK", "PAUSE_TASK", "RESUME_TASK", "RETURN_HOME", "CANCEL_TASK", "QUERY_STATE");

    /** {@code select { case <-ctx.Done(): case <-time.After(d): }}. True when the wait elapsed. */
    @FunctionalInterface
    interface Sleeper {
        boolean sleep(Ctx ctx, Duration d);
    }

    /** {@code time.NewTicker(period)}. */
    @FunctionalInterface
    interface TickerFactory {
        Ticker start(Duration period);
    }

    interface Ticker {
        /** The next tick's time, or {@code null} once {@code ctx} is done. */
        Instant next(Ctx ctx);

        void stop();
    }

    /** {@code os.Exit}. Production never returns. */
    @FunctionalInterface
    interface Exit {
        void exit(int code);
    }

    /** {@code grpc.NewClient(addr, insecure)}. */
    @FunctionalInterface
    interface Dialer {
        ManagedChannel dial(String target);
    }

    private final GoConfig config;
    private final DeviceState state;
    private final Slog log;
    private final Sleeper sleeper;
    private final TickerFactory tickers;
    private final Exit exit;
    private final Dialer dialer;
    /** Set when the ready-file write has been attempted, so a later session does not rewrite or log again. */
    private final AtomicBoolean readinessNoted = new AtomicBoolean();

    Simulator(GoConfig config, DeviceState state, Slog log, Sleeper sleeper, TickerFactory tickers, Exit exit,
              Dialer dialer) {
        this.config = Objects.requireNonNull(config, "config");
        this.state = Objects.requireNonNull(state, "state");
        this.log = Objects.requireNonNull(log, "log");
        this.sleeper = Objects.requireNonNull(sleeper, "sleeper");
        this.tickers = Objects.requireNonNull(tickers, "tickers");
        this.exit = Objects.requireNonNull(exit, "exit");
        this.dialer = Objects.requireNonNull(dialer, "dialer");
    }

    static Simulator production(GoConfig config, DeviceState state, Slog log, Exit exit) {
        return new Simulator(config, state, log, Simulator::realSleep, SystemTicker::new, exit,
                target -> ManagedChannelBuilder.forTarget(target).usePlaintext().build());
    }

    /** The reconnect loop. Returns when {@code ctx} (the signal context) is done. */
    void run(Ctx ctx) {
        List<String> addresses = GoConfig.splitComma(config.str("GATEWAY_GRPC_ADDR", "stream-gateway:9090"));
        String device = config.str("DEVICE_ID", "vacuum-floor-2");
        Duration backoff = FIRST_BACKOFF;
        long next = 0;
        while (ctx.err() == null) {
            String addr = addresses.get((int) Long.remainderUnsigned(next, addresses.size()));
            next++;
            Throwable error;
            ManagedChannel channel = null;
            try {
                channel = dialer.dial(addr);
                error = session(ctx, channel, device);
            } catch (RuntimeException e) {
                error = e;
            } finally {
                if (channel != null) {
                    channel.shutdownNow();
                }
            }
            log.warn("device disconnected", "error", error, "retry", backoff);
            if (!sleeper.sleep(ctx, backoff)) {
                return;
            }
            if (backoff.compareTo(MAX_BACKOFF) < 0) {
                backoff = backoff.multipliedBy(2);
            }
        }
    }

    /** {@code run(ctx, conn, ...)}: one session. Always returns the error that ended it. */
    Throwable session(Ctx parent, ManagedChannel channel, String device) {
        Ctx sessionCtx = parent.withCancel();
        RelayStream stream = null;
        try {
            stream = RelayStream.open(channel);
            RelayStream call = stream;
            sessionCtx.addListener(call::cancel);
            stream.send(Relay.ConnectRequest.newBuilder()
                    .setHello(Relay.DeviceHello.newBuilder()
                            .setDeviceId(device)
                            .setAdapter("vacuum-sim")
                            .setClientVersion("1.0.0")
                            .addAllCapabilities(CAPABILITIES))
                    .build());
            Relay.ConnectResponse first = stream.recv();
            if (!first.hasHello()) {
                return new IllegalStateException("missing server hello");
            }
            long generation = first.getHello().getSessionGeneration();
            // The gateway sends ServerHello only after the device-row commit has returned.
            noteSessionAccepted();
            startHeartbeat(sessionCtx, stream, generation);
            while (true) {
                Relay.ConnectResponse m = stream.recv();
                if (!m.hasCommand()) {
                    continue;
                }
                Relay.Command c = m.getCommand();
                // duration("ADAPTER_DELAY_MS", 25) * time.Millisecond, with Go's wrapping int64 multiply.
                long delayNanos = config.simDelayMs("ADAPTER_DELAY_MS", 25) * 1_000_000L;
                DeviceState.Execution r = state.execute(sessionCtx, device, generation, c, delayNanos);
                if (r.failure() != null) {
                    return new DeviceState.ExecuteError("execute simulator command: " + r.failure().getMessage());
                }
                if (r.fresh() && state.persistent() && config.exactTrue("SIM_EXIT_AFTER_PERSIST")) {
                    log.warn("injected simulator exit after durable result before ACK", "command_id", c.getCommandId());
                    exit.exit(86);
                    throw new IllegalStateException("exit(86) returned");
                }
                if (config.exactTrue("DROP_FIRST_ACK") && state.firstDrop(c.getCommandId())) {
                    continue;
                }
                stream.send(Relay.ConnectRequest.newBuilder().setCommandAck(r.ack()).build());
                log.info("command acknowledged", "command_id", c.getCommandId(), "result", resultName(r.ack()));
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return e;
        } catch (RuntimeException e) {
            return e;
        } finally {
            sessionCtx.cancel();
            if (stream != null) {
                stream.cancel();
            }
        }
    }

    /** {@code ack.Result.String()}: the enum name, or the number for a value the enum does not define. */
    static String resultName(Relay.CommandAck ack) {
        Relay.AckResult r = Relay.AckResult.forNumber(ack.getResultValue());
        return r != null ? r.name() : Integer.toString(ack.getResultValue());
    }

    /**
     * One attempt per process, after the first {@code ServerHello}. A failed write is logged once and ignored; the
     * session continues, and the file is never deleted or rewritten.
     */
    private void noteSessionAccepted() {
        String path = System.getProperty(READY_FILE_PROPERTY);
        if (path == null || path.isBlank()) {
            return;
        }
        if (!readinessNoted.compareAndSet(false, true)) {
            return;
        }
        try {
            Files.writeString(Path.of(path), "ready\n", StandardCharsets.UTF_8);
            log.info("device simulator ready", "path", path);
        } catch (Exception failure) {
            log.warn("device simulator ready file", "error", failure);
        }
    }

    private void startHeartbeat(Ctx sessionCtx, RelayStream stream, long generation) {
        Ticker ticker = tickers.start(HEARTBEAT_PERIOD);
        Thread.ofPlatform().daemon().name("device-sim-heartbeat").start(() -> {
            try {
                double battery = 87;
                while (true) {
                    Instant now = ticker.next(sessionCtx);
                    if (now == null) {
                        return;
                    }
                    try {
                        stream.send(Relay.ConnectRequest.newBuilder()
                                .setHeartbeat(Relay.Heartbeat.newBuilder().setSessionGeneration(generation))
                                .build());
                    } catch (RuntimeException e) {
                        sessionCtx.cancel();
                        return;
                    }
                    Struct fields = Struct.newBuilder()
                            .putFields("battery_percent", Value.newBuilder().setNumberValue(battery).build())
                            .putFields("state", Value.newBuilder().setStringValue("IDLE").build())
                            .build();
                    try {
                        stream.send(Relay.ConnectRequest.newBuilder()
                                .setTelemetry(Relay.Telemetry.newBuilder()
                                        .setTopic("state")
                                        .setFields(fields)
                                        .setObservedAt(timestamp(now)))
                                .build());
                    } catch (RuntimeException e) {
                        sessionCtx.cancel();
                        return;
                    }
                    battery -= 0.1;
                }
            } finally {
                ticker.stop();
            }
        });
    }

    static Timestamp timestamp(Instant t) {
        return Timestamp.newBuilder().setSeconds(t.getEpochSecond()).setNanos(t.getNano()).build();
    }

    static boolean realSleep(Ctx ctx, Duration d) {
        try {
            return !ctx.awaitDone(d);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return false;
        }
    }

    /** A fixed-period ticker that, like Go's, drops ticks a slow reader missed instead of queueing them. */
    static final class SystemTicker implements Ticker {
        private final long periodNanos;
        private final Clock clock = Clock.systemUTC();
        private long nextNanos;

        SystemTicker(Duration period) {
            this.periodNanos = period.toNanos();
            this.nextNanos = System.nanoTime() + periodNanos;
        }

        @Override
        public Instant next(Ctx ctx) {
            long wait = nextNanos - System.nanoTime();
            try {
                if (wait > 0 && ctx.awaitDone(Duration.ofNanos(wait))) {
                    return null;
                }
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                return null;
            }
            if (ctx.isDone()) {
                return null;
            }
            long late = System.nanoTime() - nextNanos;
            nextNanos += periodNanos * (1 + Math.max(0, late) / periodNanos);
            return clock.instant();
        }

        @Override
        public void stop() {
            // Nothing armed: the ticker only waits inside next().
        }
    }
}
