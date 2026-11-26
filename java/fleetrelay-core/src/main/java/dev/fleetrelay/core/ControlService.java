package dev.fleetrelay.core;

import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.core.model.Ack;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.CreateResult;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.core.model.DispatchReceipt;
import dev.fleetrelay.core.model.Lease;
import dev.fleetrelay.core.model.Role;
import dev.fleetrelay.core.model.StateResult;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;

/** {@code control.Service} ({@code internal/control/service.go}): request validation in front of a {@link Store}. */
public final class ControlService {

    private static final Duration DEFAULT_LEASE_TTL = Duration.ofSeconds(30);

    private final Store store;
    private final Presence presence;
    private final Duration leaseTtl;
    private final Clock clock;

    /**
     * {@code NewService}: a {@code null} presence means always online; a non-positive TTL means 30 s. A {@code null}
     * clock is {@link Clock#systemUTC()}.
     */
    public ControlService(Store store, Presence presence, Duration leaseTtl, Clock clock) {
        this.store = store;
        this.presence = presence == null ? Presence.ALWAYS_ONLINE : presence;
        this.leaseTtl = leaseTtl == null || leaseTtl.isZero() || leaseTtl.isNegative() ? DEFAULT_LEASE_TTL : leaseTtl;
        this.clock = clock == null ? Clock.systemUTC() : clock;
    }

    public Duration leaseTtl() {
        return leaseTtl;
    }

    private Instant now() {
        return clock.instant();
    }

    public List<Device> listDevices() {
        List<Device> devices = store.listDevices();
        if (devices == null) {
            return null;
        }
        List<Device> out = new ArrayList<>(devices.size());
        for (Device d : devices) {
            out.add(d.withState(presenceOnline(d.id()) ? "ONLINE" : "OFFLINE"));
        }
        return out;
    }

    public DeviceSession registerSession(Device device, String gatewayId) {
        if (device == null || device.id().isEmpty() || gatewayId == null || gatewayId.isEmpty()) {
            throw ControlException.wrap(ErrorKind.INVALID, "device_id and gateway_id are required");
        }
        return store.registerSession(device, gatewayId, now());
    }

    public Lease acquireLease(Role role, String deviceId, String operatorId) {
        if (!Role.canControl(role)) {
            throw ControlException.of(ErrorKind.FORBIDDEN);
        }
        if (isEmpty(deviceId) || isEmpty(operatorId)) {
            throw ControlException.of(ErrorKind.INVALID);
        }
        return store.acquireLease(deviceId, operatorId, leaseTtl, now());
    }

    public Lease renewLease(Role role, String leaseId, String operatorId) {
        if (!Role.canControl(role)) {
            throw ControlException.of(ErrorKind.FORBIDDEN);
        }
        return store.renewLease(nz(leaseId), nz(operatorId), leaseTtl, now());
    }

    public Lease releaseLease(Role role, String leaseId, String operatorId) {
        if (!Role.canControl(role)) {
            throw ControlException.of(ErrorKind.FORBIDDEN);
        }
        return store.releaseLease(nz(leaseId), nz(operatorId), now());
    }

    public CreateResult createCommand(CreateCommandRequest req) {
        Instant now = now();
        if (!Role.canControl(Role.parse(req.role()))) {
            throw ControlException.of(ErrorKind.FORBIDDEN);
        }
        if (req.deviceId().isEmpty() || req.operatorId().isEmpty() || req.leaseId().isEmpty()
                || req.idempotencyKey().isEmpty() || req.type().isEmpty()) {
            throw ControlException.of(ErrorKind.INVALID);
        }
        if (GoTime.isZero(req.expiresAt()) || !req.expiresAt().isAfter(now)) {
            throw ControlException.of(ErrorKind.EXPIRED);
        }
        // Nil (null) and empty are len 0. The text "null" is a present RawMessage and is left alone.
        if (req.payload() == null || req.payload().isEmpty()) {
            req = req.withPayload("{}");
        }
        if (!GoJson.valid(req.payload())) {
            throw ControlException.wrap(ErrorKind.INVALID, "payload must be JSON");
        }
        if (req.deliveryPolicy().isEmpty()) {
            req = req.withDeliveryPolicy(DeliveryPolicy.REQUIRE_ONLINE.name());
        }
        DeliveryPolicy policy = req.policy();
        if (policy == null) {
            throw ControlException.of(ErrorKind.INVALID);
        }
        if (policy == DeliveryPolicy.REQUIRE_ONLINE && !presenceOnline(req.deviceId())) {
            throw ControlException.of(ErrorKind.OFFLINE);
        }
        return store.createCommand(req, now);
    }

    public StateResult markDispatched(DispatchReceipt r) {
        if (r.commandId().isEmpty() || r.deviceId().isEmpty() || r.gatewayId().isEmpty()
                || r.sessionGeneration() == 0) {
            throw ControlException.of(ErrorKind.INVALID);
        }
        return store.markDispatched(r, now());
    }

    public StateResult acknowledge(Ack ack) {
        if (ack.commandId().isEmpty() || ack.deviceId().isEmpty() || ack.gatewayId().isEmpty()
                || ack.sessionGeneration() == 0 || ack.leaseEpoch() == 0 || ack.deviceSequence() == 0) {
            throw ControlException.of(ErrorKind.INVALID);
        }
        CommandStatus result = ack.status();
        if (result != CommandStatus.SUCCEEDED && result != CommandStatus.FAILED) {
            throw ControlException.of(ErrorKind.INVALID);
        }
        return store.acknowledge(ack, now());
    }

    private boolean presenceOnline(String deviceId) {
        try {
            return presence.online(deviceId);
        } catch (RuntimeException e) {
            Throwable t = e;
            while (t != null) {
                if (t instanceof InterruptedException) {
                    Thread.currentThread().interrupt();
                    break;
                }
                t = t.getCause();
            }
            throw ControlException.wrap(ErrorKind.UNAVAILABLE, "presence: " + e.getMessage());
        }
    }

    private static boolean isEmpty(String s) {
        return s == null || s.isEmpty();
    }

    private static String nz(String s) {
        return s == null ? "" : s;
    }
}
