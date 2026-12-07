package dev.fleetrelay.benchmarks;

/**
 * The once-per-trial checks every benchmark runs in its setup, before any measured call: the production class
 * computes the reference value for the committed input. A failure throws, and the runner and the smoke test both run
 * JMH with fail-on-error, so a benchmark measuring a wrong result never produces a score.
 */
public final class Sanity {

    private Sanity() {}

    public static void check(boolean ok, String what) {
        if (!ok) {
            throw new IllegalStateException("benchmark sanity check failed: " + what);
        }
    }
}
