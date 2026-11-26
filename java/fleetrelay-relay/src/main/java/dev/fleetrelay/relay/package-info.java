/**
 * Port of {@code internal/relay}, used only by the stream gateway: the bounded outbound queue, the device
 * registry, and the routed command. Depends on {@code fleetrelay-contract} for the protobuf command and nothing
 * else. Later phase-2 work fills the types.
 */
package dev.fleetrelay.relay;
