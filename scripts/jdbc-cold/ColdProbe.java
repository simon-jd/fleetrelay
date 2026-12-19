package dev.fleetrelay.store;

import com.zaxxer.hikari.HikariDataSource;
import java.sql.Connection;
import java.sql.SQLException;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;

/** Observe the real two-store test only in a disposable copy. Never mutate pool fields. */
final class ColdProbe {
    private final long[] nanos = new long[8];
    private final long[] finished = new long[8];
    private long start;

    Connection borrow(PostgresStore store, int index) throws SQLException {
        long before = System.nanoTime();
        try {
            return store.dataSource().getConnection();
        } finally {
            long end = System.nanoTime();
            nanos[index] = end - before;
            finished[index] = end - start;
        }
    }

    void start() {
        start = System.nanoTime();
    }

    void observe(PostgresStore a, PostgresStore b, List<Thread> threads) throws Exception {
        for (int delay : new int[]{250, 900}) {
            for (Thread thread : threads) {
                long left = TimeUnit.MILLISECONDS.toNanos(delay) - (System.nanoTime() - start);
                if (thread.isAlive() && left > 0) {
                    TimeUnit.NANOSECONDS.timedJoin(thread, left);
                }
            }
            if (threads.stream().noneMatch(Thread::isAlive)) {
                return;
            }
            sample("a", a);
            sample("b", b);
        }
    }

    private void sample(String id, PostgresStore store) throws Exception {
        var pool = ((HikariDataSource) store.dataSource()).getHikariPoolMXBean();
        var field = pool.getClass().getDeclaredField("addConnectionExecutor");
        field.setAccessible(true);
        var creator = (ThreadPoolExecutor) field.get(pool);
        System.out.printf("JDBC_SAMPLE %s elapsed_ms=%d waiting=%d active=%d idle=%d total=%d "
                        + "dialing=%d queued=%d completed=%d%n",
                id, TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - start),
                pool.getThreadsAwaitingConnection(), pool.getActiveConnections(), pool.getIdleConnections(),
                pool.getTotalConnections(), creator.getActiveCount(), creator.getQueue().size(),
                creator.getCompletedTaskCount());
    }

    void report(int failures) {
        System.out.println("JDBC_BATCH " + Arrays.stream(finished).max().orElseThrow());
        System.out.println("JDBC_ROUND " + failures + " " + Arrays.toString(nanos));
    }
}
