package dev.fleetrelay.core.model;

import dev.fleetrelay.core.ControlException;
import dev.fleetrelay.core.ErrorKind;

/** {@code control.CommandStatus}; the enum constant names are the wire/database strings. */
public enum CommandStatus {
    REJECTED,
    ACCEPTED,
    PENDING_TRANSPORT,
    DISPATCHED,
    SUCCEEDED,
    FAILED,
    ACK_TIMEOUT,
    EXPIRED,
    CANCELLED;

    /** {@code TerminalForOrdering}: SUCCEEDED, FAILED, EXPIRED, CANCELLED (not REJECTED, not ACK_TIMEOUT). */
    public boolean terminalForOrdering() {
        return this == SUCCEEDED || this == FAILED || this == EXPIRED || this == CANCELLED;
    }

    /** {@code control.CanTransition}, edge for edge. */
    public static boolean canTransition(CommandStatus from, CommandStatus to) {
        if (from == null) {
            return false;
        }
        return switch (from) {
            case ACCEPTED -> to == PENDING_TRANSPORT || to == REJECTED;
            case PENDING_TRANSPORT -> to == DISPATCHED || to == EXPIRED || to == CANCELLED;
            case DISPATCHED -> to == SUCCEEDED || to == FAILED || to == ACK_TIMEOUT;
            // A late application ACK is reconciliation, not a second execution.
            case ACK_TIMEOUT -> to == SUCCEEDED || to == FAILED;
            default -> false;
        };
    }

    /** {@code control.ValidateTransition}: throws {@code invalid command state transition: FROM -> TO}. */
    public static void validateTransition(CommandStatus from, CommandStatus to) {
        if (!canTransition(from, to)) {
            throw ControlException.wrap(ErrorKind.INVALID_STATE, from + " -> " + to);
        }
    }

    /** The status named {@code text}, or {@code null} when it is not a known status (Go would keep the string). */
    public static CommandStatus parse(String text) {
        if (text == null) {
            return null;
        }
        for (CommandStatus s : values()) {
            if (s.name().equals(text)) {
                return s;
            }
        }
        return null;
    }
}
