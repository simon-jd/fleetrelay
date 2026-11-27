package dev.fleetrelay.wsprobe;

/** A probe mismatch, read failure, or deadline. {@link WsProbe} prints the message and exits 2. */
final class ProbeFailure extends RuntimeException {

    ProbeFailure(String message) {
        super(message);
    }
}
