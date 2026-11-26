package dev.fleetrelay.core.model;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;
import dev.fleetrelay.core.json.GoTime;
import java.time.Instant;

/** {@code control.CommandAttempt}; {@code attempt} is Go's {@code uint32}. */
@JsonPropertyOrder({
    "command_id", "attempt", "target_gateway_id", "target_session_generation", "routed_at", "attempt_deadline"
})
public record CommandAttempt(
        @JsonProperty("command_id") String commandId,
        @JsonProperty("attempt") int attempt,
        @JsonProperty("target_gateway_id") String targetGatewayId,
        @JsonProperty("target_session_generation") long targetSessionGeneration,
        @JsonProperty("routed_at") GoTime.Value routedAt,
        @JsonProperty("attempt_deadline") GoTime.Value deadline) {

    public CommandAttempt {
        commandId = commandId == null ? "" : commandId;
        targetGatewayId = targetGatewayId == null ? "" : targetGatewayId;
        routedAt = routedAt == null ? GoTime.ZERO : routedAt;
        deadline = deadline == null ? GoTime.ZERO : deadline;
    }

    public CommandAttempt withDeadline(Instant t) {
        return new CommandAttempt(commandId, attempt, targetGatewayId, targetSessionGeneration, routedAt, GoTime.utc(t));
    }
}
