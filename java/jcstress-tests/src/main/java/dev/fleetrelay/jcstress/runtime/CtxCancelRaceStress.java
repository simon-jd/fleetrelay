package dev.fleetrelay.jcstress.runtime;

import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.runtime.ManualClock;
import org.openjdk.jcstress.annotations.Actor;
import org.openjdk.jcstress.annotations.Arbiter;
import org.openjdk.jcstress.annotations.Expect;
import org.openjdk.jcstress.annotations.JCStressTest;
import org.openjdk.jcstress.annotations.Outcome;
import org.openjdk.jcstress.annotations.State;
import org.openjdk.jcstress.infra.results.I_Result;

/** Deleting the propagate recheck leaves a live child, outcome 2. */
@JCStressTest
@Outcome(id = "1", expect = Expect.ACCEPTABLE, desc = "every child done")
@Outcome(id = "2", expect = Expect.FORBIDDEN, desc = "a live child")
@State
public class CtxCancelRaceStress {

    final ManualClock clock = new ManualClock(0);
    final Ctx parent = Ctx.background(clock).withCancel();
    final Ctx[] children = new Ctx[32];
    volatile int cancelReady;
    volatile int publishReady;

    @Actor
    public void canceler() {
        cancelReady = 1;
        while (publishReady == 0) {
            Thread.onSpinWait();
        }
        parent.cancel();
    }

    @Actor
    public void publisher() {
        publishReady = 1;
        while (cancelReady == 0) {
            Thread.onSpinWait();
        }
        for (int i = 0; i < children.length; i++) {
            children[i] = parent.withCancel();
        }
    }

    @Arbiter
    public void arbiter(I_Result result) {
        result.r1 = 1;
        for (Ctx child : children) {
            if (child == null || child.err() == null) {
                result.r1 = 2;
                return;
            }
        }
    }
}
