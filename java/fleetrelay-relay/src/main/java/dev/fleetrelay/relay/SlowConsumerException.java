package dev.fleetrelay.relay;

/** {@code relay.ErrSlowConsumer}: a bounded, non-blocking queue (reliable frames or device commands) was full. */
public final class SlowConsumerException extends RuntimeException {

    /** Go's {@code ErrSlowConsumer.Error()}. */
    public static final String MESSAGE = "reliable outbound queue full";

    private static final long serialVersionUID = 1L;

    public SlowConsumerException() {
        super(MESSAGE, null, false, false);
    }
}
