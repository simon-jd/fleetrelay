package dev.fleetrelay.relay;

import fleetrelay.v1.Relay;

/**
 * Port of {@code relay.RoutedCommand}. {@code command} is the protobuf message the gateway sends on the device
 * stream. {@code redisMessageId} is the delivery-stream id acked after that send.
 */
public record RoutedCommand(Relay.Command command, String redisMessageId) {

    public RoutedCommand {
        if (command == null) {
            throw new NullPointerException("command");
        }
        if (redisMessageId == null) {
            throw new NullPointerException("redisMessageId");
        }
    }
}
