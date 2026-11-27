package dev.fleetrelay.gateway.connect;

import fleetrelay.v1.Relay;

/** Outbound half of a Connect stream. Production delegates to {@code ServerCallStreamObserver}. */
interface DeviceOutbound {

    boolean isReady();

    void setOnReadyHandler(Runnable handler);

    void onNext(Relay.ConnectResponse message);

    boolean isCancelled();
}
