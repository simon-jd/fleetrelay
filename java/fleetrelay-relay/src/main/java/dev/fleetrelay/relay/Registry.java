package dev.fleetrelay.relay;

import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.locks.ReadWriteLock;
import java.util.concurrent.locks.ReentrantReadWriteLock;

/**
 * Port of {@code relay.Registry}. {@link #register} replaces the device's connection and closes the previous
 * connection's replaced signal. {@link #remove} deletes the entry only when the generation number matches, and reports
 * whether it did.
 * {@link #route} loads the connection under the read lock, then checks the generation and offers outside that
 * lock, matching Go: the offer goes to the loaded connection, never to a connection registered later, and a full
 * buffer does not hold the registry lock.
 */
public final class Registry {

    private final ReadWriteLock lock = new ReentrantReadWriteLock();
    private final Map<String, DeviceConnection> devices = new HashMap<>();

    /** {@code NewRegistry}. */
    public Registry() {}

    /**
     * {@code Register}. Returns the connection that was replaced, or {@code null} when the device had none.
     * The previous connection's replaced signal is closed exactly once for this call.
     */
    public DeviceConnection register(String deviceId, DeviceConnection connection) {
        if (connection == null) {
            throw new NullPointerException("connection");
        }
        String id = device(deviceId);
        lock.writeLock().lock();
        try {
            DeviceConnection previous = devices.get(id);
            if (previous != null) {
                previous.signalReplaced();
            }
            devices.put(id, connection);
            return previous;
        } finally {
            lock.writeLock().unlock();
        }
    }

    /**
     * {@code Remove}. Returns whether this call observed {@code generation} and deleted that entry. No effect when
     * the current generation is different. Does not close Replaced. Go's {@code Remove} returns nothing; the boolean
     * is that observation, taken under the write lock.
     */
    public boolean remove(String deviceId, long generation) {
        String id = device(deviceId);
        lock.writeLock().lock();
        try {
            DeviceConnection current = devices.get(id);
            if (current != null && current.generation() == generation) {
                devices.remove(id);
                return true;
            }
            return false;
        } finally {
            lock.writeLock().unlock();
        }
    }

    /**
     * {@code Route}. Throws {@link NoConnectionException}, {@link GenerationException}, or
     * {@link SlowConsumerException} with Go's texts. The command is queued only on the connection whose generation
     * was checked, and only when that buffer has room.
     */
    public void route(String deviceId, long generation, RoutedCommand command) {
        if (command == null) {
            throw new NullPointerException("command");
        }
        String id = device(deviceId);
        DeviceConnection conn;
        lock.readLock().lock();
        try {
            conn = devices.get(id);
        } finally {
            lock.readLock().unlock();
        }
        if (conn == null) {
            throw new NoConnectionException();
        }
        if (conn.generation() != generation) {
            throw new GenerationException();
        }
        if (!conn.offer(command)) {
            throw new SlowConsumerException();
        }
    }

    /** The connection currently registered for {@code deviceId}, or {@code null}. */
    public DeviceConnection lookup(String deviceId) {
        String id = device(deviceId);
        lock.readLock().lock();
        try {
            return devices.get(id);
        } finally {
            lock.readLock().unlock();
        }
    }

    private static String device(String deviceId) {
        if (deviceId == null) {
            throw new NullPointerException("deviceId");
        }
        return deviceId;
    }
}
