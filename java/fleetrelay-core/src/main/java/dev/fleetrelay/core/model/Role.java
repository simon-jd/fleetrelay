package dev.fleetrelay.core.model;

import com.fasterxml.jackson.annotation.JsonValue;

/** {@code control.Role}; wire values are lowercase. */
public enum Role {
    VIEWER("viewer"),
    OPERATOR("operator"),
    ADMIN("admin");

    private final String wire;

    Role(String wire) {
        this.wire = wire;
    }

    @JsonValue
    public String wire() {
        return wire;
    }

    /** The role with wire value {@code text}, or {@code null} if unknown (Go keeps any string; it is then forbidden). */
    public static Role parse(String text) {
        if (text == null) {
            return null;
        }
        for (Role r : values()) {
            if (r.wire.equals(text)) {
                return r;
            }
        }
        return null;
    }

    /** {@code role == RoleOperator || role == RoleAdmin}. */
    public static boolean canControl(Role role) {
        return role == OPERATOR || role == ADMIN;
    }
}
