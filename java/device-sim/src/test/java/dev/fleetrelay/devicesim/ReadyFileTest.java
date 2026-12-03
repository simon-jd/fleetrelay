package dev.fleetrelay.devicesim;

import static java.nio.charset.StandardCharsets.UTF_8;
import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.config.GoConfig;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.runtime.Ctx;
import fleetrelay.v1.DeviceRelayServiceGrpc;
import fleetrelay.v1.Relay;
import io.grpc.ManagedChannelBuilder;
import io.grpc.Server;
import io.grpc.netty.NettyServerBuilder;
import io.grpc.stub.ServerCallStreamObserver;
import io.grpc.stub.StreamObserver;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.PrintStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.FileTime;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.function.BooleanSupplier;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;
import tools.jackson.databind.JsonNode;

/**
 * The readiness marker is written once, after the first {@code ServerHello}, and only when
 * {@code fleetrelay.devicesim.readyFile} names a path.
 */
@Timeout(value = 60, unit = TimeUnit.SECONDS)
class ReadyFileTest {

    private static final Duration WAIT = Duration.ofSeconds(15);
    private static final String IMAGE_MARKER = "/tmp/fleetrelay-device-sim.ready";

    @TempDir
    Path tmp;

    @AfterEach
    void clearReadyProperty() {
        System.clearProperty(Simulator.READY_FILE_PROPERTY);
    }

    @Test
    void markerFollowsTheFirstAcceptedSessionAndSurvivesDisconnect() throws Exception {
        Path marker = tmp.resolve("ready");
        System.setProperty(Simulator.READY_FILE_PROPERTY, marker.toString());
        assertThat(Files.exists(marker)).isFalse();

        try (ServerSocket closed = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
            int refused = closed.getLocalPort();
            closed.close();
            try (Harness unreachable = new Harness(Map.of(
                    "DEVICE_ID", "sim-ready",
                    "GATEWAY_GRPC_ADDR", "127.0.0.1:" + refused)).start()) {
                unreachable.awaitLog("device disconnected");
                assertThat(Files.exists(marker)).as("failed dial writes no marker").isFalse();
                assertThat(unreachable.logs("device simulator ready")).isEmpty();
            }
        }
        assertThat(Files.exists(marker)).as("still absent before an accepted session").isFalse();

        try (FakeGateway gw = FakeGateway.start();
             Harness harness = new Harness(Map.of(
                     "DEVICE_ID", "sim-ready",
                     "GATEWAY_GRPC_ADDR", gw.target())).start()) {
            Call first = gw.nextCall();
            assertThat(first.next().hasHello()).isTrue();
            assertThat(Files.exists(marker)).as("DeviceHello alone is not an accepted session").isFalse();

            first.hello(4, 5);
            awaitTrue(() -> Files.isRegularFile(marker), "marker after ServerHello");
            byte[] stamped = Files.readAllBytes(marker);
            assertThat(new String(stamped, UTF_8)).isEqualTo("ready\n");
            Files.write(marker, "kept".getBytes(UTF_8), java.nio.file.StandardOpenOption.APPEND);
            byte[] marked = Files.readAllBytes(marker);

            first.complete();
            harness.awaitLogCount("device disconnected", 1);
            Call second = gw.nextCall();
            assertThat(second.next().hasHello()).isTrue();
            second.hello(8, 5);
            harness.tickers.await(1);
            assertThat(Files.readAllBytes(marker)).as("reconnect does not rewrite the marker").isEqualTo(marked);
            assertThat(harness.logs("device simulator ready")).hasSize(1);
        }
    }

    @Test
    void noMarkerIsWrittenWhenTheReadyFilePropertyIsUnset() throws Exception {
        System.clearProperty(Simulator.READY_FILE_PROPERTY);
        Path imageMarker = Path.of(IMAGE_MARKER);
        boolean imageExisted = Files.exists(imageMarker);
        FileTime imageTime = imageExisted ? Files.getLastModifiedTime(imageMarker) : null;
        Path stray = tmp.resolve("ready");

        try (FakeGateway gw = FakeGateway.start();
             Harness harness = new Harness(Map.of(
                     "DEVICE_ID", "sim-ready",
                     "GATEWAY_GRPC_ADDR", gw.target())).start()) {
            Call call = gw.nextCall();
            assertThat(call.next().hasHello()).isTrue();
            call.hello(1, 5);
            harness.tickers.await(0);
            call.complete();
            harness.awaitLog("device disconnected");
            assertThat(harness.logs("device simulator ready")).isEmpty();
            assertThat(harness.logs("device simulator ready file")).isEmpty();
        }

        assertThat(Files.exists(stray)).isFalse();
        try (var files = Files.list(tmp)) {
            assertThat(files.filter(Files::isRegularFile).toList()).isEmpty();
        }
        if (imageExisted) {
            assertThat(Files.getLastModifiedTime(imageMarker)).isEqualTo(imageTime);
        } else {
            assertThat(Files.exists(imageMarker)).isFalse();
        }
    }

    private static void awaitTrue(BooleanSupplier condition, String what) throws InterruptedException {
        long deadline = System.nanoTime() + WAIT.toNanos();
        while (!condition.getAsBoolean()) {
            assertThat(System.nanoTime() - deadline).as(what).isNegative();
            Thread.sleep(5);
        }
    }

    private static final class Harness implements AutoCloseable {
        final Ctx signal = Ctx.background().withCancel();
        final FakeTickers tickers = new FakeTickers();
        final ByteArrayOutputStream logBuffer = new ByteArrayOutputStream();
        private final Thread thread;

        Harness(Map<String, String> env) {
            Slog slog = new Slog(new PrintStream(logBuffer, true, UTF_8), Clock.systemUTC());
            Simulator simulator = new Simulator(GoConfig.of(env), DeviceState.memory(env.get("DEVICE_ID")), slog,
                    (ctx, delay) -> !ctx.isDone(), tickers, code -> {
                        throw new IllegalStateException("exit " + code);
                    }, target -> ManagedChannelBuilder.forTarget(target).usePlaintext().build());
            thread = Thread.ofPlatform().daemon().name("ready-file-sim").unstarted(() -> simulator.run(signal));
        }

        Harness start() {
            thread.start();
            return this;
        }

        List<JsonNode> logs(String msg) {
            List<JsonNode> out = new ArrayList<>();
            String all = logBuffer.toString(UTF_8);
            int end = all.lastIndexOf('\n');
            if (end < 0) {
                return out;
            }
            for (String line : all.substring(0, end).lines().toList()) {
                JsonNode node = GoJson.mapper().readTree(line);
                JsonNode text = node.get("msg");
                if (text != null && msg.equals(text.asString())) {
                    out.add(node);
                }
            }
            return out;
        }

        void awaitLog(String msg) throws InterruptedException {
            awaitLogCount(msg, 1);
        }

        void awaitLogCount(String msg, int count) throws InterruptedException {
            awaitTrue(() -> logs(msg).size() >= count, count + " x " + msg);
        }

        @Override
        public void close() throws InterruptedException {
            signal.cancel();
            thread.join(WAIT.toMillis());
            assertThat(thread.isAlive()).as("simulator stopped").isFalse();
        }
    }

    private static final class FakeTickers implements Simulator.TickerFactory {
        private final List<FakeTicker> tickers = new CopyOnWriteArrayList<>();

        @Override
        public Simulator.Ticker start(Duration period) {
            FakeTicker ticker = new FakeTicker();
            tickers.add(ticker);
            return ticker;
        }

        FakeTicker await(int index) throws InterruptedException {
            awaitTrue(() -> tickers.size() > index, "ticker #" + index);
            return tickers.get(index);
        }
    }

    /** Heartbeats stay parked: these tests never fire a tick. {@code next} returns when the session context ends. */
    private static final class FakeTicker implements Simulator.Ticker {
        @Override
        public Instant next(Ctx ctx) {
            while (!ctx.isDone()) {
                try {
                    if (ctx.awaitDone(Duration.ofMillis(20))) {
                        return null;
                    }
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    return null;
                }
            }
            return null;
        }

        @Override
        public void stop() {
        }
    }

    private static final class Call implements StreamObserver<Relay.ConnectRequest> {
        final BlockingQueue<Relay.ConnectRequest> frames = new LinkedBlockingQueue<>();
        private final ServerCallStreamObserver<Relay.ConnectResponse> out;

        Call(ServerCallStreamObserver<Relay.ConnectResponse> out) {
            this.out = out;
        }

        @Override
        public void onNext(Relay.ConnectRequest value) {
            frames.add(value);
        }

        @Override
        public void onError(Throwable t) {
        }

        @Override
        public void onCompleted() {
        }

        Relay.ConnectRequest next() throws InterruptedException {
            Relay.ConnectRequest frame = frames.poll(WAIT.toMillis(), TimeUnit.MILLISECONDS);
            assertThat(frame).as("next inbound frame").isNotNull();
            return frame;
        }

        synchronized void hello(long generation, int heartbeatIntervalSeconds) {
            out.onNext(Relay.ConnectResponse.newBuilder()
                    .setHello(Relay.ServerHello.newBuilder()
                            .setSessionId("session-" + generation)
                            .setSessionGeneration(generation)
                            .setHeartbeatIntervalSeconds(heartbeatIntervalSeconds)
                            .setServerTime(Simulator.timestamp(Instant.now())))
                    .build());
        }

        synchronized void complete() {
            out.onCompleted();
        }
    }

    private static final class FakeGateway implements AutoCloseable {
        final BlockingQueue<Call> calls = new LinkedBlockingQueue<>();
        private Server server;

        static FakeGateway start() throws IOException {
            FakeGateway gw = new FakeGateway();
            gw.server = NettyServerBuilder.forAddress(new InetSocketAddress("127.0.0.1", 0))
                    .addService(new DeviceRelayServiceGrpc.DeviceRelayServiceImplBase() {
                        @Override
                        public StreamObserver<Relay.ConnectRequest> connect(
                                StreamObserver<Relay.ConnectResponse> responses) {
                            ServerCallStreamObserver<Relay.ConnectResponse> out =
                                    (ServerCallStreamObserver<Relay.ConnectResponse>) responses;
                            Call call = new Call(out);
                            out.setOnCancelHandler(() -> { });
                            gw.calls.add(call);
                            return call;
                        }
                    })
                    .build()
                    .start();
            return gw;
        }

        String target() {
            return "127.0.0.1:" + server.getPort();
        }

        Call nextCall() throws InterruptedException {
            Call call = calls.poll(WAIT.toMillis(), TimeUnit.MILLISECONDS);
            assertThat(call).as("a new Connect call").isNotNull();
            return call;
        }

        @Override
        public void close() throws InterruptedException {
            server.shutdownNow();
            server.awaitTermination(10, TimeUnit.SECONDS);
        }
    }
}
