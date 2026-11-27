package dev.fleetrelay.jcstress.runtime;

import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.runtime.WorkerGroup;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import org.openjdk.jcstress.annotations.Actor;
import org.openjdk.jcstress.annotations.Arbiter;
import org.openjdk.jcstress.annotations.Expect;
import org.openjdk.jcstress.annotations.JCStressTest;
import org.openjdk.jcstress.annotations.Outcome;
import org.openjdk.jcstress.annotations.State;
import org.openjdk.jcstress.infra.results.I_Result;

/** Splitting the membership lock omits a started body or joins a live thread. */
@JCStressTest
@Outcome(id = "0", expect = Expect.ACCEPTABLE, desc = "release joined every body that ran")
@Outcome(id = "1", expect = Expect.FORBIDDEN, desc = "body absent from the snapshot")
@Outcome(id = "2", expect = Expect.FORBIDDEN, desc = "snapshotted thread alive at release")
@Outcome(id = "3", expect = Expect.FORBIDDEN, desc = "body ran after worker threw")
@State
public class WorkerGroupShutdownRaceStress {

    final List<Thread> ran = new CopyOnWriteArrayList<>();
    final WorkerGroup group;
    volatile int workerReady;
    volatile int shutdownReady;
    volatile boolean rejected;
    volatile int code;

    public WorkerGroupShutdownRaceStress() {
        WorkerGroup[] box = new WorkerGroup[1];
        box[0] = WorkerGroup.start(Ctx.background(), () -> {
            List<Thread> snapshot = box[0].joinedSnapshot();
            for (Thread thread : ran) {
                if (!snapshot.contains(thread)) {
                    code = 1;
                }
            }
            for (Thread thread : snapshot) {
                if (thread.isAlive()) {
                    code = 2;
                }
            }
        });
        group = box[0];
    }

    @Actor
    public void addWorker() {
        workerReady = 1;
        while (shutdownReady == 0) {
            Thread.onSpinWait();
        }
        try {
            group.worker("w", () -> ran.add(Thread.currentThread()));
        } catch (IllegalStateException rejectedWorker) {
            rejected = true;
        }
    }

    @Actor
    public void shutDown() {
        shutdownReady = 1;
        while (workerReady == 0) {
            Thread.onSpinWait();
        }
        group.shutdown();
    }

    @Arbiter
    public void arbiter(I_Result result) {
        int observed = code;
        if (rejected && !ran.isEmpty()) {
            observed = 3;
        }
        result.r1 = observed;
    }
}
