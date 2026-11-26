package dev.fleetrelay.contract.ws;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;
import java.util.List;

/**
 * WebSocket payload shapes of {@code cmd/stream-gateway/main.go}. Payloads the Go code builds from maps have sorted
 * keys; struct payloads keep declaration order.
 */
public final class WsPayloads {

    private WsPayloads() {}

    /** Inbound {@code authenticate}: {@code {"token": "..."}}. */
    public record Authenticate(@JsonProperty("token") String token) {
        public Authenticate {
            token = token == null ? "" : token;
        }
    }

    /** Outbound {@code error}: {@code {"message": "..."}}. */
    public record ErrorMessage(@JsonProperty("message") String message) {}

    /** Outbound {@code authenticated}: map, sorted keys. */
    @JsonPropertyOrder({"operator_id", "role"})
    public record Authenticated(@JsonProperty("operator_id") String operatorId, @JsonProperty("role") String role) {}

    /** Outbound {@code resume.complete}: map, sorted keys; Go always sends {@code replayed: 0, durable_replay: false}. */
    @JsonPropertyOrder({"durable_replay", "replayed"})
    public record ResumeComplete(
            @JsonProperty("durable_replay") boolean durableReplay, @JsonProperty("replayed") int replayed) {

        public static final ResumeComplete GO_DEFAULT = new ResumeComplete(false, 0);
    }

    /** Outbound {@code lease.changed}: {@code {"lease": <Lease>}}. */
    public record LeaseChanged<L>(@JsonProperty("lease") L lease) {}

    /** Outbound {@code snapshot}: the {@code GET /v1/devices} body; {@code devices} may be {@code null}. */
    public record Snapshot<D>(@JsonProperty("devices") List<D> devices) {}
}
