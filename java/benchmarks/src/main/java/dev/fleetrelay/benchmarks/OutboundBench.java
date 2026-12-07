package dev.fleetrelay.benchmarks;

import dev.fleetrelay.relay.Outbound;
import dev.fleetrelay.relay.SlowConsumerException;
import java.util.Arrays;
import java.util.Map;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.openjdk.jmh.annotations.AuxCounters;
import org.openjdk.jmh.annotations.Benchmark;
import org.openjdk.jmh.annotations.BenchmarkMode;
import org.openjdk.jmh.annotations.Fork;
import org.openjdk.jmh.annotations.Group;
import org.openjdk.jmh.annotations.GroupThreads;
import org.openjdk.jmh.annotations.Level;
import org.openjdk.jmh.annotations.Measurement;
import org.openjdk.jmh.annotations.Mode;
import org.openjdk.jmh.annotations.OutputTimeUnit;
import org.openjdk.jmh.annotations.Param;
import org.openjdk.jmh.annotations.Scope;
import org.openjdk.jmh.annotations.Setup;
import org.openjdk.jmh.annotations.State;
import org.openjdk.jmh.annotations.Warmup;
import org.openjdk.jmh.infra.Blackhole;

/**
 * {@link Outbound} under contention: N producer threads against one consumer thread on one queue (a JMH group of N + 1
 * threads; groups {@code reliable_p1} to {@code reliable_p8} and {@code telemetry_p1} to {@code telemetry_p8}).
 * Only methods that exist on every commit the measuring package compares are called (the constructor,
 * {@code pushReliable}, the timed {@code pollReliable}, {@code putTelemetry}, {@code drainTelemetry}); the
 * test-facing high-water mark is not read.
 *
 * <p>The reliable lane is used as the console writer uses it (stream-gateway ws/ConsoleSession.java:51, :240,
 * ws/SessionWriter.java:77): capacity 64, producers push a copy of a frame and drop it when the queue is full (the
 * overflow is caught, as {@code pushQuiet} does), the single consumer receives with a timed poll. The timeout is
 * 1 ms instead of the writer's 50 ms so that a consumer waiting on an empty queue at the end of an iteration delays
 * the iteration end by at most 1 ms; the lock and condition path of a receive is the same either way.
 * The telemetry lane has no production caller in the gateway today; it is measured as the lane P5-5 does not change,
 * so it serves as a within-run control: producers put the latest value for their own device, the consumer drains.
 *
 * <p>{@code regime} sets which side is slowed by {@code work} tokens of {@link Blackhole#consumeCPU} per operation,
 * the stand-in for what each side does between queue operations in the gateway (a watcher's HTTP request, a
 * WebSocket send):
 * <ul>
 *   <li>{@code empty}: each producer spends {@code work * N} tokens before every push, so the total offered rate
 *       does not grow with N and the consumer keeps the queue near empty;</li>
 *   <li>{@code full}: the consumer spends {@code work} tokens after every item, the producers do not wait, so the
 *       queue stays near full and pushes overflow.</li>
 * </ul>
 * Auxiliary counters (pushes, drops, items received, empty receives; puts, non-empty and empty drains) are reported
 * with every result. The runner checks that each regime held, from ratios rather than exact counts: reliable, the
 * share of pushes that overflowed is at most 10 % in {@code empty} and at least 50 % in {@code full}; telemetry, the
 * puts per non-empty drain are at most 1.5 (and some drains found the map empty) in {@code empty} and at least 4 in
 * {@code full}. Zero overflows is not required in {@code empty}: the consumer parks on an empty queue and its wake-up
 * can lag a burst of pushes, so a small overflow share is allowed (the self-test evidence records the observed
 * shares). The number of empty drains says nothing about {@code full}: an empty drain costs nothing and is retried
 * at once, so it counts retries, not how full the map was.
 * A new queue is built for every iteration, so each iteration starts empty.
 */
@BenchmarkMode(Mode.AverageTime)
@OutputTimeUnit(TimeUnit.NANOSECONDS)
@Warmup(iterations = 5, time = 1)
@Measurement(iterations = 5, time = 1)
@Fork(3)
public class OutboundBench {

    /** ConsoleSession.java:51. */
    static final int CAPACITY = 64;

    static final long POLL_TIMEOUT_MS = 1;

    static final String TOPIC = "state";

    @State(Scope.Group)
    public static class Lane {

        @Param({"empty", "full"})
        public String regime;

        /** Probe at 200, 1000, 2000, 5000 tokens: 2000 is the smallest that kept both regimes apart for every N. */
        @Param({"2000"})
        public long work;

        /** Replaced between iterations, while no benchmark thread runs; JMH orders setup before the threads. */
        Outbound outbound;
        byte[] frame;
        byte[] telemetry;
        boolean slowProducers;
        boolean slowConsumer;

        @Setup(Level.Trial)
        public void check() throws InterruptedException {
            Sanity.check(regime.equals("empty") || regime.equals("full"), "unknown regime " + regime);
            Sanity.check(work > 0, "work must be positive");
            slowProducers = regime.equals("empty");
            slowConsumer = regime.equals("full");
            frame = Fixtures.bytes("frame-command-status.json");
            telemetry = Fixtures.bytes("telemetry-state.txt");

            Outbound q = new Outbound(CAPACITY);
            for (int i = 0; i < CAPACITY; i++) {
                q.pushReliable(frame);
            }
            boolean overflowed = false;
            try {
                q.pushReliable(frame);
            } catch (SlowConsumerException expected) {
                overflowed = true;
            }
            Sanity.check(overflowed, "push past capacity " + CAPACITY + " did not overflow");
            for (int i = 0; i < CAPACITY; i++) {
                byte[] got = q.pollReliable(POLL_TIMEOUT_MS, TimeUnit.MILLISECONDS);
                Sanity.check(got != null && got != frame && Arrays.equals(got, frame),
                        "reliable item " + i + " is not a copy of the frame");
            }
            Sanity.check(q.pollReliable(POLL_TIMEOUT_MS, TimeUnit.MILLISECONDS) == null, "drained queue is not empty");

            byte[] older = {1, 2, 3};
            q.putTelemetry("device-check", TOPIC, older);
            q.putTelemetry("device-check", TOPIC, telemetry);
            Map<String, byte[]> drained = q.drainTelemetry();
            Sanity.check(drained.size() == 1, "telemetry did not coalesce per device and topic");
            byte[] latest = drained.values().iterator().next();
            Sanity.check(latest != telemetry && Arrays.equals(latest, telemetry), "telemetry kept the wrong value");
            Sanity.check(q.drainTelemetry().isEmpty(), "second drain is not empty");
        }

        @Setup(Level.Iteration)
        public void fresh() {
            outbound = new Outbound(CAPACITY);
        }
    }

    @State(Scope.Thread)
    @AuxCounters(AuxCounters.Type.EVENTS)
    public static class ReliableCounts {
        public long pushed;
        public long dropped;
        public long received;
        public long emptyPolls;

        @Setup(Level.Iteration)
        public void clean() {
            pushed = 0;
            dropped = 0;
            received = 0;
            emptyPolls = 0;
        }
    }

    @State(Scope.Thread)
    @AuxCounters(AuxCounters.Type.EVENTS)
    public static class TelemetryCounts {
        private static final AtomicInteger NEXT = new AtomicInteger();

        /** One device per producer thread, so the map holds at most N keys. */
        final String device = "device-" + NEXT.getAndIncrement();

        public long puts;
        public long drains;
        public long emptyDrains;

        @Setup(Level.Iteration)
        public void clean() {
            puts = 0;
            drains = 0;
            emptyDrains = 0;
        }
    }

    static void push(Lane lane, ReliableCounts counts, int producers) {
        if (lane.slowProducers) {
            Blackhole.consumeCPU(lane.work * producers);
        }
        try {
            lane.outbound.pushReliable(lane.frame);
            counts.pushed++;
        } catch (SlowConsumerException full) {
            counts.dropped++;
        }
    }

    static byte[] poll(Lane lane, ReliableCounts counts) throws InterruptedException {
        byte[] v = lane.outbound.pollReliable(POLL_TIMEOUT_MS, TimeUnit.MILLISECONDS);
        if (v == null) {
            counts.emptyPolls++;
        } else {
            counts.received++;
            if (lane.slowConsumer) {
                Blackhole.consumeCPU(lane.work);
            }
        }
        return v;
    }

    static void put(Lane lane, TelemetryCounts counts, int producers) {
        if (lane.slowProducers) {
            Blackhole.consumeCPU(lane.work * producers);
        }
        lane.outbound.putTelemetry(counts.device, TOPIC, lane.telemetry);
        counts.puts++;
    }

    static Map<String, byte[]> drain(Lane lane, TelemetryCounts counts) {
        Map<String, byte[]> m = lane.outbound.drainTelemetry();
        if (m.isEmpty()) {
            counts.emptyDrains++;
        } else {
            counts.drains++;
            if (lane.slowConsumer) {
                Blackhole.consumeCPU(lane.work);
            }
        }
        return m;
    }

    // reliable lane

    @Benchmark
    @Group("reliable_p1")
    @GroupThreads(1)
    public void reliable_p1_push(Lane lane, ReliableCounts counts) {
        push(lane, counts, 1);
    }

    @Benchmark
    @Group("reliable_p1")
    @GroupThreads(1)
    public byte[] reliable_p1_poll(Lane lane, ReliableCounts counts) throws InterruptedException {
        return poll(lane, counts);
    }

    @Benchmark
    @Group("reliable_p2")
    @GroupThreads(2)
    public void reliable_p2_push(Lane lane, ReliableCounts counts) {
        push(lane, counts, 2);
    }

    @Benchmark
    @Group("reliable_p2")
    @GroupThreads(1)
    public byte[] reliable_p2_poll(Lane lane, ReliableCounts counts) throws InterruptedException {
        return poll(lane, counts);
    }

    @Benchmark
    @Group("reliable_p4")
    @GroupThreads(4)
    public void reliable_p4_push(Lane lane, ReliableCounts counts) {
        push(lane, counts, 4);
    }

    @Benchmark
    @Group("reliable_p4")
    @GroupThreads(1)
    public byte[] reliable_p4_poll(Lane lane, ReliableCounts counts) throws InterruptedException {
        return poll(lane, counts);
    }

    @Benchmark
    @Group("reliable_p8")
    @GroupThreads(8)
    public void reliable_p8_push(Lane lane, ReliableCounts counts) {
        push(lane, counts, 8);
    }

    @Benchmark
    @Group("reliable_p8")
    @GroupThreads(1)
    public byte[] reliable_p8_poll(Lane lane, ReliableCounts counts) throws InterruptedException {
        return poll(lane, counts);
    }

    // telemetry lane

    @Benchmark
    @Group("telemetry_p1")
    @GroupThreads(1)
    public void telemetry_p1_put(Lane lane, TelemetryCounts counts) {
        put(lane, counts, 1);
    }

    @Benchmark
    @Group("telemetry_p1")
    @GroupThreads(1)
    public Map<String, byte[]> telemetry_p1_drain(Lane lane, TelemetryCounts counts) {
        return drain(lane, counts);
    }

    @Benchmark
    @Group("telemetry_p2")
    @GroupThreads(2)
    public void telemetry_p2_put(Lane lane, TelemetryCounts counts) {
        put(lane, counts, 2);
    }

    @Benchmark
    @Group("telemetry_p2")
    @GroupThreads(1)
    public Map<String, byte[]> telemetry_p2_drain(Lane lane, TelemetryCounts counts) {
        return drain(lane, counts);
    }

    @Benchmark
    @Group("telemetry_p4")
    @GroupThreads(4)
    public void telemetry_p4_put(Lane lane, TelemetryCounts counts) {
        put(lane, counts, 4);
    }

    @Benchmark
    @Group("telemetry_p4")
    @GroupThreads(1)
    public Map<String, byte[]> telemetry_p4_drain(Lane lane, TelemetryCounts counts) {
        return drain(lane, counts);
    }

    @Benchmark
    @Group("telemetry_p8")
    @GroupThreads(8)
    public void telemetry_p8_put(Lane lane, TelemetryCounts counts) {
        put(lane, counts, 8);
    }

    @Benchmark
    @Group("telemetry_p8")
    @GroupThreads(1)
    public Map<String, byte[]> telemetry_p8_drain(Lane lane, TelemetryCounts counts) {
        return drain(lane, counts);
    }
}
