package dev.fleetrelay.gateway.support;

import fleetrelay.v1.DeviceRelayServiceGrpc;
import fleetrelay.v1.Relay;
import io.grpc.ManagedChannel;
import io.grpc.Status;
import io.grpc.netty.NettyChannelBuilder;
import io.grpc.stub.ClientCallStreamObserver;
import io.grpc.stub.ClientResponseObserver;
import io.grpc.stub.StreamObserver;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

/** One device Connect stream. The caller closes the channel. */
public final class DeviceStream {

    private final ArrayBlockingQueue<Relay.ConnectResponse> inbox = new ArrayBlockingQueue<>(64);
    private final AtomicReference<Throwable> error = new AtomicReference<>();
    private final CountDownLatch done = new CountDownLatch(1);
    private final StreamObserver<Relay.ConnectRequest> outbound;
    private ClientCallStreamObserver<Relay.ConnectRequest> request;

    private DeviceStream(DeviceRelayServiceGrpc.DeviceRelayServiceStub stub, int initialRequest) {
        this.outbound = stub.connect(new ClientResponseObserver<Relay.ConnectRequest, Relay.ConnectResponse>() {
            @Override
            public void beforeStart(ClientCallStreamObserver<Relay.ConnectRequest> call) {
                request = call;
                if (initialRequest >= 0) {
                    call.disableAutoRequestWithInitial(initialRequest);
                }
            }

            @Override
            public void onNext(Relay.ConnectResponse value) {
                inbox.offer(value);
            }

            @Override
            public void onError(Throwable failure) {
                error.compareAndSet(null, failure);
                done.countDown();
            }

            @Override
            public void onCompleted() {
                done.countDown();
            }
        });
    }

    public static DeviceStream open(ManagedChannel channel) {
        return new DeviceStream(DeviceRelayServiceGrpc.newStub(channel), -1);
    }

    /** Disables automatic inbound flow control and requests {@code initial} responses. */
    public static DeviceStream openLimited(ManagedChannel channel, int initial) {
        return new DeviceStream(DeviceRelayServiceGrpc.newStub(channel), initial);
    }

    public static ManagedChannel netty(int port) {
        return NettyChannelBuilder.forAddress("127.0.0.1", port).usePlaintext().build();
    }

    public void send(Relay.ConnectRequest message) {
        outbound.onNext(message);
    }

    public void hello(String deviceId) {
        send(Relay.ConnectRequest.newBuilder()
                .setHello(Relay.DeviceHello.newBuilder().setDeviceId(deviceId).setAdapter("vacuum-sim").build())
                .build());
    }

    public Relay.ServerHello awaitHello(long seconds) throws InterruptedException {
        Relay.ConnectResponse frame = awaitFrame(seconds);
        if (frame == null || !frame.hasHello()) {
            throw new AssertionError("missing server hello: " + frame + " error=" + error.get());
        }
        return frame.getHello();
    }

    public Relay.ConnectResponse poll() {
        return inbox.poll();
    }

    public Relay.ConnectResponse awaitFrame(long seconds) throws InterruptedException {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(seconds);
        while (System.nanoTime() < deadline) {
            Relay.ConnectResponse frame = inbox.poll(100, TimeUnit.MILLISECONDS);
            if (frame != null) {
                return frame;
            }
            if (error.get() != null) {
                return null;
            }
        }
        return null;
    }

    public void requestMore(int n) {
        request.request(n);
    }

    public void cancel() {
        request.cancel("test", null);
    }

    public void halfClose() {
        outbound.onCompleted();
    }

    public Status awaitStatus(long seconds) throws InterruptedException {
        if (!done.await(seconds, TimeUnit.SECONDS)) {
            return null;
        }
        Throwable failure = error.get();
        return failure == null ? Status.OK : Status.fromThrowable(failure);
    }

    public Throwable error() {
        return error.get();
    }

    public static Relay.ConnectRequest heartbeat(long generation) {
        return Relay.ConnectRequest.newBuilder()
                .setHeartbeat(Relay.Heartbeat.newBuilder().setSessionGeneration(generation).build())
                .build();
    }

    public static Relay.ConnectRequest ack(String commandId, String deviceId, Relay.AckResult result, long generation) {
        return Relay.ConnectRequest.newBuilder()
                .setCommandAck(Relay.CommandAck.newBuilder()
                        .setCommandId(commandId)
                        .setDeviceId(deviceId)
                        .setResult(result)
                        .setSessionGeneration(generation)
                        .setDetail("d")
                        .setDeviceSequence(1)
                        .setLeaseEpoch(1)
                        .build())
                .build();
    }
}
