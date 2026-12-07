package dev.fleetrelay.benchmarks;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.Collection;
import java.util.Set;
import java.util.TreeSet;
import org.junit.jupiter.api.Test;
import org.openjdk.jmh.results.RunResult;
import org.openjdk.jmh.results.format.ResultFormatType;
import org.openjdk.jmh.runner.Runner;
import org.openjdk.jmh.runner.options.Options;
import org.openjdk.jmh.runner.options.OptionsBuilder;
import org.openjdk.jmh.runner.options.TimeValue;
import org.openjdk.jmh.runner.options.VerboseMode;

/**
 * Every benchmark once, in this JVM: the Runner API equivalent of {@code -f 0 -wi 0 -i 1 -r 100ms}, fail on error.
 * A failed setup check (the production class did not compute the reference value) fails this test. No score is
 * checked: the run is too short and unforked for any timing to mean anything, and verify must not depend on timing.
 * The only time bound is on the whole run (under 60 s), so the smoke test stays cheap.
 */
class BenchmarkSmokeTest {

    /** Every benchmark, by its JMH name (a group's name for the Outbound groups). */
    static final Set<String> BENCHMARKS = Set.of(
            "dev.fleetrelay.gateway.delivery.StructBench.jsonToStruct",
            "dev.fleetrelay.gateway.delivery.StructBench.structToText",
            "dev.fleetrelay.gateway.delivery.StructBench.structToJsonReference",
            "dev.fleetrelay.devicesim.DigestBench.fingerprint",
            "dev.fleetrelay.benchmarks.OutboundBench.reliable_p1",
            "dev.fleetrelay.benchmarks.OutboundBench.reliable_p2",
            "dev.fleetrelay.benchmarks.OutboundBench.reliable_p4",
            "dev.fleetrelay.benchmarks.OutboundBench.reliable_p8",
            "dev.fleetrelay.benchmarks.OutboundBench.telemetry_p1",
            "dev.fleetrelay.benchmarks.OutboundBench.telemetry_p2",
            "dev.fleetrelay.benchmarks.OutboundBench.telemetry_p4",
            "dev.fleetrelay.benchmarks.OutboundBench.telemetry_p8",
            "dev.fleetrelay.benchmarks.GoMuxFilterBench.filter",
            "dev.fleetrelay.benchmarks.GoMuxFilterBench.filterShared4",
            "dev.fleetrelay.benchmarks.Controls.baseline",
            "dev.fleetrelay.benchmarks.Controls.consumed",
            "dev.fleetrelay.benchmarks.Controls.unconsumed");

    /**
     * One result per benchmark, mode and parameter combination: StructBench 3 methods x 2 modes x 6 shapes (36),
     * DigestBench 6 shapes (6), OutboundBench 8 groups x 2 regimes (16), GoMuxFilterBench 2 x 3 requests (6),
     * Controls 3.
     */
    static final int RESULTS = 36 + 6 + 16 + 6 + 3;

    @Test
    void everyBenchmarkRunsOnceAndPassesItsSetupChecks() throws Exception {
        Path target = Path.of(System.getProperty("benchmarks.outputDirectory")).getParent();
        Path dir = Files.createDirectories(target.resolve("smoke"));
        Options options = new OptionsBuilder()
                .include("^dev\\.fleetrelay\\.")
                .forks(0)
                .warmupIterations(0)
                .measurementIterations(1)
                .measurementTime(TimeValue.milliseconds(100))
                .shouldFailOnError(true)
                .verbosity(VerboseMode.NORMAL)
                .output(dir.resolve("jmh-smoke.log").toString())
                .resultFormat(ResultFormatType.JSON)
                .result(dir.resolve("jmh-smoke.json").toString())
                .build();
        long start = System.nanoTime();
        Collection<RunResult> results = new Runner(options).run();
        Duration took = Duration.ofNanos(System.nanoTime() - start);

        Set<String> names = new TreeSet<>();
        for (RunResult result : results) {
            names.add(result.getParams().getBenchmark());
        }
        assertEquals(new TreeSet<>(BENCHMARKS), names);
        assertEquals(RESULTS, results.size());
        assertTrue(took.compareTo(Duration.ofSeconds(60)) < 0, "smoke run took " + took);
    }
}
