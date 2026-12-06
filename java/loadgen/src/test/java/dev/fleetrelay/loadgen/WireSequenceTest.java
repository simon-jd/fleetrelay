package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import com.google.protobuf.Timestamp;
import dev.fleetrelay.testsupport.GoBinaries;
import dev.fleetrelay.testsupport.ManagedProcess;
import fleetrelay.v1.DeviceRelayServiceGrpc;
import fleetrelay.v1.Relay;
import io.grpc.Context;
import io.grpc.Contexts;
import io.grpc.Grpc;
import io.grpc.Metadata;
import io.grpc.Server;
import io.grpc.ServerCall;
import io.grpc.ServerCallHandler;
import io.grpc.ServerInterceptor;
import io.grpc.ServerInterceptors;
import io.grpc.netty.NettyServerBuilder;
import io.grpc.stub.StreamObserver;
import java.net.InetSocketAddress;
import java.net.SocketAddress;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/**
 * One scripted gateway talks to the Go device-sim and to the loadgen device. After ids and timestamps are removed
 * the client message sequences match, and each session arrives on its own TCP connection.
 */
class WireSequenceTest {

    private static final int SESSIONS = 3;
    private static final Context.Key<Integer> REMOTE_PORT = Context.key("remote-port");

    @Test
    @Timeout(value = 3, unit = TimeUnit.MINUTES)
    void loadgenMatchesGoSimulatorOnTheScriptedGateway() throws Exception {
        ExecutorService executor = Executors.newCachedThreadPool(task -> {
            Thread thread = new Thread(task, "loadgen-wire-server");
            thread.setDaemon(true);
            return thread;
        });
        Gateway gateway = new Gateway();
        Server server = NettyServerBuilder.forPort(0)
                .executor(executor)
                .addService(ServerInterceptors.intercept(gateway, gateway.interceptor()))
                .build()
                .start();
        String address = "127.0.0.1:" + server.getPort();
        List<ManagedProcess> processes = new ArrayList<>();
        List<DeviceSession> sessions = new ArrayList<>();
        try {
            List<String> goIds = ids("go");
            gateway.expect(goIds);
            for (String id : goIds) {
                processes.add(ManagedProcess.start(GoBinaries.resolve().resolve("device-sim"), Map.of(
                        "GATEWAY_GRPC_ADDR", address,
                        "DEVICE_ID", id,
                        "ADAPTER_DELAY_MS", "25",
                        "DROP_FIRST_ACK", "false")));
            }
            gateway.awaitSecondHellos();
            stopProcesses(processes);
            processes.clear();
            List<List<String>> goSequences = gateway.sequences(goIds);
            List<List<Integer>> goPorts = gateway.ports(goIds);

            List<String> javaIds = ids("java");
            gateway.expect(javaIds);
            AtomicInteger reconnects = new AtomicInteger();
            for (int i = 0; i < SESSIONS; i++) {
                DeviceSession session = new DeviceSession(javaIds.get(i), List.of(address), i, 25, null, reconnects);
                sessions.add(session);
                session.start();
            }
            gateway.awaitSecondHellos();
            for (DeviceSession session : sessions) {
                session.close();
            }
            sessions.clear();
            List<List<String>> javaSequences = gateway.sequences(javaIds);
            List<List<Integer>> javaPorts = gateway.ports(javaIds);

            assertThat(gateway.violation.get()).isNull();
            List<String> expected = expectedSequence();
            for (int i = 0; i < SESSIONS; i++) {
                assertThat(goSequences.get(i)).isEqualTo(expected);
                assertThat(javaSequences.get(i)).isEqualTo(goSequences.get(i));
            }
            assertDistinctConnections(goPorts);
            assertDistinctConnections(javaPorts);
            assertThat(reconnects.get()).isGreaterThanOrEqualTo(SESSIONS);
        } finally {
            for (DeviceSession session : sessions) {
                session.close();
            }
            stopProcesses(processes);
            server.shutdownNow();
            server.awaitTermination(2, TimeUnit.SECONDS);
            executor.shutdownNow();
        }
    }

    private static void assertDistinctConnections(List<List<Integer>> ports) {
        List<Integer> first = new ArrayList<>();
        List<Integer> second = new ArrayList<>();
        for (List<Integer> device : ports) {
            assertThat(device).hasSizeGreaterThanOrEqualTo(2);
            assertThat(device.get(0)).isPositive();
            assertThat(device.get(1)).isPositive();
            first.add(device.get(0));
            second.add(device.get(1));
        }
        assertThat(first).doesNotHaveDuplicates().hasSize(SESSIONS);
        assertThat(second).doesNotHaveDuplicates().hasSize(SESSIONS);
        for (Integer port : second) {
            assertThat(first).doesNotContain(port);
        }
    }

    private static List<String> ids(String prefix) {
        List<String> ids = new ArrayList<>();
        for (int i = 0; i < SESSIONS; i++) {
            ids.add(prefix + "-wire-" + i);
        }
        return ids;
    }

    private static void stopProcesses(List<ManagedProcess> processes) {
        for (ManagedProcess process : processes) {
            try {
                process.stop(Duration.ofSeconds(2));
            } catch (RuntimeException ignored) {
                process.close();
            }
        }
    }

    /** Ids and timestamps removed. Generation 3 is the scripted server hello. */
    static List<String> expectedSequence() {
        String hello = "hello adapter=" + DeviceSession.ADAPTER + " version=" + DeviceSession.CLIENT_VERSION
                + " caps=" + String.join(",", DeviceSession.CAPABILITIES);
        String succeeded = "ack result=ACK_RESULT_SUCCEEDED detail=executed by deterministic simulator gen=3 epoch=1 seq=1";
        String rejected = "ack result=ACK_RESULT_REJECTED detail=invalid_command gen=3 epoch=0 seq=0";
        return List.of(hello, succeeded, succeeded, rejected, "heartbeat gen=3",
                "telemetry topic=state battery=87 state=IDLE", hello);
    }

    private static final class Gateway extends DeviceRelayServiceGrpc.DeviceRelayServiceImplBase {
        final AtomicReference<String> violation = new AtomicReference<>();
        private final Map<String, List<String>> messages = new ConcurrentHashMap<>();
        private final Map<String, List<Integer>> ports = new ConcurrentHashMap<>();
        private final Map<String, AtomicInteger> connections = new ConcurrentHashMap<>();
        private volatile CountDownLatch pending = new CountDownLatch(SESSIONS);
        private volatile List<String> expected = List.of();

        void expect(List<String> deviceIds) {
            pending = new CountDownLatch(deviceIds.size());
            expected = List.copyOf(deviceIds);
        }

        void awaitSecondHellos() throws InterruptedException {
            assertThat(pending.await(45, TimeUnit.SECONDS)).as("second hello missing; sequences=%s violation=%s",
                    messages, violation.get()).isTrue();
        }

        List<List<String>> sequences(List<String> deviceIds) {
            List<List<String>> out = new ArrayList<>();
            for (String id : deviceIds) {
                out.add(List.copyOf(messages.getOrDefault(id, List.of())));
            }
            return out;
        }

        List<List<Integer>> ports(List<String> deviceIds) {
            List<List<Integer>> out = new ArrayList<>();
            for (String id : deviceIds) {
                out.add(List.copyOf(ports.getOrDefault(id, List.of())));
            }
            return out;
        }

        ServerInterceptor interceptor() {
            return new ServerInterceptor() {
                @Override
                public <ReqT, RespT> ServerCall.Listener<ReqT> interceptCall(
                        ServerCall<ReqT, RespT> call, Metadata headers, ServerCallHandler<ReqT, RespT> next) {
                    SocketAddress address = call.getAttributes().get(Grpc.TRANSPORT_ATTR_REMOTE_ADDR);
                    int port = address instanceof InetSocketAddress inet ? inet.getPort() : -1;
                    Context context = Context.current().withValue(REMOTE_PORT, port);
                    return Contexts.interceptCall(context, call, headers, next);
                }
            };
        }

        @Override
        public StreamObserver<Relay.ConnectRequest> connect(StreamObserver<Relay.ConnectResponse> responseObserver) {
            Integer remote = REMOTE_PORT.get();
            int port = remote == null ? -1 : remote;
            Relay.Command command = Relay.Command.newBuilder()
                    .setCommandId("cmd-1")
                    .setCommandType("PAUSE_TASK")
                    .setDeviceSequence(1)
                    .setLeaseEpoch(1)
                    .setSessionGeneration(3)
                    .setExpiresAt(Timestamp.newBuilder().setSeconds(Instant.now().getEpochSecond() + 3_600))
                    .build();
            return new StreamObserver<>() {
                private final Object sendLock = new Object();
                private String deviceId = "";
                private int succeeded;
                private boolean heartbeat;
                private boolean closed;

                @Override
                public void onNext(Relay.ConnectRequest request) {
                    try {
                        if (request.hasHello()) {
                            onHello(request);
                        } else if (request.hasCommandAck()) {
                            onAck(request);
                        } else if (request.hasHeartbeat()) {
                            record(canonical(request));
                            heartbeat = true;
                        } else if (request.hasTelemetry()) {
                            record(canonical(request));
                            if (succeeded >= 2 && heartbeat) {
                                holdDisconnect();
                            }
                        }
                    } catch (RuntimeException e) {
                        violation.compareAndSet(null, e.toString());
                    }
                }

                private void onHello(Relay.ConnectRequest request) {
                    deviceId = request.getHello().getDeviceId();
                    int n = connections.computeIfAbsent(deviceId, id -> new AtomicInteger()).incrementAndGet();
                    ports.computeIfAbsent(deviceId, id -> java.util.Collections.synchronizedList(new ArrayList<>()))
                            .add(port);
                    if (n > 2) {
                        complete();
                        return;
                    }
                    record(canonical(request));
                    if (n == 2) {
                        complete();
                        if (expected.contains(deviceId)) {
                            pending.countDown();
                        }
                        return;
                    }
                    send(Relay.ConnectResponse.newBuilder()
                            .setHello(Relay.ServerHello.newBuilder().setSessionId("s").setSessionGeneration(3)
                                    .setHeartbeatIntervalSeconds(5))
                            .build());
                    send(Relay.ConnectResponse.newBuilder()
                            .setLeaseUpdate(Relay.LeaseUpdate.newBuilder().setLeaseId("lease").setLeaseEpoch(1))
                            .build());
                    send(Relay.ConnectResponse.newBuilder()
                            .setHeartbeat(Relay.ServerHeartbeat.newBuilder()
                                    .setServerTime(Timestamp.newBuilder().setSeconds(Instant.now().getEpochSecond())))
                            .build());
                    send(Relay.ConnectResponse.newBuilder().setCommand(command).build());
                }

                private void onAck(Relay.ConnectRequest request) {
                    record(canonical(request));
                    Relay.CommandAck ack = request.getCommandAck();
                    if (ack.getResult() == Relay.AckResult.ACK_RESULT_SUCCEEDED) {
                        succeeded++;
                        if (succeeded == 1) {
                            send(Relay.ConnectResponse.newBuilder().setCommand(command).build());
                        } else if (succeeded == 2) {
                            send(Relay.ConnectResponse.newBuilder().setCommand(Relay.Command.getDefaultInstance()).build());
                        }
                    }
                }

                private void holdDisconnect() {
                    send(Relay.ConnectResponse.newBuilder()
                            .setDisconnect(Relay.DisconnectNotice.newBuilder().setReason("test").setReconnectAfterSeconds(1))
                            .build());
                    int seen = connections.get(deviceId).get();
                    try {
                        Thread.sleep(400);
                    } catch (InterruptedException e) {
                        Thread.currentThread().interrupt();
                        return;
                    }
                    if (connections.get(deviceId).get() != seen) {
                        violation.compareAndSet(null, "new connection during DisconnectNotice for " + deviceId);
                    }
                    complete();
                }

                private void record(String line) {
                    if (deviceId.isEmpty()) {
                        return;
                    }
                    messages.computeIfAbsent(deviceId, id -> java.util.Collections.synchronizedList(new ArrayList<>()))
                            .add(line);
                }

                private void send(Relay.ConnectResponse message) {
                    synchronized (sendLock) {
                        if (!closed) {
                            responseObserver.onNext(message);
                        }
                    }
                }

                private void complete() {
                    synchronized (sendLock) {
                        if (closed) {
                            return;
                        }
                        closed = true;
                        responseObserver.onCompleted();
                    }
                }

                @Override
                public void onError(Throwable t) {
                    closed = true;
                }

                @Override
                public void onCompleted() {
                    complete();
                }
            };
        }
    }

    static String canonical(Relay.ConnectRequest request) {
        if (request.hasHello()) {
            Relay.DeviceHello hello = request.getHello();
            return "hello adapter=" + hello.getAdapter() + " version=" + hello.getClientVersion()
                    + " caps=" + String.join(",", hello.getCapabilitiesList());
        }
        if (request.hasCommandAck()) {
            Relay.CommandAck ack = request.getCommandAck();
            return "ack result=" + ack.getResult().name() + " detail=" + ack.getDetail()
                    + " gen=" + Long.toUnsignedString(ack.getSessionGeneration())
                    + " epoch=" + Long.toUnsignedString(ack.getLeaseEpoch())
                    + " seq=" + Long.toUnsignedString(ack.getDeviceSequence());
        }
        if (request.hasHeartbeat()) {
            return "heartbeat gen=" + Long.toUnsignedString(request.getHeartbeat().getSessionGeneration());
        }
        if (request.hasTelemetry()) {
            Relay.Telemetry telemetry = request.getTelemetry();
            String battery = number(telemetry.getFields().getFieldsOrDefault("battery_percent",
                    com.google.protobuf.Value.getDefaultInstance()).getNumberValue());
            String state = telemetry.getFields().getFieldsOrDefault("state",
                    com.google.protobuf.Value.getDefaultInstance()).getStringValue();
            return "telemetry topic=" + telemetry.getTopic() + " battery=" + battery + " state=" + state;
        }
        return "other";
    }

    private static String number(double value) {
        if (!Double.isInfinite(value) && value == Math.rint(value)) {
            return Long.toString((long) value);
        }
        return Double.toString(value);
    }
}
