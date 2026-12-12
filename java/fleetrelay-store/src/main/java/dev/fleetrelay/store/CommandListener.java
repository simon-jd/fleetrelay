package dev.fleetrelay.store;

import java.sql.SQLException;

/** A single dispatcher's subscription. A wake only says to check the durable outbox. */
public interface CommandListener extends AutoCloseable {

    boolean poll() throws SQLException;

    void heartbeat() throws SQLException;

    @Override
    void close() throws SQLException;

    @FunctionalInterface
    interface Factory {
        CommandListener open() throws SQLException, InterruptedException;
    }
}
