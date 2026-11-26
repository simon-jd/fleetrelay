package dev.fleetrelay.core.model;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.core.json.RawJson;
import java.time.Instant;
import tools.jackson.databind.annotation.JsonDeserialize;
import tools.jackson.databind.annotation.JsonSerialize;

/** {@code control.OutboxItem}; {@code payload} is raw JSON text. */
@JsonPropertyOrder({"outbox_id", "aggregate_id", "kind", "payload", "created_at", "publication_failures"})
public record OutboxItem(
        @JsonProperty("outbox_id") String id,
        @JsonProperty("aggregate_id") String aggregateId,
        @JsonProperty("kind") String kind,
        @JsonProperty("payload") @JsonSerialize(using = RawJson.Serializer.class)
                @JsonDeserialize(using = RawJson.Deserializer.class) String payload,
        @JsonProperty("created_at") Instant createdAt,
        @JsonProperty("publication_failures") int publicationFailures) {

    public OutboxItem {
        id = id == null ? "" : id;
        aggregateId = aggregateId == null ? "" : aggregateId;
        kind = kind == null ? "" : kind;
        createdAt = createdAt == null ? GoTime.ZERO : createdAt;
    }
}
