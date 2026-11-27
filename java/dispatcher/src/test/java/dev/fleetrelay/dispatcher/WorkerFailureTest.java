package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.runtime.WorkerGroup;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;
import org.junit.jupiter.api.Test;

/** A worker {@link AssertionError} makes the int-returning loop path exit 2, and only after both workers have joined. */
class WorkerFailureTest {

    @Test
    void workerErrorReturnsTwoAfterJoin() {
        AtomicBoolean closed = new AtomicBoolean();
        List<String> problems = new ArrayList<>();
        Leadership lead = new Leadership() {
            @Override
            public void check() {}

            @Override
            public void close() {
                WorkerGroup group = DispatcherLoop.current;
                if (group == null) {
                    problems.add("current was cleared before close");
                } else if (group.joinedSnapshot().size() != 2) {
                    problems.add("snapshot " + group.joinedSnapshot().size());
                } else if (group.joinedSnapshot().stream().anyMatch(Thread::isAlive)) {
                    problems.add("a joined worker was still alive");
                }
                closed.set(true);
            }
        };
        Support.ForwardingStore store = new Support.ForwardingStore() {
            @Override
            public List<dev.fleetrelay.core.model.OutboxItem> claimOutbox(int limit) {
                throw new AssertionError("boom");
            }

            @Override
            public List<dev.fleetrelay.core.model.RetryCandidate> listRetryCandidates(Instant now, int limit) {
                return List.of();
            }
        };
        long started = System.nanoTime();
        int code;
        try {
            DispatcherLoop.run(Ctx.background(), store, lead, new Support.NoopRedis(), DispatcherClock.INSTANCE, 3,
                    () -> {});
            code = 0;
        } catch (AssertionError e) {
            code = 2;
        }
        assertThat(Duration.ofNanos(System.nanoTime() - started)).isLessThan(Duration.ofSeconds(5));
        assertThat(code).isEqualTo(2);
        assertThat(closed).isTrue();
        assertThat(problems).isEmpty();
    }
}
