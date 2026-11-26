package dev.fleetrelay.core.model;

/** {@code control.RetryCandidate} (not serialized). */
public record RetryCandidate(Command command, CommandAttempt lastAttempt, int attemptCount) {}
