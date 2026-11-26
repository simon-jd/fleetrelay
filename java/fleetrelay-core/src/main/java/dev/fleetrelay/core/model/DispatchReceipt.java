package dev.fleetrelay.core.model;

/** {@code control.DispatchReceipt}. */
public record DispatchReceipt(String commandId, String deviceId, String gatewayId, long sessionGeneration) {

    public DispatchReceipt {
        commandId = commandId == null ? "" : commandId;
        deviceId = deviceId == null ? "" : deviceId;
        gatewayId = gatewayId == null ? "" : gatewayId;
    }
}
