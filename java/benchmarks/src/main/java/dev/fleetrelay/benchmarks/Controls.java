package dev.fleetrelay.benchmarks;

import java.util.concurrent.TimeUnit;
import org.openjdk.jmh.annotations.Benchmark;
import org.openjdk.jmh.annotations.BenchmarkMode;
import org.openjdk.jmh.annotations.Fork;
import org.openjdk.jmh.annotations.Level;
import org.openjdk.jmh.annotations.Measurement;
import org.openjdk.jmh.annotations.Mode;
import org.openjdk.jmh.annotations.OutputTimeUnit;
import org.openjdk.jmh.annotations.Scope;
import org.openjdk.jmh.annotations.Setup;
import org.openjdk.jmh.annotations.State;
import org.openjdk.jmh.annotations.Warmup;

/**
 * The instrument's own controls, measured in the same run as the real benchmarks.
 * <ul>
 *   <li>{@code baseline}: an empty method, the floor of the harness on this JVM and CPU set. The runner's fold check
 *       compares every average time with it.</li>
 *   <li>{@code unconsumed}: the negative control, JMH's classic dead-code case: a pure computation whose result is
 *       dropped. The JIT removes it, so it scores near {@code baseline}, and the fold check must report it.</li>
 *   <li>{@code consumed}: the same computation returned to JMH; it must not be reported.</li>
 * </ul>
 */
@BenchmarkMode(Mode.AverageTime)
@OutputTimeUnit(TimeUnit.NANOSECONDS)
@Warmup(iterations = 5, time = 1)
@Measurement(iterations = 5, time = 1)
@Fork(3)
@State(Scope.Thread)
public class Controls {

    /** A field, not a constant, so the computation cannot be folded at compile time. */
    double x;

    @Setup(Level.Trial)
    public void load() {
        x = Math.PI;
        Sanity.check(Math.abs(Math.log(x) - 1.1447298858494002) < 1e-15, "log(pi)");
    }

    @Benchmark
    public void baseline() {
        // Intentionally empty.
    }

    @Benchmark
    public void unconsumed() {
        Math.log(x);
    }

    @Benchmark
    public double consumed() {
        return Math.log(x);
    }
}
