package dev.fleetrelay.jcstress.selftest;

import org.openjdk.jcstress.annotations.Actor;
import org.openjdk.jcstress.annotations.Expect;
import org.openjdk.jcstress.annotations.JCStressTest;
import org.openjdk.jcstress.annotations.Outcome;
import org.openjdk.jcstress.annotations.State;
import org.openjdk.jcstress.infra.results.I_Result;

/**
 * One actor stores 1, and that outcome is forbidden. There is no race: every sample hits the forbidden outcome,
 * so {@code jcstress-check} must exit 1.
 */
@JCStressTest
@Outcome(id = "0", expect = Expect.ACCEPTABLE, desc = "not produced")
@Outcome(id = "1", expect = Expect.FORBIDDEN, desc = "the actor always stores 1")
@State
public class ForbiddenSanityStress {

    @Actor
    public void actor(I_Result r) {
        r.r1 = 1;
    }
}
