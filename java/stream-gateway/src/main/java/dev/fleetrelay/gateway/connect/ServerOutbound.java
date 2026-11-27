package dev.fleetrelay.gateway.connect;

import fleetrelay.v1.Relay;
import io.grpc.stub.ServerCallStreamObserver;
import java.util.concurrent.atomic.LongAdder;

/** Production outbound. {@code onNext} is counted for the real-{@code isReady} row. */
final class ServerOutbound implements DeviceOutbound {

    private final ServerCallStreamObserver<Relay.ConnectResponse> observer;
    private final LongAdder onNexts = new LongAdder();

    ServerOutbound(ServerCallStreamObserver<Relay.ConnectResponse> observer) {
        this.observer = observer;
    }

    long onNextCount() {
        return onNexts.sum();
    }

    @Override
    public boolean isReady() {
        return observer.isReady();
    }

    @Override
    public void setOnReadyHandler(Runnable handler) {
        observer.setOnReadyHandler(handler);
    }

    @Override
    public void onNext(Relay.ConnectResponse message) {
        onNexts.increment();
        observer.onNext(message);
    }

    @Override
    public boolean isCancelled() {
        return observer.isCancelled();
    }

    void setOnCancelHandler(Runnable handler) {
        observer.setOnCancelHandler(handler);
    }
}
