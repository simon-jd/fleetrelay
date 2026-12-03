package dev.fleetrelay.store;

import java.util.concurrent.Executor;

/**
 * A JDBC {@code connectExecutor} a URL can name. It runs the attempt on a platform thread with pgjdbc's own thread
 * name. The store must not select it while the virtual executor is on.
 */
public final class ConflictingConnectExecutor implements Executor {

    public ConflictingConnectExecutor() {
        // pgjdbc instantiates this by name
    }

    @Override
    public void execute(Runnable command) {
        Thread thread = new Thread(command, StoreLoginBoundTest.PLATFORM_CONNECT_THREAD);
        thread.setDaemon(true);
        thread.start();
    }
}
