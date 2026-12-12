package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.store.CommandListener;
import dev.fleetrelay.store.ListenerTrace;
import java.sql.SQLException;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;

/** Record close order on the threads releasing real resources, including state on entry to Redis.close. */
final class IdleListenerShutdown implements CommandListener.Factory {
    private final PrivateDb db;
    private final ListenerTrace trace = new ListenerTrace();
    private final List<String> events = new CopyOnWriteArrayList<>();
    final CountDownLatch idle = new CountDownLatch(1);
    private int listenerPid;
    private List<Integer> holdersAtRelease;
    private List<String> joinedNames;
    private List<String> liveAtRelease;
    private boolean releasedAtRedisClose;

    IdleListenerShutdown(PrivateDb db) {
        this.db = db;
    }

    @Override
    public CommandListener open() throws SQLException {
        CommandListener session = trace.open(db.dsn);
        try {
            listenerPid = trace.pid();
        } catch (SQLException | RuntimeException | Error failure) {
            session.close();
            throw failure;
        }
        events.add("listen");
        return new CommandListener() {
            @Override
            public boolean poll() throws SQLException {
                boolean notified = session.poll();
                if (!notified) {
                    idle.countDown();
                }
                return notified;
            }

            @Override
            public void heartbeat() throws SQLException {
                session.heartbeat();
            }

            @Override
            public void close() throws SQLException {
                session.close();
                events.add("listener closed");
            }
        };
    }

    void closeRedis(RedisOps client) {
        events.add("redis closing");
        try {
            releasedAtRedisClose = trace.released();
            var threads = DispatcherLoop.current.joinedSnapshot();
            joinedNames = threads.stream().map(Thread::getName).toList();
            liveAtRelease = threads.stream().filter(Thread::isAlive).map(Thread::getName).toList();
            holdersAtRelease = HalfOpenRig.lockHolders(db);
        } catch (SQLException failure) {
            throw new IllegalStateException("observe listener on Redis release", failure);
        } finally {
            client.close();
            events.add("redis closed");
        }
    }

    Leadership observe(Leadership lead) {
        return new Leadership() {
            @Override
            public void check() {
                lead.check();
            }

            @Override
            public void close() {
                events.add("leadership closing");
                lead.close();
                events.add("leadership closed");
            }
        };
    }

    void verify(int leader) throws InterruptedException {
        assertThat(events).containsExactly("listen", "listener closed", "redis closing", "redis closed",
                "leadership closing", "leadership closed");
        assertThat(releasedAtRedisClose).as("JDBC closed and timeout executor terminated on Redis close entry").isTrue();
        assertThat(joinedNames).containsExactlyInAnyOrder("dispatch", "dispatcher-listen", "leadership");
        assertThat(liveAtRelease).isEmpty();
        assertThat(listenerPid).isPositive().isNotEqualTo(leader);
        assertThat(holdersAtRelease).containsExactly(leader);
        NotifyDispatchRig.await("listener backend disconnected after normal shutdown", () -> db.jdbc.sql("""
                SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid=?
                """).param(listenerPid).query(Integer.class).single() == 0);
        assertThat(HalfOpenRig.lockHolders(db)).isEmpty();
        try (var contender = db.store.tryDispatcherLeadership().orElseThrow()) {
            contender.check();
        }
    }
}
