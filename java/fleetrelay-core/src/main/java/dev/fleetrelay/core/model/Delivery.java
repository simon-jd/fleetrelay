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
        @JsonProperty("attempt") CommandAttempt attempt) {}
