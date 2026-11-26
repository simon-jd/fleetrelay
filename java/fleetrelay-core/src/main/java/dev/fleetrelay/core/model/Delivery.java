package dev.fleetrelay.core.model;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;

/**
 * {@code control.Delivery}: an immutable transport intent, committed with its attempt. The enclosing outbox ID is the
 * stable delivery ID across Redis retries.
 */
@JsonPropertyOrder({"command", "attempt"})
public record Delivery(
        @JsonProperty("command") Command command,
        @JsonProperty("attempt") CommandAttempt attempt) {

    /** A missing command or attempt is Go's zero value, so a null attempt is not deferred forever. */
    public Delivery {
        if (command == null) {
            command = new Command(null, null, null, null, 0, null, 0, null, null, null, null, null, null, null, null);
        }
        if (attempt == null) {
            attempt = new CommandAttempt(null, 0, null, 0, null, null);
        }
    }
}
