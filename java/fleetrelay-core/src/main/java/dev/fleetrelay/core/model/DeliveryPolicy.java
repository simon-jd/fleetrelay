package dev.fleetrelay.core.model;

/** {@code control.DeliveryPolicy}; constant names are the wire strings. */
public enum DeliveryPolicy {
    REQUIRE_ONLINE,
    QUEUE_UNTIL;

    /** The policy named {@code text}, or {@code null} if unknown. */
    public static DeliveryPolicy parse(String text) {
        if (text == null) {
            return null;
        }
        for (DeliveryPolicy p : values()) {
            if (p.name().equals(text)) {
                return p;
            }
        }
        return null;
    }
}
