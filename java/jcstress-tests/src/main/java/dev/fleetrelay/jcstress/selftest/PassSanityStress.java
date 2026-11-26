package dev.fleetrelay.jcstress.selftest;

import org.openjdk.jcstress.annotations.Actor;
import org.openjdk.jcstress.annotations.Expect;
import org.openjdk.jcstress.annotations.JCStressTest;
import org.openjdk.jcstress.annotations.Outcome;
import org.openjdk.jcstress.annotations.State;
import org.openjdk.jcstress.infra.results.I_Result;

/** One actor stores 1. The outcome is the one the test accepts, so the run passes. */
@JCStressTest
@Outcome(id = "1", expect = Expect.ACCEPTABLE, desc = "the actor stored 1")
@State
public class PassSanityStress {

    @Actor
    public void actor(I_Result r) {
        r.r1 = 1;
    }
}
