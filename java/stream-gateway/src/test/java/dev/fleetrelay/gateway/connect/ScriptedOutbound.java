package dev.fleetrelay.gateway.connect;

import fleetrelay.v1.Relay;
import java.util.concurrent.atomic.LongAdder;

/** Test outbound. {@code isReady} stays at {@link #ready} until the test changes it. */
public final class ScriptedOutbound implements DeviceOutbound {

    public volatile boolean ready = true;
    public volatile RuntimeException onNextFailure;
    private final LongAdder calls = new LongAdder();
    private volatile Runnable readyHandler;

    public long calls() {
        return calls.sum();
    }

    @Override
    public boolean isReady() {
        return ready;
    }

    @Override
    public void setOnReadyHandler(Runnable handler) {
        this.readyHandler = handler;
    }

    @Override
    public void onNext(Relay.ConnectResponse message) {
        calls.increment();
        RuntimeException failure = onNextFailure;
        if (failure != null) {
            throw failure;
        }
    }

    @Override
    public boolean isCancelled() {
        return false;
    }

    public void fireReady() {
        Runnable handler = readyHandler;
        if (handler != null) {
            handler.run();
        }
    }
}
