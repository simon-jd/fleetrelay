package dev.fleetrelay.core.model;

/** {@code ResolveAttemptDeadline}: {@code changed} means the command status was written. */
public record DeadlineResolution(Command command, boolean changed) {}