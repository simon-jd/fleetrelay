package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import com.google.protobuf.Timestamp;
import fleetrelay.v1.DeviceRelayServiceGrpc;
import fleetrelay.v1.Relay;
import io.grpc.Server;
import io.grpc.Status;
import io.grpc.netty.NettyServerBuilder;
import io.grpc.stub.StreamObserver;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;

/**
 * A gateway sends three commands for one device back to back. The session executes them one after another, each
 * after the adapter delay, but each command's receipt time is when it arrived, not when the session loop got to it:
 * command 2 and 3 are not late by the adapter delay of the commands before them. Reading the time when the loop
 * takes the message ({@link DeviceSession#receiptAtDequeue}) is the negative control: the assertion then fails.
 */
class ReceiptTimeTest {

    /** Large enough that one delay is far above the loopback and scheduling noise the assertion allows. */
    private static final int ADAPTER_DELAY_MS = 300;

    private static Map<String, Duration> burst(boolean atDequeue) throws Exception {
        Map<String, Instant> sent = new ConcurrentHashMap<>();
        Map<String, Instant> received = new ConcurrentHashMap<>();
        AtomicInteger acks = new AtomicInteger();
        Server server = NettyServerBuilder.forPort(0).addService(new DeviceRelayServiceGrpc.DeviceRelayServiceImplBase() {
            @Override
            public StreamObserver<Relay.ConnectRequest> connect(StreamObserver<Relay.ConnectResponse> out) {
                return new StreamObserver<>() {
                    @Override
                    public void onNext(Relay.ConnectRequest request) {
                        if (request.hasCommandAck()) {
                            acks.incrementAndGet();
                        }
                        if (!request.hasHello()) {
                            return;
                        }
                        out.onNext(Relay.ConnectResponse.newBuilder()
                                .setHello(Relay.ServerHello.newBuilder().setSessionGeneration(3)).build());
                        for (int i = 1; i <= 3; i++) {
                            Relay.Command command = Relay.Command.newBuilder()
                                    .setCommandId("c" + i)
                                    .setCommandType("PAUSE_TASK")
                                    .setDeviceSequence(i)
                                    .setLeaseEpoch(1)
                                    .setSessionGeneration(3)
                                    .setExpiresAt(Timestamp.newBuilder()
                                            .setSeconds(Instant.now().getEpochSecond() + 600))
                                    .build();
                            sent.put("c" + i, Instant.now());
                            out.onNext(Relay.ConnectResponse.newBuilder().setCommand(command).build());
                        }
                    }

                    @Override
                    public void onError(Throwable t) {}

                    @Override
                    public void onCompleted() {}
                };
            }
        }).build().start();
        DeviceSession session = new DeviceSession("receipt-0", List.of("127.0.0.1:" + server.getPort()), 0,
                ADAPTER_DELAY_MS, new DeviceSession.Events() {
                    @Override
                    public void commandReceived(String commandId, Instant at) {
                        received.put(commandId, at);
                    }

                    @Override
                    public void grpcStatus(Status status) {}
                }, new AtomicInteger());
        session.receiptAtDequeue = atDequeue;
        try {
            session.start();
            Instant deadline = Instant.now().plusSeconds(15);
            while (acks.get() < 3 && Instant.now().isBefore(deadline)) {
                Thread.sleep(10);
            }
        } finally {
            session.close();
            server.shutdownNow();
            server.awaitTermination(5, TimeUnit.SECONDS);
        }
        assertThat(acks.get()).as("every command acknowledged, one after another").isEqualTo(3);
        Map<String, Duration> out = new ConcurrentHashMap<>();
        for (String id : List.of("c1", "c2", "c3")) {
            assertThat(received).containsKey(id);
            out.put(id, Duration.between(sent.get(id), received.get(id)));
        }
        return out;
    }

    @Test
    void aCommandBehindAnotherIsReceivedWhenItArrives() throws Exception {
        Map<String, Duration> latency = burst(false);
        for (String id : List.of("c1", "c2", "c3")) {
            assertThat(latency.get(id)).as(id).isLessThan(Duration.ofMillis(ADAPTER_DELAY_MS / 2));
        }
    }

    /** Negative control: the time read when the loop takes the message includes the earlier adapter delays. */
    @Test
    void readingTheTimeWhenTheLoopTakesTheMessageAddsTheEarlierDelays() throws Exception {
        Map<String, Duration> latency = burst(true);
        assertThat(latency.get("c2")).isGreaterThanOrEqualTo(Duration.ofMillis(ADAPTER_DELAY_MS));
        assertThat(latency.get("c3")).isGreaterThanOrEqualTo(Duration.ofMillis(2L * ADAPTER_DELAY_MS));
    }
}
