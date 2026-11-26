package dev.fleetrelay.core.model;

/**
 * {@code control.Ack}. {@code result} is the raw result string (Go keeps any {@code CommandStatus} string);
 * {@link #status()} parses it.
 */
public record Ack(
        String commandId,
        String deviceId,
        String gatewayId,
        long sessionGeneration,
        long leaseEpoch,
        long deviceSequence,
        String result,
        String detail) {

    public Ack {
        commandId = commandId == null ? "" : commandId;
        deviceId = deviceId == null ? "" : deviceId;
        gatewayId = gatewayId == null ? "" : gatewayId;
        result = result == null ? "" : result;
        detail = detail == null ? "" : detail;
    }

    public Ack(String commandId, String deviceId, String gatewayId, long sessionGeneration, long leaseEpoch,
            long deviceSequence, CommandStatus result, String detail) {
        this(commandId, deviceId, gatewayId, sessionGeneration, leaseEpoch, deviceSequence,
                result == null ? "" : result.name(), detail);
    }

    /** The parsed result, {@code null} if not a known status. */
    public CommandStatus status() {
        return CommandStatus.parse(result);
    }
}
