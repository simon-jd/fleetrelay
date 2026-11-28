package dev.fleetrelay.devicesim;

import static java.nio.charset.StandardCharsets.UTF_8;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.within;

import com.google.protobuf.Struct;
import com.google.protobuf.Timestamp;
import com.google.protobuf.Value;
import dev.fleetrelay.config.GoConfig;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.runtime.Ctx;
import fleetrelay.v1.DeviceRelayServiceGrpc;
import fleetrelay.v1.Relay;
import io.grpc.ManagedChannel;
import io.grpc.ManagedChannelBuilder;
import io.grpc.Server;
import io.grpc.Status;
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
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.BooleanSupplier;
import java.util.function.Predicate;
import java.util.regex.Pattern;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import tools.jackson.databind.JsonNode;

/**
 * S7 of the P2-8 design, plus amendments A1 (fixed 5 s ticker), A9 (stream end does not cancel the session context)
 * and A11 (bare relative journal path, in a child JVM).
 *
 * <p>The fake gateway is an in-process grpc-netty server on {@code 127.0.0.1:0} whose behaviour each test scripts: it
 * records every inbound {@code ConnectRequest} and sends {@code ServerHello}, commands, completion or an error as the
 * test drives it. The simulator runs in-process through its package-private constructor with a recording sleeper
 * (returns at once), a test-controlled ticker, an {@code Exit} hook that records the code and unwinds with a private
 * {@link Error}, and the production dialer shape ({@code forTarget(target).usePlaintext()}).
 */
@Timeout(value = 60, unit = TimeUnit.SECONDS)
class SimulatorProtocolIT {

    private static final Duration WAIT = Duration.ofSeconds(15);
    private static final Duration QUIET = Duration.ofMillis(200);
    private static final List<String> CAPABILITIES =
            List.of("START_TASK", "PAUSE_TASK", "RESUME_TASK", "RETURN_HOME", "CANCEL_TASK", "QUERY_STATE");
    /** Go {@code time.RFC3339Nano} in UTC with trailing fractional zeros stripped. */
    private static final String RFC3339_UTC = "\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(\\.\\d{0,8}[1-9])?Z";

    @TempDir
    Path tmp;

    // ---------------------------------------------------------------------------------------------------------------
    // Hello, fixed 5 s ticker (A1), heartbeat and telemetry.

    @Test
    void helloIsTheFirstFrameAndAServerIntervalOfNineStillSchedulesFiveSeconds() throws Exception {
        String device = "sim-hello-7";
        try (FakeGateway gw = FakeGateway.start();
             Harness h = new Harness(env("DEVICE_ID", device, "GATEWAY_GRPC_ADDR", gw.target()),
                     DeviceState.memory(device)).start()) {
            Call call = gw.nextCall();
            Relay.ConnectRequest first = call.next();
            assertThat(gw.inbound.peek()).as("first frame the gateway ever received").isSameAs(first);
            assertThat(first.getMessageCase()).isEqualTo(Relay.ConnectRequest.MessageCase.HELLO);
            Relay.DeviceHello hello = first.getHello();
            assertThat(hello.getDeviceId()).isEqualTo(device);
            assertThat(hello.getAdapter()).isEqualTo("vacuum-sim");
            assertThat(hello.getCapabilitiesList()).containsExactlyElementsOf(CAPABILITIES);
            assertThat(hello.getClientVersion()).isEqualTo("1.0.0");
            assertThat(hello).isEqualTo(Relay.DeviceHello.newBuilder()
                    .setDeviceId(device)
                    .setAdapter("vacuum-sim")
                    .addAllCapabilities(CAPABILITIES)
                    .setClientVersion("1.0.0")
                    .build());
            assertThat(h.dials).containsExactly(gw.target());
            // The heartbeat starts only after the ServerHello arrives.
            assertThat(h.tickers.periods).isEmpty();

            call.hello(41, 9);
            FakeTicker ticker = h.tickers.await(0);
            assertThat(h.tickers.periods).as("A1: heartbeat_interval_seconds is never read")
                    .containsExactly(Duration.ofSeconds(5));
            assertThat(call.poll(QUIET)).as("nothing is sent before the first tick").isNull();

            Instant tick1 = Instant.parse("2026-11-27T10:15:30.123456789Z");
            ticker.fire(tick1);
            assertHeartbeat(call.next(), 41);
            assertTelemetry(call.next(), 87.0, tick1);
            assertThat(call.poll(QUIET)).as("exactly one heartbeat and one telemetry per tick").isNull();

            Instant tick2 = Instant.parse("2026-11-27T10:15:35Z");
            ticker.fire(tick2);
            assertHeartbeat(call.next(), 41);
            assertTelemetry(call.next(), 87.0 - 0.1, tick2);
            assertThat(call.poll(QUIET)).isNull();
            assertThat(h.tickers.periods).containsExactly(Duration.ofSeconds(5));
            assertThat(h.sleeps).isEmpty();
        }
    }

    // ---------------------------------------------------------------------------------------------------------------
    // ACK mapping.

    @Test
    void acksCarryEveryFieldAndAreLoggedWithTheEnumName() throws Exception {
        String device = "sim-ack";
        try (DeviceState state = DeviceState.memory(device);
             FakeGateway gw = FakeGateway.start();
             Harness h = new Harness(env("DEVICE_ID", device, "GATEWAY_GRPC_ADDR", gw.target(),
                     "ADAPTER_DELAY_MS", "0"), state).start()) {
            Call call = gw.nextCall();
            assertThat(call.next().hasHello()).isTrue();
            call.hello(7, 15);
            // Later non-commands are skipped.
            call.send(Relay.ConnectResponse.newBuilder()
                    .setLeaseUpdate(Relay.LeaseUpdate.newBuilder().setLeaseId("lease-1").setLeaseEpoch(99)).build());
            call.send(Relay.ConnectResponse.newBuilder()
                    .setHeartbeat(Relay.ServerHeartbeat.newBuilder().setServerTime(Simulator.timestamp(Instant.now())))
                    .build());

            Relay.Command ok = TestFixtures.command("cmd-ok", 1, 3, 7);
            call.command(ok);
            assertThat(call.nextAck()).isEqualTo(Relay.CommandAck.newBuilder()
                    .setCommandId("cmd-ok")
                    .setResult(Relay.AckResult.ACK_RESULT_SUCCEEDED)
                    .setDetail("executed by deterministic simulator")
                    .setSessionGeneration(7)
                    .setLeaseEpoch(3)
                    .setDeviceSequence(1)
                    .setDeviceId(device)
                    .build());

            Relay.Command bad = TestFixtures.command("cmd-bad", 2, 3, 7).toBuilder().clearExpiresAt().build();
            call.command(bad);
            assertThat(call.nextAck()).isEqualTo(Relay.CommandAck.newBuilder()
                    .setCommandId("cmd-bad")
                    .setResult(Relay.AckResult.ACK_RESULT_REJECTED)
                    .setDetail("invalid_command")
                    .setSessionGeneration(7)
                    .setLeaseEpoch(3)
                    .setDeviceSequence(2)
                    .setDeviceId(device)
                    .build());

            // The ack carries the hello's generation, not the command's.
            Relay.Command stale = TestFixtures.command("cmd-stale", 3, 3, 6);
            call.command(stale);
            assertThat(call.nextAck()).isEqualTo(Relay.CommandAck.newBuilder()
                    .setCommandId("cmd-stale")
                    .setResult(Relay.AckResult.ACK_RESULT_REJECTED)
                    .setDetail("stale_session")
                    .setSessionGeneration(7)
                    .setLeaseEpoch(3)
                    .setDeviceSequence(3)
                    .setDeviceId(device)
                    .build());
            assertThat(call.poll(QUIET)).isNull();

            h.awaitLogCount("command acknowledged", 3);
            List<String> raw = h.rawLines("command acknowledged");
            assertThat(raw).hasSize(3);
            assertThat(raw.get(0)).matches(line("INFO", "command acknowledged",
                    "\"command_id\":\"cmd-ok\",\"result\":\"ACK_RESULT_SUCCEEDED\""));
            assertThat(raw.get(1)).matches(line("INFO", "command acknowledged",
                    "\"command_id\":\"cmd-bad\",\"result\":\"ACK_RESULT_REJECTED\""));
            assertThat(raw.get(2)).matches(line("INFO", "command acknowledged",
                    "\"command_id\":\"cmd-stale\",\"result\":\"ACK_RESULT_REJECTED\""));
            assertThat(state.snapshot().effects()).isEqualTo(1);
            assertThat(state.snapshot().executed()).containsOnlyKeys("cmd-ok");
            assertThat(h.exits).isEmpty();
        }
    }

    @Test
    void aFirstFrameThatIsNotServerHelloIsMissingServerHelloAndRedials() throws Exception {
        String device = "sim-nohello";
        try (DeviceState state = DeviceState.memory(device);
             FakeGateway gw = FakeGateway.start();
             Harness h = new Harness(env("DEVICE_ID", device, "GATEWAY_GRPC_ADDR", gw.target(),
                     "ADAPTER_DELAY_MS", "0"), state).start()) {
            Call call1 = gw.nextCall();
            assertThat(call1.next().hasHello()).isTrue();
            call1.command(TestFixtures.command("early", 1, 1, 0));
            JsonNode warn = h.awaitLog(n -> isMsg(n, "device disconnected"));
            assertThat(warn.get("level").asString()).isEqualTo("WARN");
            assertThat(warn.get("error").asString()).isEqualTo("missing server hello");
            assertThat(warn.get("retry").isIntegralNumber()).isTrue();
            assertThat(warn.get("retry").asLong()).isEqualTo(1_000_000_000L);

            Call call2 = gw.nextCall();
            assertThat(call2.next().hasHello()).isTrue();
            call2.hello(2, 5);
            h.tickers.await(0);
            assertThat(h.sleeps).containsExactly(Duration.ofSeconds(1));
            assertThat(state.snapshot().effects()).as("the early command is not executed").isZero();
            assertThat(call1.drain()).noneMatch(Relay.ConnectRequest::hasCommandAck);
        }
    }

    // ---------------------------------------------------------------------------------------------------------------
    // DROP_FIRST_ACK per command id.

    @ParameterizedTest(name = "file journal: {0}")
    @ValueSource(booleans = {false, true})
    void dropFirstAckDropsEachIdsFirstAckAndAcksItsRedelivery(boolean fileJournal) throws Exception {
        String device = "sim-drop";
        Path journal = tmp.resolve("journal.json");
        try (DeviceState state = fileJournal
                     ? DeviceState.open(journal.toString(), device)
                     : DeviceState.memory(device);
             FakeGateway gw = FakeGateway.start();
             Harness h = new Harness(env("DEVICE_ID", device, "GATEWAY_GRPC_ADDR", gw.target(),
                     "ADAPTER_DELAY_MS", "0", "DROP_FIRST_ACK", "true"), state).start()) {
            Call call = gw.nextCall();
            assertThat(call.next().hasHello()).isTrue();
            call.hello(3, 5);
            Relay.Command a = TestFixtures.command("drop-a", 1, 1, 3);
            Relay.Command b = TestFixtures.command("drop-b", 2, 1, 3);
            call.command(a);
            call.command(b);
            call.command(a);
            call.command(b);

            // A single process-wide drop flag would ack b first (and three times in total).
            assertThat(call.nextAck()).isEqualTo(succeeded(a, device, 3));
            assertThat(call.nextAck()).isEqualTo(succeeded(b, device, 3));
            assertThat(call.poll(QUIET)).as("no third ack").isNull();

            h.awaitLogCount("command acknowledged", 2);
            assertThat(h.logs("command acknowledged")).extracting(n -> n.get("command_id").asString())
                    .containsExactly("drop-a", "drop-b");
            assertThat(state.snapshot().effects()).isEqualTo(2);
            assertThat(state.snapshot().executed()).containsOnlyKeys("drop-a", "drop-b");
            if (fileJournal) {
                JsonNode file = readJournal(journal);
                assertThat(file.get("simulated_effects").asLong()).isEqualTo(2);
                assertThat(file.get("executed").has("drop-a")).isTrue();
                assertThat(file.get("executed").has("drop-b")).isTrue();
            }
            assertThat(h.exits).isEmpty();
        }
    }

    // ---------------------------------------------------------------------------------------------------------------
    // Reconnect loop.

    @Test
    void anEmptyFirstTargetIsAnAttemptErrorAndTheSecondTargetCompletesTheHello() throws Exception {
        String device = "sim-empty";
        try (FakeGateway gw = FakeGateway.start();
             Harness h = new Harness(env("DEVICE_ID", device, "GATEWAY_GRPC_ADDR", "," + gw.target()),
                     DeviceState.memory(device)).start()) {
            Call call = gw.nextCall();
            assertThat(call.next().getHello().getDeviceId()).isEqualTo(device);
            call.hello(12, 5);
            h.tickers.await(0);

            assertThat(h.dials).containsExactly("", gw.target());
            assertThat(h.sleeps).containsExactly(Duration.ofSeconds(1));
            List<JsonNode> warns = h.logs("device disconnected");
            assertThat(warns).hasSize(1);
            JsonNode warn = warns.get(0);
            assertThat(warn.get("level").asString()).isEqualTo("WARN");
            assertThat(warn.get("error").isString()).as("error of the empty target: %s", warn).isTrue();
            assertThat(warn.get("error").asString()).isNotEmpty();
            assertThat(warn.get("retry").isIntegralNumber()).isTrue();
            assertThat(warn.get("retry").asLong()).isEqualTo(1_000_000_000L);
            assertThat(h.rawLines("device disconnected").get(0))
                    .matches(line("WARN", "device disconnected", "\"error\":\".+\",\"retry\":1000000000"));
            assertThat(h.exits).isEmpty();
        }
    }

    @Test
    void aStreamErrorOnTheFirstAddressDialsTheSecondWithBackoffOneThenTwoSeconds() throws Exception {
        String device = "sim-two";
        try (FakeGateway gwA = FakeGateway.start();
             FakeGateway gwB = FakeGateway.start();
             Harness h = new Harness(env("DEVICE_ID", device,
                     "GATEWAY_GRPC_ADDR", gwA.target() + ", " + gwB.target()), DeviceState.memory(device)).start()) {
            Call a1 = gwA.nextCall();
            assertThat(a1.next().hasHello()).isTrue();
            a1.hello(1, 5);
            h.tickers.await(0);
            a1.fail(Status.UNAVAILABLE.withDescription("gateway A restarting"));

            Call b1 = gwB.nextCall();
            assertThat(b1.next().hasHello()).isTrue();
            assertThat(h.sleeps).containsExactly(Duration.ofSeconds(1));
            b1.hello(2, 5);
            h.tickers.await(1);
            // The backoff is not reset after a session that completed its hello.
            b1.fail(Status.UNAVAILABLE.withDescription("gateway B restarting"));

            Call a2 = gwA.nextCall();
            assertThat(a2.next().hasHello()).isTrue();
            assertThat(h.sleeps).containsExactly(Duration.ofSeconds(1), Duration.ofSeconds(2));
            assertThat(h.dials).containsExactly(gwA.target(), gwB.target(), gwA.target());
            List<JsonNode> warns = h.logs("device disconnected");
            assertThat(warns).hasSize(2);
            assertThat(warns.get(0).get("error").asString()).contains("gateway A restarting");
            assertThat(warns.get(0).get("retry").asLong()).isEqualTo(1_000_000_000L);
            assertThat(warns.get(1).get("error").asString()).contains("gateway B restarting");
            assertThat(warns.get(1).get("retry").asLong()).isEqualTo(2_000_000_000L);
            assertThat(gwB.calls).isEmpty();
            assertThat(h.exits).isEmpty();
        }
    }

    @Test
    void backoffDoublesToEightSecondsAndStaysThere() throws Exception {
        int closedPort;
        try (ServerSocket s = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
            closedPort = s.getLocalPort();
        }
        String target = "127.0.0.1:" + closedPort;
        try (Harness h = new Harness(env("DEVICE_ID", "sim-backoff", "GATEWAY_GRPC_ADDR", target),
                DeviceState.memory("sim-backoff"))) {
            h.stopAfterSleeps = 6;
            h.start();
            h.join();
            assertThat(h.thrown.get()).isNull();
            assertThat(h.returned).isTrue();
            assertThat(h.sleeps).containsExactly(Duration.ofSeconds(1), Duration.ofSeconds(2), Duration.ofSeconds(4),
                    Duration.ofSeconds(8), Duration.ofSeconds(8), Duration.ofSeconds(8));
            assertThat(h.logs("device disconnected")).extracting(n -> n.get("retry").asLong())
                    .containsExactly(1_000_000_000L, 2_000_000_000L, 4_000_000_000L, 8_000_000_000L,
                            8_000_000_000L, 8_000_000_000L);
            assertThat(h.dials).hasSize(6).containsOnly(target);
            assertThat(h.exits).isEmpty();
        }
    }

    // ---------------------------------------------------------------------------------------------------------------
    // SIM_EXIT_AFTER_PERSIST.

    @Test
    void exitAfterPersistRecords86SendsNoAckAndTheRestartReplaysWithoutASecondExit() throws Exception {
        String device = "sim-exit";
        Path journal = tmp.resolve("journal.json");
        Relay.Command c = TestFixtures.command("exit-1", 5, 2, 9);
        try (DeviceState state = DeviceState.open(journal.toString(), device);
             FakeGateway gw = FakeGateway.start();
             Harness h = new Harness(env("DEVICE_ID", device, "GATEWAY_GRPC_ADDR", gw.target(),
                     "DEVICE_JOURNAL_PATH", journal.toString(), "ADAPTER_DELAY_MS", "0",
                     "SIM_EXIT_AFTER_PERSIST", "true"), state).start()) {
            Call call = gw.nextCall();
            assertThat(call.next().hasHello()).isTrue();
            call.hello(9, 5);
            call.command(c);
            h.join();
            assertThat(h.exits).containsExactly(86);
            assertThat(h.thrown.get()).isInstanceOf(ExitCalled.class);
            assertThat(h.returned).isFalse();
            assertThat(call.ended.get(WAIT.toMillis(), TimeUnit.MILLISECONDS)).isNotNull();
            assertThat(call.drain()).as("no ack before the exit").noneMatch(Relay.ConnectRequest::hasCommandAck);
            assertThat(h.logs("command acknowledged")).isEmpty();
            List<String> raw = h.rawLines("injected simulator exit after durable result before ACK");
            assertThat(raw).hasSize(1);
            assertThat(raw.get(0)).matches(line("WARN", "injected simulator exit after durable result before ACK",
                    "\"command_id\":\"exit-1\""));
            assertThat(h.logs("device disconnected")).isEmpty();
            JsonNode file = readJournal(journal);
            assertThat(file.get("simulated_effects").asLong()).isEqualTo(1);
            assertThat(file.get("last_sequence").asLong()).isEqualTo(5);
            assertThat(file.get("executed").get("exit-1").get("result").asInt()).isEqualTo(1);
        }

        // The restarted process (both flags true) replays the cached result: fresh is false, so no second exit, and
        // the id's first ack is then the one DROP_FIRST_ACK drops.
        try (DeviceState state = DeviceState.open(journal.toString(), device);
             FakeGateway gw = FakeGateway.start();
             Harness h = new Harness(env("DEVICE_ID", device, "GATEWAY_GRPC_ADDR", gw.target(),
                     "DEVICE_JOURNAL_PATH", journal.toString(), "ADAPTER_DELAY_MS", "0",
                     "SIM_EXIT_AFTER_PERSIST", "true", "DROP_FIRST_ACK", "true"), state).start()) {
            assertThat(state.snapshot().effects()).isEqualTo(1);
            Call call = gw.nextCall();
            assertThat(call.next().hasHello()).isTrue();
            call.hello(10, 5);
            call.command(c.toBuilder().setSessionGeneration(10).build());
            call.command(c.toBuilder().setSessionGeneration(10).build());
            assertThat(call.nextAck()).isEqualTo(succeeded(c, device, 10));
            assertThat(call.poll(QUIET)).isNull();
            assertThat(h.exits).isEmpty();
            assertThat(state.snapshot().effects()).isEqualTo(1);
            assertThat(readJournal(journal).get("simulated_effects").asLong()).isEqualTo(1);
        }
    }

    @Test
    void withBothFlagsTheExitWinsOverTheDropOnAFreshResult() throws Exception {
        String device = "sim-both";
        Path journal = tmp.resolve("journal.json");
        try (DeviceState state = DeviceState.open(journal.toString(), device);
             FakeGateway gw = FakeGateway.start();
             Harness h = new Harness(env("DEVICE_ID", device, "GATEWAY_GRPC_ADDR", gw.target(),
                     "DEVICE_JOURNAL_PATH", journal.toString(), "ADAPTER_DELAY_MS", "0",
                     "SIM_EXIT_AFTER_PERSIST", "true", "DROP_FIRST_ACK", "true"), state).start()) {
            Call call = gw.nextCall();
            assertThat(call.next().hasHello()).isTrue();
            call.hello(1, 5);
            call.command(TestFixtures.command("both-1", 1, 1, 1));
            // A drop check ahead of the exit check would swallow the ack and keep running instead.
            h.join();
            assertThat(h.exits).containsExactly(86);
            assertThat(h.thrown.get()).isInstanceOf(ExitCalled.class);
            assertThat(h.logs("injected simulator exit after durable result before ACK"))
                    .extracting(n -> n.get("command_id").asString()).containsExactly("both-1");
            assertThat(readJournal(journal).get("simulated_effects").asLong()).isEqualTo(1);
        }
    }

    @Test
    void exitAfterPersistDoesNotFireWithoutAJournalPath() throws Exception {
        String device = "sim-noexit";
        try (DeviceState state = DeviceState.open("", device);
             FakeGateway gw = FakeGateway.start();
             Harness h = new Harness(env("DEVICE_ID", device, "GATEWAY_GRPC_ADDR", gw.target(),
                     "DEVICE_JOURNAL_PATH", "", "ADAPTER_DELAY_MS", "0", "SIM_EXIT_AFTER_PERSIST", "true"),
                     state).start()) {
            Call call = gw.nextCall();
            assertThat(call.next().hasHello()).isTrue();
            call.hello(4, 5);
            Relay.Command c = TestFixtures.command("noexit-1", 1, 1, 4);
            call.command(c);
            assertThat(call.nextAck()).isEqualTo(succeeded(c, device, 4));
            h.awaitLogCount("command acknowledged", 1);
            assertThat(h.exits).isEmpty();
            assertThat(h.logs("injected simulator exit after durable result before ACK")).isEmpty();
            assertThat(state.snapshot().effects()).isEqualTo(1);
            try (Stream<Path> entries = Files.list(tmp)) {
                assertThat(entries).as("memory journal writes nothing").isEmpty();
            }
        }
    }

    // ---------------------------------------------------------------------------------------------------------------
    // Execute errors reconnect and never exit.

    @Test
    void aPersistFailureReconnectsFailsClosedInTheNextSessionAndNeverExits() throws Exception {
        String device = "sim-fail";
        Path journal = tmp.resolve("journal.json");
        try (DeviceState state = DeviceState.open(journal.toString(), device);
             FakeGateway gw = FakeGateway.start();
             Harness h = new Harness(env("DEVICE_ID", device, "GATEWAY_GRPC_ADDR", gw.target(),
                     "DEVICE_JOURNAL_PATH", journal.toString(), "ADAPTER_DELAY_MS", "0",
                     "SIM_EXIT_AFTER_PERSIST", "true"), state).start()) {
            state.setPath(tmp.resolve("missing").resolve("journal.json"));
            Call call1 = gw.nextCall();
            assertThat(call1.next().hasHello()).isTrue();
            call1.hello(2, 5);
            call1.command(TestFixtures.command("fail-a", 1, 1, 2));

            JsonNode warn1 = h.awaitLog(n -> isMsg(n, "device disconnected"));
            assertThat(warn1.get("level").asString()).isEqualTo("WARN");
            assertThat(warn1.get("error").asString()).startsWith("execute simulator command: ")
                    .doesNotContain(DeviceState.PERSIST_FAILED);
            assertThat(warn1.get("retry").asLong()).isEqualTo(1_000_000_000L);
            assertThat(call1.ended.get(WAIT.toMillis(), TimeUnit.MILLISECONDS)).isNotNull();

            Call call2 = gw.nextCall();
            assertThat(call2.next().getHello().getDeviceId()).isEqualTo(device);
            assertThat(state.failed()).isTrue();
            assertThat(state.snapshot().effects()).isZero();
            // Even with the path restored, the process stays fail-closed until it restarts.
            state.setPath(journal);
            call2.hello(3, 5);
            call2.command(TestFixtures.command("fail-b", 2, 1, 3));

            h.awaitLogCount("device disconnected", 2);
            JsonNode warn2 = h.logs("device disconnected").get(1);
            assertThat(warn2.get("error").asString())
                    .isEqualTo("execute simulator command: journal persistence failed; restart required");
            assertThat(warn2.get("retry").asLong()).isEqualTo(2_000_000_000L);

            Call call3 = gw.nextCall();
            assertThat(call3.next().hasHello()).isTrue();
            assertThat(h.sleeps).containsExactly(Duration.ofSeconds(1), Duration.ofSeconds(2));
            assertThat(h.exits).isEmpty();
            assertThat(h.logs("injected simulator exit after durable result before ACK")).isEmpty();
            assertThat(call1.drain()).noneMatch(Relay.ConnectRequest::hasCommandAck);
            assertThat(call2.drain()).noneMatch(Relay.ConnectRequest::hasCommandAck);
            assertThat(state.snapshot().effects()).isZero();
            assertThat(journal).doesNotExist();
            assertThat(tmp.resolve("journal.json.lock")).exists();
            assertThat(tmp.resolve("missing")).doesNotExist();
            assertThat(tempEntries(tmp)).isEmpty();
        }
    }

    @Test
    void signalCancelDuringTheDelayIsAnExecuteErrorAndRunReturnsWithoutExit() throws Exception {
        String device = "sim-cancel";
        Path journal = tmp.resolve("journal.json");
        EnteringWaiter waiter = new EnteringWaiter();
        try (DeviceState state = DeviceState.open(journal.toString(), device, NioJournalDisk.INSTANCE,
                Clock.systemUTC(), waiter);
             FakeGateway gw = FakeGateway.start();
             Harness h = new Harness(env("DEVICE_ID", device, "GATEWAY_GRPC_ADDR", gw.target(),
                     "ADAPTER_DELAY_MS", "60000", "SIM_EXIT_AFTER_PERSIST", "true"), state).start()) {
            Call call = gw.nextCall();
            assertThat(call.next().hasHello()).isTrue();
            call.hello(6, 5);
            call.command(TestFixtures.command("cancel-1", 1, 1, 6));
            assertThat(waiter.entered.await(WAIT.toMillis(), TimeUnit.MILLISECONDS)).isTrue();
            assertThat(waiter.delayNanos.get()).isEqualTo(60_000L * 1_000_000L);

            h.signal.cancel();
            h.join();
            assertThat(h.thrown.get()).isNull();
            assertThat(h.returned).isTrue();
            assertThat(h.exits).isEmpty();
            assertThat(waiter.result.get()).isFalse();
            List<JsonNode> warns = h.logs("device disconnected");
            assertThat(warns).hasSize(1);
            assertThat(warns.get(0).get("error").asString()).isEqualTo("execute simulator command: context canceled");
            assertThat(h.sleeps).containsExactly(Duration.ofSeconds(1));
            assertThat(gw.calls).as("run returned; no new dial").isEmpty();
            assertThat(call.drain()).noneMatch(Relay.ConnectRequest::hasCommandAck);
            assertThat(state.snapshot().effects()).isZero();
            assertThat(state.failed()).isFalse();
            assertThat(journal).doesNotExist();
        }
    }

    @Test
    void aFailedHeartbeatSendCancelsTheDelayAndTheLoopDialsAgainWithoutExit() throws Exception {
        String device = "sim-hbfail";
        Path journal = tmp.resolve("journal.json");
        EnteringWaiter waiter = new EnteringWaiter();
        try (DeviceState state = DeviceState.open(journal.toString(), device, NioJournalDisk.INSTANCE,
                Clock.systemUTC(), waiter);
             FakeGateway gw = FakeGateway.start();
             Harness h = new Harness(env("DEVICE_ID", device, "GATEWAY_GRPC_ADDR", gw.target(),
                     "ADAPTER_DELAY_MS", "60000", "SIM_EXIT_AFTER_PERSIST", "true"), state).start()) {
            Call call1 = gw.nextCall();
            assertThat(call1.next().hasHello()).isTrue();
            call1.hello(8, 5);
            FakeTicker ticker = h.tickers.await(0);
            call1.command(TestFixtures.command("hb-1", 1, 1, 8));
            assertThat(waiter.entered.await(WAIT.toMillis(), TimeUnit.MILLISECONDS)).isTrue();
            call1.complete();
            // The end alone does not cancel the delay; the heartbeat send that fails on the ended call does. A tick
            // is fired until the simulator has seen the end (bounded by the deadline).
            long deadline = System.nanoTime() + WAIT.toNanos();
            while (h.logs("device disconnected").isEmpty()) {
                assertThat(System.nanoTime() - deadline).as("heartbeat failure observed").isNegative();
                ticker.fire(Instant.now());
                Thread.sleep(20);
            }
            JsonNode warn = h.logs("device disconnected").get(0);
            assertThat(warn.get("error").asString()).isEqualTo("execute simulator command: context canceled");
            assertThat(warn.get("retry").asLong()).isEqualTo(1_000_000_000L);
            assertThat(waiter.result.get()).isFalse();

            Call call2 = gw.nextCall();
            assertThat(call2.next().hasHello()).isTrue();
            assertThat(h.sleeps).containsExactly(Duration.ofSeconds(1));
            assertThat(h.exits).isEmpty();
            assertThat(state.snapshot().effects()).as("a cancelled wait persists nothing").isZero();
            assertThat(state.failed()).isFalse();
            assertThat(journal).doesNotExist();
            assertThat(call1.drain()).noneMatch(Relay.ConnectRequest::hasCommandAck);
        }
    }

    // ---------------------------------------------------------------------------------------------------------------
    // A9: the inbound stream ending does not cancel the session context.

    @Test
    void streamEndDuringTheDelayStillPersistsThenRedialsWithASessionLocalBattery() throws Exception {
        String device = "sim-a9";
        Path journal = tmp.resolve("journal.json");
        EnteringWaiter waiter = new EnteringWaiter();
        try (DeviceState state = DeviceState.open(journal.toString(), device, NioJournalDisk.INSTANCE,
                Clock.systemUTC(), waiter);
             FakeGateway gw = FakeGateway.start();
             Harness h = new Harness(env("DEVICE_ID", device, "GATEWAY_GRPC_ADDR", gw.target(),
                     "DEVICE_JOURNAL_PATH", journal.toString(), "ADAPTER_DELAY_MS", "300"), state).start()) {
            Call call1 = gw.nextCall();
            assertThat(call1.next().hasHello()).isTrue();
            call1.hello(4, 5);
            FakeTicker ticker1 = h.tickers.await(0);
            // One tick while the stream is healthy, so the first session's battery has moved off 87.
            Instant t1 = Instant.parse("2026-11-27T11:00:00Z");
            ticker1.fire(t1);
            assertHeartbeat(call1.next(), 4);
            assertTelemetry(call1.next(), 87.0, t1);

            call1.command(TestFixtures.command("a9-1", 1, 1, 4));
            assertThat(waiter.entered.await(WAIT.toMillis(), TimeUnit.MILLISECONDS)).isTrue();
            assertThat(waiter.delayNanos.get()).isEqualTo(300_000_000L);
            call1.complete();
            // No tick fires from here on in this session.

            JsonNode warn = h.awaitLog(n -> isMsg(n, "device disconnected"));
            assertThat(waiter.result.get()).as("the delay completed; it was not cancelled").isTrue();
            assertThat(warn.get("error").asString()).as("ack send or next receive saw the end").isEqualTo("EOF");
            assertThat(warn.get("retry").asLong()).isEqualTo(1_000_000_000L);
            JsonNode file = readJournal(journal);
            assertThat(file.get("simulated_effects").asLong()).isEqualTo(1);
            assertThat(file.get("executed").has("a9-1")).isTrue();
            assertThat(state.snapshot().effects()).isEqualTo(1);
            assertThat(state.failed()).isFalse();
            assertThat(tempEntries(tmp)).isEmpty();

            Call call2 = gw.nextCall();
            assertThat(call2.next().getHello().getDeviceId()).isEqualTo(device);
            call2.hello(5, 5);
            FakeTicker ticker2 = h.tickers.await(1);
            assertThat(ticker2).isNotSameAs(ticker1);
            Instant t2 = Instant.parse("2026-11-27T11:00:05.5Z");
            ticker2.fire(t2);
            assertHeartbeat(call2.next(), 5);
            assertTelemetry(call2.next(), 87.0, t2);
            awaitTrue(() -> ticker1.stopped, "the first session's ticker is stopped");
            assertThat(h.tickers.periods).containsExactly(Duration.ofSeconds(5), Duration.ofSeconds(5));
            assertThat(h.exits).isEmpty();
        }
    }

    // ---------------------------------------------------------------------------------------------------------------
    // A11: a bare relative journal path, in a child JVM.

    @Test
    void childProcessWithABareJournalPathExits86AfterPersistingInItsWorkingDirectory() throws Exception {
        Path work = Files.createDirectory(tmp.resolve("work"));
        try (FakeGateway gw = FakeGateway.start()) {
            ProcessBuilder pb = new ProcessBuilder(GoTool.javaCommand("dev.fleetrelay.devicesim.DeviceSimApplication"));
            pb.directory(work.toFile());
            Map<String, String> childEnv = pb.environment();
            for (String k : List.of("DEVICE_JOURNAL_PATH", "SIM_EXIT_AFTER_PERSIST", "DEVICE_ID", "GATEWAY_GRPC_ADDR",
                    "ADAPTER_DELAY_MS", "DROP_FIRST_ACK")) {
                childEnv.remove(k);
            }
            childEnv.put("DEVICE_JOURNAL_PATH", "journal.json");
            childEnv.put("SIM_EXIT_AFTER_PERSIST", "true");
            childEnv.put("DEVICE_ID", "sim-1");
            childEnv.put("GATEWAY_GRPC_ADDR", gw.target());
            childEnv.put("ADAPTER_DELAY_MS", "0");
            Process p = pb.start();
            try {
                p.getOutputStream().close();
                CompletableFuture<byte[]> out = GoTool.drain(p.getInputStream());
                CompletableFuture<byte[]> err = GoTool.drain(p.getErrorStream());
                Call call = gw.calls.poll(45, TimeUnit.SECONDS);
                assertThat(call).as("the child dialed the gateway; stderr so far is drained after exit").isNotNull();
                Relay.ConnectRequest hello = call.next();
                assertThat(hello.getHello().getDeviceId()).isEqualTo("sim-1");
                call.hello(11, 5);
                Relay.Command c = TestFixtures.command("child-1", 1, 1, 11);
                call.command(c);
                assertThat(p.waitFor(30, TimeUnit.SECONDS)).as("child exits").isTrue();
                String stdout = new String(out.get(10, TimeUnit.SECONDS), UTF_8);
                String stderr = new String(err.get(10, TimeUnit.SECONDS), UTF_8);
                assertThat(p.exitValue()).as("exit code; stdout=%s stderr=%s", stdout, stderr).isEqualTo(86);

                call.ended.get(WAIT.toMillis(), TimeUnit.MILLISECONDS);
                assertThat(call.drain()).as("no ack before exit 86").noneMatch(Relay.ConnectRequest::hasCommandAck);
                assertThat(work.resolve("journal.json")).isRegularFile();
                assertThat(work.resolve("journal.json.lock")).isRegularFile();
                assertThat(tempEntries(work)).isEmpty();
                JsonNode file = readJournal(work.resolve("journal.json"));
                assertThat(file.get("device_id").asString()).isEqualTo("sim-1");
                assertThat(file.get("simulated_effects").asLong()).isEqualTo(1);
                assertThat(file.get("executed").has("child-1")).isTrue();

                List<String> lines = stdout.lines().filter(l -> !l.isEmpty()).toList();
                assertThat(lines).as("stdout holds only slog lines: %s", stdout).allSatisfy(l -> {
                    JsonNode n = GoJson.mapper().readTree(l);
                    assertThat(n.has("time") && n.has("level") && n.has("msg")).isTrue();
                });
                List<JsonNode> injected = lines.stream().map(l -> GoJson.mapper().readTree(l))
                        .filter(n -> isMsg(n, "injected simulator exit after durable result before ACK")).toList();
                assertThat(injected).as("stdout: %s", stdout).hasSize(1);
                assertThat(injected.get(0).get("level").asString()).isEqualTo("WARN");
                assertThat(injected.get(0).get("command_id").asString()).isEqualTo("child-1");
                assertThat(lines).noneMatch(l -> l.contains("\"command acknowledged\""));
            } finally {
                if (p.isAlive()) {
                    p.destroyForcibly();
                }
                p.waitFor(10, TimeUnit.SECONDS);
            }
        }
    }

    // ---------------------------------------------------------------------------------------------------------------
    // Assertions and helpers.

    // ---------------------------------------------------------------------------------------------------------------
    // Production seams (review R0-A6-1): the real SystemTicker and the real backoff sleep, not the fakes.

    /**
     * {@code Simulator.production} with its real SystemTicker and real sleep (reviews R0-A6-1, R1-T1-PROD-WINDOWS).
     * After the empty first target the real sleep waits about 1 s before the second dial. The first heartbeat comes
     * about 5 s after the hello although the hello says 9, and the second about 5 s after the first. After the server
     * ends the stream, the next attempt (the empty target again) comes after the real 2 s backoff, as the slog times
     * show. Cancelling the signal context during the following 4 s backoff then ends run at
     * once, because the real sleep watches the context instead of sleeping out the 4 s backoff. The windows are tight
     * enough that a 6 s period or a sleep of twice the backoff fails (measured margins: second dial about 1.13 s, first
     * heartbeat about 5.01 s).
     */
    @Test
    void productionTickerAndSleepKeepGosRealTimes() throws Exception {
        String device = "sim-production";
        ByteArrayOutputStream logBuffer = new ByteArrayOutputStream();
        Slog slog = new Slog(new PrintStream(logBuffer, true, UTF_8), Clock.systemUTC());
        List<Integer> exits = new CopyOnWriteArrayList<>();
        Ctx signal = Ctx.background().withCancel();
        try (FakeGateway gw = FakeGateway.start()) {
            Simulator sim = Simulator.production(
                    GoConfig.of(env("DEVICE_ID", device, "GATEWAY_GRPC_ADDR", "," + gw.target())),
                    DeviceState.memory(device), slog, code -> {
                        exits.add(code);
                        throw new ExitCalled(code);
                    });
            long start = System.nanoTime();
            Thread run = Thread.ofPlatform().daemon().name("simulator-it-production").start(() -> sim.run(signal));
            long stopRequested;
            try {
                Call call = gw.nextCall();
                assertThat(Duration.ofNanos(System.nanoTime() - start))
                        .as("empty first target, then the real 1 s backoff, then the second dial")
                        .isGreaterThanOrEqualTo(Duration.ofMillis(950)).isLessThan(Duration.ofMillis(1900));
                assertThat(call.next().getMessageCase()).isEqualTo(Relay.ConnectRequest.MessageCase.HELLO);

                Instant helloWall = Instant.now();
                long helloAt = System.nanoTime();
                call.hello(3, 9);
                Relay.ConnectRequest heartbeat1 = call.frames.poll(9, TimeUnit.SECONDS);
                long heartbeat1At = System.nanoTime();
                assertThat(heartbeat1).as("a heartbeat within 9 s of the hello").isNotNull();
                assertHeartbeat(heartbeat1, 3);
                assertThat(Duration.ofNanos(heartbeat1At - helloAt)).as("the fixed 5 s period, not the hello's 9 s")
                        .isGreaterThanOrEqualTo(Duration.ofMillis(4900)).isLessThan(Duration.ofMillis(5500));
                Relay.ConnectRequest telemetry = call.next();
                Timestamp observed = telemetry.getTelemetry().getObservedAt();
                Instant tick = Instant.ofEpochSecond(observed.getSeconds(), observed.getNanos());
                assertTelemetry(telemetry, 87.0, tick);
                assertThat(tick).isBetween(helloWall.plusMillis(4900), Instant.now());

                Relay.ConnectRequest heartbeat2 = call.frames.poll(9, TimeUnit.SECONDS);
                long heartbeat2At = System.nanoTime();
                assertThat(heartbeat2).as("a second heartbeat").isNotNull();
                assertHeartbeat(heartbeat2, 3);
                assertThat(Duration.ofNanos(heartbeat2At - heartbeat1At)).as("5 s between heartbeats")
                        .isGreaterThanOrEqualTo(Duration.ofMillis(4900)).isLessThan(Duration.ofMillis(5500));
                Relay.ConnectRequest telemetry2 = call.next();
                Timestamp observed2 = telemetry2.getTelemetry().getObservedAt();
                Instant tick2 = Instant.ofEpochSecond(observed2.getSeconds(), observed2.getNanos());
                assertTelemetry(telemetry2, 87.0 - 0.1, tick2);
                assertThat(Duration.between(tick, tick2)).as("tick times 5 s apart")
                        .isGreaterThanOrEqualTo(Duration.ofMillis(4900)).isLessThan(Duration.ofMillis(5500));

                // The server ends the stream: WARN with retry 2 s, the real 2 s sleep, then the round robin dials the
                // empty target again, which fails at once and logs retry 4 s. The slog times of those two lines are the
                // real wait.
                call.complete();
                List<JsonNode> disconnects = awaitDisconnects(logBuffer, 3);
                assertThat(disconnects.get(1).get("retry").asLong()).isEqualTo(2_000_000_000L);
                assertThat(disconnects.get(2).get("retry").asLong()).isEqualTo(4_000_000_000L);
                Duration slept = Duration.between(Instant.parse(disconnects.get(1).get("time").asString()),
                        Instant.parse(disconnects.get(2).get("time").asString()));
                assertThat(slept).as("the real 2 s backoff between the second and third attempt")
                        .isGreaterThanOrEqualTo(Duration.ofMillis(1950)).isLessThan(Duration.ofMillis(2900));
            } finally {
                stopRequested = System.nanoTime();
                signal.cancel();
                run.join(10_000);
            }
            assertThat(run.isAlive()).as("run returned after the signal").isFalse();
            assertThat(Duration.ofNanos(System.nanoTime() - stopRequested))
                    .as("the real sleep returns at once on cancel instead of waiting out the 4 s backoff")
                    .isLessThan(Duration.ofMillis(1500));
        }
        assertThat(exits).isEmpty();
        List<Long> retries = new ArrayList<>();
        for (String l : logBuffer.toString(UTF_8).lines().toList()) {
            JsonNode n = GoJson.mapper().readTree(l);
            if (isMsg(n, "device disconnected")) {
                retries.add(n.get("retry").asLong());
            }
        }
        assertThat(retries).containsExactly(1_000_000_000L, 2_000_000_000L, 4_000_000_000L);
    }

    /** Waits until the slog buffer holds {@code count} {@code device disconnected} lines and returns them. */
    private static List<JsonNode> awaitDisconnects(ByteArrayOutputStream logBuffer, int count)
            throws InterruptedException {
        long deadline = System.nanoTime() + WAIT.toNanos();
        while (true) {
            String all = logBuffer.toString(UTF_8);
            int end = all.lastIndexOf('\n');
            List<JsonNode> found = new ArrayList<>();
            if (end >= 0) {
                for (String l : all.substring(0, end).lines().toList()) {
                    JsonNode n = GoJson.mapper().readTree(l);
                    if (isMsg(n, "device disconnected")) {
                        found.add(n);
                    }
                }
            }
            if (found.size() >= count) {
                return found;
            }
            assertThat(System.nanoTime() - deadline).as("%d disconnects; log so far: %s", count, all).isNegative();
            Thread.sleep(5);
        }
    }

    private static void assertHeartbeat(Relay.ConnectRequest frame, long generation) {
        assertThat(frame.getMessageCase()).as("frame %s", frame).isEqualTo(Relay.ConnectRequest.MessageCase.HEARTBEAT);
        assertThat(frame.getHeartbeat())
                .isEqualTo(Relay.Heartbeat.newBuilder().setSessionGeneration(generation).build());
    }

    private static void assertTelemetry(Relay.ConnectRequest frame, double battery, Instant observedAt) {
        assertThat(frame.getMessageCase()).as("frame %s", frame).isEqualTo(Relay.ConnectRequest.MessageCase.TELEMETRY);
        Relay.Telemetry t = frame.getTelemetry();
        assertThat(t.getTopic()).isEqualTo("state");
        Struct fields = t.getFields();
        assertThat(fields.getFieldsMap()).containsOnlyKeys("battery_percent", "state");
        Value b = fields.getFieldsOrThrow("battery_percent");
        assertThat(b.getKindCase()).isEqualTo(Value.KindCase.NUMBER_VALUE);
        assertThat(b.getNumberValue()).isEqualTo(battery);
        assertThat(b.getNumberValue()).isCloseTo(battery, within(1e-12));
        assertThat(fields.getFieldsOrThrow("state"))
                .isEqualTo(Value.newBuilder().setStringValue("IDLE").build());
        assertThat(t.getObservedAt()).isEqualTo(Timestamp.newBuilder()
                .setSeconds(observedAt.getEpochSecond()).setNanos(observedAt.getNano()).build());
    }

    private static Relay.CommandAck succeeded(Relay.Command c, String device, long generation) {
        return Relay.CommandAck.newBuilder()
                .setCommandId(c.getCommandId())
                .setResult(Relay.AckResult.ACK_RESULT_SUCCEEDED)
                .setDetail("executed by deterministic simulator")
                .setSessionGeneration(generation)
                .setLeaseEpoch(c.getLeaseEpoch())
                .setDeviceSequence(c.getDeviceSequence())
                .setDeviceId(device)
                .build();
    }

    /** A full slog line: time, level, msg, then {@code attrs} (a regex fragment) in order. */
    private static String line(String level, String msg, String attrs) {
        return "\\{\"time\":\"" + RFC3339_UTC + "\",\"level\":\"" + level + "\",\"msg\":\"" + Pattern.quote(msg)
                + "\"," + attrs + "\\}";
    }

    private static boolean isMsg(JsonNode n, String msg) {
        JsonNode m = n.get("msg");
        return m != null && msg.equals(m.asString());
    }

    private static JsonNode readJournal(Path file) throws IOException {
        return GoJson.mapper().readTree(Files.readAllBytes(file));
    }

    private static List<Path> tempEntries(Path dir) throws IOException {
        try (Stream<Path> s = Files.list(dir)) {
            return s.filter(p -> p.getFileName().toString().startsWith(".fleetrelay-journal-")).toList();
        }
    }

    private static Map<String, String> env(String... kv) {
        Map<String, String> m = new HashMap<>();
        for (int i = 0; i + 1 < kv.length; i += 2) {
            m.put(kv[i], kv[i + 1]);
        }
        return m;
    }

    private static void awaitTrue(BooleanSupplier condition, String what) throws InterruptedException {
        long deadline = System.nanoTime() + WAIT.toNanos();
        while (!condition.getAsBoolean()) {
            assertThat(System.nanoTime() - deadline).as(what).isNegative();
            Thread.sleep(5);
        }
    }

    /** Unwinds the simulator thread from the {@code Exit} hook; production {@code System.exit} never returns. */
    private static final class ExitCalled extends Error {
        ExitCalled(int code) {
            super("exit(" + code + ")", null, false, false);
        }
    }

    /** The production waiter around a latch: tells the test that the command is inside its delay. */
    private static final class EnteringWaiter implements DeviceState.Waiter {
        final CountDownLatch entered = new CountDownLatch(1);
        final AtomicLong delayNanos = new AtomicLong(Long.MIN_VALUE);
        final AtomicReference<Boolean> result = new AtomicReference<>();
        private final DeviceState.Waiter delegate = DeviceState.waiter(() -> true);

        @Override
        public boolean await(Ctx ctx, long delay) {
            delayNanos.set(delay);
            entered.countDown();
            boolean r = delegate.await(ctx, delay);
            result.set(r);
            return r;
        }
    }

    /** {@code time.NewTicker}, driven by the test: {@link #fire} queues one tick time. */
    private static final class FakeTicker implements Simulator.Ticker {
        private final BlockingQueue<Instant> ticks = new LinkedBlockingQueue<>();
        volatile boolean stopped;

        void fire(Instant t) {
            ticks.add(t);
        }

        @Override
        public Instant next(Ctx ctx) {
            while (true) {
                if (ctx.isDone()) {
                    return null;
                }
                Instant t;
                try {
                    t = ticks.poll(5, TimeUnit.MILLISECONDS);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    return null;
                }
                if (t != null) {
                    return ctx.isDone() ? null : t;
                }
            }
        }

        @Override
        public void stop() {
            stopped = true;
        }
    }

    private static final class FakeTickers implements Simulator.TickerFactory {
        final List<Duration> periods = new CopyOnWriteArrayList<>();
        final List<FakeTicker> tickers = new CopyOnWriteArrayList<>();

        @Override
        public Simulator.Ticker start(Duration period) {
            FakeTicker t = new FakeTicker();
            tickers.add(t);
            periods.add(period);
            return t;
        }

        FakeTicker await(int index) throws InterruptedException {
            awaitTrue(() -> tickers.size() > index, "ticker #" + index + " started");
            return tickers.get(index);
        }
    }

    /** One simulator run on its own thread, with recording seams and a parsed view of its slog output. */
    private static final class Harness implements AutoCloseable {
        final Ctx signal = Ctx.background().withCancel();
        final List<Duration> sleeps = new CopyOnWriteArrayList<>();
        final List<Integer> exits = new CopyOnWriteArrayList<>();
        final List<String> dials = new CopyOnWriteArrayList<>();
        final FakeTickers tickers = new FakeTickers();
        final AtomicReference<Throwable> thrown = new AtomicReference<>();
        final ByteArrayOutputStream logBuffer = new ByteArrayOutputStream();
        volatile boolean returned;
        volatile int stopAfterSleeps = 50;
        private final Simulator simulator;
        private Thread thread;

        Harness(Map<String, String> env, DeviceState state) {
            Slog slog = new Slog(new PrintStream(logBuffer, true, UTF_8), Clock.systemUTC());
            this.simulator = new Simulator(GoConfig.of(env), state, slog, this::sleep, tickers, this::exit,
                    this::dial);
        }

        Harness start() {
            thread = Thread.ofPlatform().daemon().name("simulator-it-run").start(() -> {
                try {
                    simulator.run(signal);
                    returned = true;
                } catch (Throwable t) {
                    thrown.set(t);
                }
            });
            return this;
        }

        private boolean sleep(Ctx ctx, Duration d) {
            sleeps.add(d);
            if (sleeps.size() >= stopAfterSleeps) {
                signal.cancel();
                return false;
            }
            return !ctx.isDone();
        }

        private void exit(int code) {
            exits.add(code);
            throw new ExitCalled(code);
        }

        private ManagedChannel dial(String target) {
            dials.add(target);
            return ManagedChannelBuilder.forTarget(target).usePlaintext().build();
        }

        void join() throws InterruptedException {
            thread.join(WAIT.toMillis());
            assertThat(thread.isAlive()).as("simulator run returned").isFalse();
        }

        List<String> rawLines() {
            String all = logBuffer.toString(UTF_8);
            int end = all.lastIndexOf('\n');
            if (end < 0) {
                return List.of();
            }
            return all.substring(0, end).lines().toList();
        }

        List<String> rawLines(String msg) {
            List<String> out = new ArrayList<>();
            for (String l : rawLines()) {
                if (isMsg(GoJson.mapper().readTree(l), msg)) {
                    out.add(l);
                }
            }
            return out;
        }

        List<JsonNode> logs() {
            return rawLines().stream().map(l -> GoJson.mapper().readTree(l)).toList();
        }

        List<JsonNode> logs(String msg) {
            return logs().stream().filter(n -> isMsg(n, msg)).toList();
        }

        JsonNode awaitLog(Predicate<JsonNode> p) throws InterruptedException {
            long deadline = System.nanoTime() + WAIT.toNanos();
            while (true) {
                for (JsonNode n : logs()) {
                    if (p.test(n)) {
                        return n;
                    }
                }
                assertThat(System.nanoTime() - deadline).as("log line; output so far: %s", logBuffer).isNegative();
                Thread.sleep(5);
            }
        }

        void awaitLogCount(String msg, int count) throws InterruptedException {
            awaitTrue(() -> logs(msg).size() >= count, count + " x " + msg);
        }

        @Override
        public void close() throws InterruptedException {
            signal.cancel();
            if (thread != null) {
                thread.join(WAIT.toMillis());
                assertThat(thread.isAlive()).as("simulator stopped").isFalse();
            }
        }
    }

    /** One {@code Connect} call on the fake gateway. Only the test thread sends. */
    private static final class Call implements StreamObserver<Relay.ConnectRequest> {
        final BlockingQueue<Relay.ConnectRequest> frames = new LinkedBlockingQueue<>();
        final CompletableFuture<Status> ended = new CompletableFuture<>();
        private final ServerCallStreamObserver<Relay.ConnectResponse> out;
        private final BlockingQueue<Relay.ConnectRequest> all;

        Call(ServerCallStreamObserver<Relay.ConnectResponse> out, BlockingQueue<Relay.ConnectRequest> all) {
            this.out = out;
            this.all = all;
        }

        @Override
        public void onNext(Relay.ConnectRequest value) {
            all.add(value);
            frames.add(value);
        }

        @Override
        public void onError(Throwable t) {
            ended.complete(Status.fromThrowable(t));
        }

        @Override
        public void onCompleted() {
            ended.complete(Status.OK);
        }

        Relay.ConnectRequest next() throws InterruptedException {
            Relay.ConnectRequest f = frames.poll(WAIT.toMillis(), TimeUnit.MILLISECONDS);
            assertThat(f).as("next inbound frame").isNotNull();
            return f;
        }

        Relay.ConnectRequest poll(Duration d) throws InterruptedException {
            return frames.poll(d.toMillis(), TimeUnit.MILLISECONDS);
        }

        Relay.CommandAck nextAck() throws InterruptedException {
            Relay.ConnectRequest f = next();
            assertThat(f.getMessageCase()).as("frame %s", f).isEqualTo(Relay.ConnectRequest.MessageCase.COMMAND_ACK);
            return f.getCommandAck();
        }

        List<Relay.ConnectRequest> drain() {
            List<Relay.ConnectRequest> l = new ArrayList<>();
            frames.drainTo(l);
            return l;
        }

        synchronized void send(Relay.ConnectResponse m) {
            out.onNext(m);
        }

        void hello(long generation, int heartbeatIntervalSeconds) {
            send(Relay.ConnectResponse.newBuilder().setHello(Relay.ServerHello.newBuilder()
                    .setSessionId("session-" + generation)
                    .setSessionGeneration(generation)
                    .setHeartbeatIntervalSeconds(heartbeatIntervalSeconds)
                    .setServerTime(Simulator.timestamp(Instant.now())))
                    .build());
        }

        void command(Relay.Command c) {
            send(Relay.ConnectResponse.newBuilder().setCommand(c).build());
        }

        synchronized void complete() {
            out.onCompleted();
        }

        synchronized void fail(Status status) {
            out.onError(status.asRuntimeException());
        }
    }

    /** In-process grpc-netty gateway on 127.0.0.1:0. */
    private static final class FakeGateway implements AutoCloseable {
        final BlockingQueue<Call> calls = new LinkedBlockingQueue<>();
        final BlockingQueue<Relay.ConnectRequest> inbound = new LinkedBlockingQueue<>();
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
                            Call call = new Call(out, gw.inbound);
                            out.setOnCancelHandler(() -> call.ended.complete(Status.CANCELLED));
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
            Call c = calls.poll(WAIT.toMillis(), TimeUnit.MILLISECONDS);
            assertThat(c).as("a new Connect call").isNotNull();
            return c;
        }

        @Override
        public void close() throws InterruptedException {
            server.shutdownNow();
            server.awaitTermination(10, TimeUnit.SECONDS);
        }
    }
}
