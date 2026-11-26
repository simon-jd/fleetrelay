package dev.fleetrelay.spike;

import com.google.protobuf.Timestamp;
import fleetrelay.v1.DeviceRelayServiceGrpc;
import fleetrelay.v1.Relay;
import io.grpc.stub.ServerCallStreamObserver;
import io.grpc.stub.StreamObserver;
import java.time.Instant;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import org.springframework.stereotype.Service;

/** Echo-ish DeviceRelayService.Connect: one server frame for every client frame. Not the real gateway logic. */
@Service
public class EchoRelayService extends DeviceRelayServiceGrpc.DeviceRelayServiceImplBase {

    final AtomicInteger activeStreams = new AtomicInteger();
    final AtomicLong framesIn = new AtomicLong();
    final AtomicLong framesOut = new AtomicLong();
    final AtomicLong streamsOpened = new AtomicLong();
    final AtomicLong handlerOnVirtualThread = new AtomicLong();

    @Override
    public StreamObserver<Relay.ConnectRequest> connect(StreamObserver<Relay.ConnectResponse> out) {
        activeStreams.incrementAndGet();
        streamsOpened.incrementAndGet();
        ServerCallStreamObserver<Relay.ConnectResponse> call = (ServerCallStreamObserver<Relay.ConnectResponse>) out;
        AtomicLong generation = new AtomicLong();
        AtomicInteger closed = new AtomicInteger();
        Runnable release = () -> {
            if (closed.compareAndSet(0, 1)) {
                activeStreams.decrementAndGet();
            }
        };
        call.setOnCancelHandler(release);
        return new StreamObserver<>() {
            @Override
            public void onNext(Relay.ConnectRequest req) {
                framesIn.incrementAndGet();
                if (Thread.currentThread().isVirtual()) {
                    handlerOnVirtualThread.incrementAndGet();
                }
                Relay.ConnectResponse.Builder resp = Relay.ConnectResponse.newBuilder();
                switch (req.getMessageCase()) {
                    case HELLO -> resp.setHello(Relay.ServerHello.newBuilder()
                            .setSessionId(UUID.randomUUID().toString())
                            .setSessionGeneration(generation.incrementAndGet())
                            .setHeartbeatIntervalSeconds(10)
                            .setServerTime(now()));
                    case COMMAND_ACK -> resp.setLeaseUpdate(Relay.LeaseUpdate.newBuilder()
                            .setLeaseId(req.getCommandAck().getCommandId())
                            .setLeaseEpoch(req.getCommandAck().getLeaseEpoch())
                            .setExpiresAt(now()));
                    default -> resp.setHeartbeat(Relay.ServerHeartbeat.newBuilder().setServerTime(now()));
                }
                synchronized (call) { // StreamObserver is not thread-safe. The lock is uncontended and nothing parks in it, so this does not show JEP 491.
                    call.onNext(resp.build());
                }
                framesOut.incrementAndGet();
            }

            @Override
            public void onError(Throwable t) {
                release.run();
            }

            @Override
            public void onCompleted() {
                release.run();
                synchronized (call) {
                    call.onCompleted();
                }
            }
        };
    }

    private static Timestamp now() {
        Instant i = Instant.now();
        return Timestamp.newBuilder().setSeconds(i.getEpochSecond()).setNanos(i.getNano()).build();
    }
}
