package dev.fleetrelay.core;

import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.core.model.Ack;
import dev.fleetrelay.core.model.CommandOutcome;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.core.model.DispatchReceipt;
import dev.fleetrelay.core.model.Lease;
import dev.fleetrelay.core.model.Role;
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
    private volatile Clock clock = Clock.systemUTC();

    /** {@code NewService}: a {@code null} presence means always online; a non-positive TTL means 30 s. */
    public ControlService(Store store, Presence presence, Duration leaseTtl) {
        this.store = store;
        this.presence = presence == null ? Presence.ALWAYS_ONLINE : presence;
        this.leaseTtl = leaseTtl == null || leaseTtl.isZero() || leaseTtl.isNegative() ? DEFAULT_LEASE_TTL : leaseTtl;
    }

    /** {@code WithClock}: replaces the clock and returns this service. */
    public ControlService withClock(Clock c) {
        this.clock = c;
        return this;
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
            boolean online;
            try {
                online = presence.online(d.id());
            } catch (Exception e) {
                throw ControlException.wrap(ErrorKind.UNAVAILABLE, "presence: " + e.getMessage());
            }
            out.add(d.withState(online ? "ONLINE" : "OFFLINE"));
        }
        return out;
    }

    public DeviceSession registerSession(Device device, String gatewayId) {
        if (device.id().isEmpty() || gatewayId == null || gatewayId.isEmpty()) {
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

    public CommandOutcome createCommand(CreateCommandRequest req) {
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
        if (req.payload().isEmpty()) {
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
        if (policy == DeliveryPolicy.REQUIRE_ONLINE) {
            boolean online;
            try {
                online = presence.online(req.deviceId());
            } catch (Exception e) {
                throw ControlException.wrap(ErrorKind.UNAVAILABLE, "presence: " + e.getMessage());
            }
            if (!online) {
                throw ControlException.of(ErrorKind.OFFLINE);
            }
        }
        return store.createCommand(req, now);
    }

    public CommandOutcome markDispatched(DispatchReceipt r) {
        if (r.commandId().isEmpty() || r.deviceId().isEmpty() || r.gatewayId().isEmpty()
                || r.sessionGeneration() == 0) {
            throw ControlException.of(ErrorKind.INVALID);
        }
        return store.markDispatched(r, now());
    }

    public CommandOutcome acknowledge(Ack ack) {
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

    private static boolean isEmpty(String s) {
        return s == null || s.isEmpty();
    }

    private static String nz(String s) {
        return s == null ? "" : s;
    }
}
