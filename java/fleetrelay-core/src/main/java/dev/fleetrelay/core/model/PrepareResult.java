package dev.fleetrelay.core.model;

/**
 * {@code PrepareOutboxCommand}: {@code handled} means the command is not deliverable now (already attempted, not
 * pending, or just expired or cancelled). {@code false} means it is deliverable.
 */
public record PrepareResult(Command command, boolean handled) {}
