package dev.fleetrelay.gateway.connect;

import io.grpc.stub.ServerCallStreamObserver;
import fleetrelay.v1.Relay;
import java.util.concurrent.atomic.LongAdder;

/**
 * Test seams. All hooks are null in production. {@link #cancelUnparks} is replaced for each stream.
 * {@link #factory} is null unless a test injects a {@link DeviceOutbound}.
 */
public final class ConnectHooks {

    public static volatile Runnable beforeOnNext;
    public static volatile Runnable afterOnNext;
    public static volatile Runnable afterDispatched;
    public static volatile Runnable cancelObserved;
    public static volatile Runnable beforeExitCleanup;
    /** Runs at the start of each send-loop iteration. Null in production. */
    public static volatile Runnable beforeSendChoice;
    public static volatile LongAdder cancelUnparks;
    public static volatile ServerOutbound currentServer;
    public static volatile DeviceOutboundFactory factory;

    private ConnectHooks() {}

    public static void reset() {
        beforeOnNext = null;
        afterOnNext = null;
        afterDispatched = null;
        cancelObserved = null;
        beforeExitCleanup = null;
        beforeSendChoice = null;
        cancelUnparks = null;
        currentServer = null;
        factory = null;
    }

    @FunctionalInterface
    public interface DeviceOutboundFactory {
        DeviceOutbound create(ServerCallStreamObserver<Relay.ConnectResponse> observer);
    }
}
