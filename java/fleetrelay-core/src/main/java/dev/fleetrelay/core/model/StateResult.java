package dev.fleetrelay.core.model;

/**
 * {@code TransitionCommand}, {@code MarkDispatched} and {@code Acknowledge}: {@code duplicate} means the command was
 * already in the requested state and nothing was written.
 */
public record StateResult(Command command, boolean duplicate) {}
