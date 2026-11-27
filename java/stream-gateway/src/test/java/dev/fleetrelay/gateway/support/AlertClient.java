package dev.fleetrelay.gateway.support;

import fleetrelay.v1.DeviceRelayServiceGrpc;
import fleetrelay.v1.Relay;
import io.grpc.ManagedChannel;
import io.grpc.netty.NettyChannelBuilder;
import io.grpc.stub.StreamObserver;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * Sends one device alert and one telemetry sample, then half-closes. Used by gateway-redis-diff on both stacks.
 * Arguments: host port deviceId.
 */
public final class AlertClient {

    public static void main(String[] args) throws Exception {
        if (args.length < 3) {
            System.err.println("usage: AlertClient host port deviceId");
            System.exit(2);
            return;
        }
        ManagedChannel channel = NettyChannelBuilder.forAddress(args[0], Integer.parseInt(args[1]))
                .usePlaintext()
                .build();
        CountDownLatch hello = new CountDownLatch(1);
        CountDownLatch done = new CountDownLatch(1);
        DeviceRelayServiceGrpc.DeviceRelayServiceStub stub = DeviceRelayServiceGrpc.newStub(channel);
        StreamObserver<Relay.ConnectRequest> outbound = stub.connect(new StreamObserver<>() {
            @Override
            public void onNext(Relay.ConnectResponse value) {
                if (value.hasHello()) {
                    hello.countDown();
                }
            }

            @Override
            public void onError(Throwable t) {
                done.countDown();
            }

            @Override
            public void onCompleted() {
                done.countDown();
            }
        });
        try {
            outbound.onNext(Relay.ConnectRequest.newBuilder()
                    .setHello(Relay.DeviceHello.newBuilder()
                            .setDeviceId(args[2])
                            .setAdapter("vacuum-sim")
                            .addCapabilities("PAUSE_TASK")
                            .build())
                    .build());
            if (!hello.await(10, TimeUnit.SECONDS)) {
                System.err.println("no server hello");
                System.exit(2);
                return;
            }
            outbound.onNext(Relay.ConnectRequest.newBuilder()
                    .setAlert(Relay.DeviceAlert.newBuilder().setCode("brush").setDetail("stuck").setSeverity("warn").build())
                    .build());
            outbound.onNext(Relay.ConnectRequest.newBuilder()
                    .setTelemetry(Relay.Telemetry.newBuilder()
                            .setTopic("probe")
                            .setFields(com.google.protobuf.Struct.newBuilder()
                                    .putFields("k", com.google.protobuf.Value.newBuilder().setNumberValue(1).build())
                                    .build())
                            .build())
                    .build());
            Thread.sleep(300);
            outbound.onCompleted();
            done.await(5, TimeUnit.SECONDS);
        } finally {
            channel.shutdownNow();
            channel.awaitTermination(3, TimeUnit.SECONDS);
        }
    }

    private AlertClient() {}
}
