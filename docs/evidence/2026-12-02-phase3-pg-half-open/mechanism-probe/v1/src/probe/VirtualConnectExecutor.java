package probe;

import java.util.concurrent.Executor;

/** Same idea as control-api's PgConnectExecutor: each login attempt on a new virtual thread. */
public final class VirtualConnectExecutor implements Executor {

    public VirtualConnectExecutor() {
    }

    @Override
    public void execute(Runnable command) {
        Thread.ofVirtual().name("probe-pg-connect").start(command);
    }
}
