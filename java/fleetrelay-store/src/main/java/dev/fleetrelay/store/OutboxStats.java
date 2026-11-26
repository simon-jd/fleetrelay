package dev.fleetrelay.store;

/**
 * {@code postgres.OutboxStats}: committed-state gauges including delayed rows. An empty due-work batch does not mean
 * that the backlog is healthy.
 */
public record OutboxStats(long pending, long retryWaiting, double oldestSeconds) {}
