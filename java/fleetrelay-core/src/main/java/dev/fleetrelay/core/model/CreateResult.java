package dev.fleetrelay.core.model;

/** {@code CreateCommand}'s {@code (Command, bool)}: {@code duplicate} means the idempotency key already existed. */
public record CreateResult(Command command, boolean duplicate) {}
