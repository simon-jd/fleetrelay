package dev.fleetrelay.relay;

import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Port of {@code relay.DeviceConnection}. The gateway builds one with {@code Commands: make(chan RoutedCommand, 16)}
 * and a {@code Replaced} channel. {@link #COMMAND_BUFFER} is that 16. {@link Registry#register} closes the previous
 * connection's replaced signal, which wakes every waiter the way closing the Go channel does.
 */
public final class DeviceConnection {

    /** {@code make(chan relay.RoutedCommand, 16)} in the gateway connect path. */
    public static final int COMMAND_BUFFER = 16;

    private final long generation;
    private final ArrayBlockingQueue<RoutedCommand> commands;
    private final AtomicInteger replacedSignals = new AtomicInteger();
    private final CountDownLatch replaced = new CountDownLatch(1);

    /** Generation {@code generation} and a command buffer of {@link #COMMAND_BUFFER}. */
    public DeviceConnection(long generation) {
        this(generation, COMMAND_BUFFER);
    }

    /**
     * Generation {@code generation} and a command buffer of {@code commandCapacity}. Capacity is at least 1.
     * Go can build an unbuffered channel; the gateway does not, and this type has no rendezvous buffer.
     */
    public DeviceConnection(long generation, int commandCapacity) {
        if (commandCapacity < 1) {
            throw new IllegalArgumentException("command buffer must be at least 1");
        }
        this.generation = generation;
        this.commands = new ArrayBlockingQueue<>(commandCapacity);
    }

    /** {@code DeviceConnection.Generation}. It does not change after construction. */
    public long generation() {
        return generation;
    }

    /** {@code len(Commands)}. */
    public int commandSize() {
        return commands.size();
    }

    /** Non-blocking receive on {@code Commands}. {@code null} when the buffer is empty. */
    public RoutedCommand pollCommand() {
        return commands.poll();
    }

    /** Receive on {@code Commands} with a timeout. A non-positive timeout does not wait. */
    public RoutedCommand pollCommand(long timeout, TimeUnit unit) throws InterruptedException {
        return commands.poll(timeout, unit);
    }

    /** Blocking receive on {@code Commands}. */
    public RoutedCommand takeCommand() throws InterruptedException {
        return commands.take();
    }

    /**
     * How many times {@link Registry#register} has closed this connection's replaced signal. Go panics on a second
     * {@code close}. A correct registry leaves this at 0 or 1.
     */
    public int replacedSignalCount() {
        return replacedSignals.get();
    }

    /** Non-blocking observe of {@code <-Replaced}. True once the signal has been closed. */
    public boolean isReplaced() {
        return replaced.getCount() == 0;
    }

    /** Blocking receive on {@code Replaced}. Returns immediately when the signal is already closed. */
    public void awaitReplaced() throws InterruptedException {
        replaced.await();
    }

    /** Timed receive on {@code Replaced}. True when the signal is closed before the timeout. */
    public boolean awaitReplaced(long timeout, TimeUnit unit) throws InterruptedException {
        return replaced.await(timeout, unit);
    }

    /** Non-blocking send on {@code Commands}. False when the buffer is full. */
    boolean offer(RoutedCommand command) {
        return commands.offer(command);
    }

    /** Close {@code Replaced}. Further calls keep counting and do not clear the closed state. */
    void signalReplaced() {
        if (replacedSignals.incrementAndGet() == 1) {
            replaced.countDown();
        }
    }
}
