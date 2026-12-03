package dev.fleetrelay.store;

import java.util.concurrent.Executor;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * pgjdbc's {@code connectExecutor} for every connection the store opens ({@link PgBounds#poolProperties},
 * {@link PgBounds#leaderProperties}): each connection attempt that runs under {@code loginTimeout} gets a new virtual
 * thread. On timeout pgjdbc calls {@code cancel(true)}; interrupting a virtual thread blocked in a socket read closes
 * that socket, so an abandoned login leaves neither a thread nor a socket behind. pgjdbc's default executor uses
 * platform threads ("PostgreSQL JDBC driver connection thread"), whose socket reads an interrupt does not end.
 * pgjdbc instantiates this class by name through its public no-argument constructor.
 */
public final class PgConnectExecutor implements Executor {

    private static final ThreadFactory THREADS = Thread.ofVirtual().name("pg-connect-", 0).factory();

    /** Attempts started and not yet finished (test visibility). */
    static final AtomicInteger RUNNING = new AtomicInteger();

    public PgConnectExecutor() {
        // instantiated by pgjdbc's ObjectFactory
    }

    @Override
    public void execute(Runnable command) {
        RUNNING.incrementAndGet();
        try {
            THREADS.newThread(() -> {
                try {
                    command.run();
                } finally {
                    RUNNING.decrementAndGet();
                }
            }).start();
        } catch (RuntimeException | Error e) {
            RUNNING.decrementAndGet();
            throw e;
        }
    }
}
