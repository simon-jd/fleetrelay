package dev.fleetrelay.core.model;

import dev.fleetrelay.core.json.GoTime;
import java.time.Instant;

/**
 * {@code control.CreateCommandRequest}. {@code role} and {@code deliveryPolicy} are kept as the raw request strings so
 * that {@code ControlService.createCommand} can validate them in Go's order (an unknown role is forbidden, an unknown
 * policy is invalid, an empty policy defaults to REQUIRE_ONLINE). {@code payload} is raw JSON text; {@code null} or
 * empty means {@code {}}.
 */
public record CreateCommandRequest(
        String operatorId,
        String role,
        String deviceId,
        String leaseId,
        String idempotencyKey,
        String type,
        String payload,
        String deliveryPolicy,
        GoTime.Value expiresAt) {

    public CreateCommandRequest {
        operatorId = operatorId == null ? "" : operatorId;
        role = role == null ? "" : role;
        deviceId = deviceId == null ? "" : deviceId;
        leaseId = leaseId == null ? "" : leaseId;
        idempotencyKey = idempotencyKey == null ? "" : idempotencyKey;
        type = type == null ? "" : type;
        payload = payload == null ? "" : payload;
        deliveryPolicy = deliveryPolicy == null ? "" : deliveryPolicy;
        expiresAt = expiresAt == null ? GoTime.ZERO : expiresAt;
    }

    /** Convenience constructor with typed role and policy. */
    public CreateCommandRequest(String operatorId, Role role, String deviceId, String leaseId, String idempotencyKey,
            String type, String payload, DeliveryPolicy deliveryPolicy, Instant expiresAt) {
        this(operatorId, role == null ? "" : role.wire(), deviceId, leaseId, idempotencyKey, type, payload,
                deliveryPolicy == null ? "" : deliveryPolicy.name(), GoTime.utc(expiresAt));
    }

    /** The parsed policy ({@code null} if empty or unknown). */
    public DeliveryPolicy policy() {
        return DeliveryPolicy.parse(deliveryPolicy);
    }

    public CreateCommandRequest withPayload(String p) {
        return new CreateCommandRequest(operatorId, role, deviceId, leaseId, idempotencyKey, type, p, deliveryPolicy,
                expiresAt);
    }

    public CreateCommandRequest withDeliveryPolicy(String p) {
        return new CreateCommandRequest(operatorId, role, deviceId, leaseId, idempotencyKey, type, payload, p,
                expiresAt);
    }

    public CreateCommandRequest withIdempotencyKey(String k) {
        return new CreateCommandRequest(operatorId, role, deviceId, leaseId, k, type, payload, deliveryPolicy,
                expiresAt);
    }

    public CreateCommandRequest withLeaseId(String l) {
        return new CreateCommandRequest(operatorId, role, deviceId, l, idempotencyKey, type, payload, deliveryPolicy,
                expiresAt);
    }

    public CreateCommandRequest withExpiresAt(GoTime.Value t) {
        return new CreateCommandRequest(operatorId, role, deviceId, leaseId, idempotencyKey, type, payload,
                deliveryPolicy, t);
    }

    public CreateCommandRequest withExpiresAt(Instant t) {
        return withExpiresAt(GoTime.utc(t));
    }
}
