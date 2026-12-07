package dev.fleetrelay.gateway.connect;

import dev.fleetrelay.gateway.GatewayThreads;
import java.time.Duration;
import java.util.concurrent.atomic.AtomicReference;

/** Test access to the package-private heartbeat ticker of {@link ConnectService}. */
public final class PulseProbe {

    private final ConnectService.Pulse pulse;
    public final AtomicReference<Thread> parked;

    private PulseProbe(ConnectService.Pulse pulse, AtomicReference<Thread> parked) {
        this.pulse = pulse;
        this.parked = parked;
    }

    public static PulseProbe start(GatewayThreads threads, Duration period) {
        AtomicReference<Thread> parked = new AtomicReference<>(Thread.currentThread());
        return new PulseProbe(new ConnectService.Pulse(parked, period, threads), parked);
    }

    public boolean poll() {
        return pulse.poll();
    }

    public boolean take() {
        return pulse.take();
    }

    public void stop() {
        pulse.stop();
    }
}
