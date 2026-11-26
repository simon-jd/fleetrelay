package dev.fleetrelay.core.model;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;
import dev.fleetrelay.core.json.EmptyJsonString;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.core.json.RawJson;
import dev.fleetrelay.core.json.ZeroStringEnum;
import java.time.Instant;
import tools.jackson.databind.annotation.JsonDeserialize;
import tools.jackson.databind.annotation.JsonSerialize;

/**
 * {@code control.Command}. {@code payload} is the raw JSON text ({@code json.RawMessage}); it is written compacted.
 * {@code result_detail} is omitted when empty ({@code omitempty}).
 */
@JsonPropertyOrder({
    "command_id", "idempotency_key", "operator_id", "device_id", "device_sequence", "lease_id", "lease_epoch",
    "command_type", "payload", "delivery_policy", "expires_at", "status", "result_detail", "created_at", "updated_at"
})
public record Command(
        @JsonProperty("command_id") String id,
        @JsonProperty("idempotency_key") String idempotencyKey,
        @JsonProperty("operator_id") String operatorId,
        @JsonProperty("device_id") String deviceId,
        @JsonProperty("device_sequence") long deviceSequence,
        @JsonProperty("lease_id") String leaseId,
        @JsonProperty("lease_epoch") long leaseEpoch,
        @JsonProperty("command_type") String type,
        @JsonProperty("payload") @JsonSerialize(using = RawJson.Serializer.class)
                @JsonDeserialize(using = RawJson.Deserializer.class) String payload,
        @JsonProperty("delivery_policy") @JsonSerialize(nullsUsing = EmptyJsonString.class)
                @JsonDeserialize(using = ZeroStringEnum.class) DeliveryPolicy deliveryPolicy,
        @JsonProperty("expires_at") GoTime.Value expiresAt,
        @JsonProperty("status") @JsonSerialize(nullsUsing = EmptyJsonString.class)
                @JsonDeserialize(using = ZeroStringEnum.class) CommandStatus status,
        @JsonProperty("result_detail") @JsonInclude(JsonInclude.Include.NON_EMPTY) String resultDetail,
        @JsonProperty("created_at") GoTime.Value createdAt,
        @JsonProperty("updated_at") GoTime.Value updatedAt) {

    public Command {
        id = id == null ? "" : id;
        idempotencyKey = idempotencyKey == null ? "" : idempotencyKey;
        operatorId = operatorId == null ? "" : operatorId;
        deviceId = deviceId == null ? "" : deviceId;
        leaseId = leaseId == null ? "" : leaseId;
        type = type == null ? "" : type;
        expiresAt = expiresAt == null ? GoTime.ZERO : expiresAt;
        resultDetail = resultDetail == null ? "" : resultDetail;
        createdAt = createdAt == null ? GoTime.ZERO : createdAt;
        updatedAt = updatedAt == null ? GoTime.ZERO : updatedAt;
    }

    /** Copy with a new status, result detail and update time (the store's state-change write). */
    public Command withStatus(CommandStatus newStatus, String detail, Instant now) {
        return new Command(id, idempotencyKey, operatorId, deviceId, deviceSequence, leaseId, leaseEpoch, type, payload,
                deliveryPolicy, expiresAt, newStatus, detail, createdAt, GoTime.utc(now));
    }

    /** Copy with a new status and update time, keeping the result detail. */
    public Command withStatus(CommandStatus newStatus, Instant now) {
        return withStatus(newStatus, resultDetail, now);
    }
}
