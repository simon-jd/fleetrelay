package dev.fleetrelay.loadgen;

import com.sun.management.OperatingSystemMXBean;
import java.io.IOException;
import java.lang.management.ManagementFactory;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;

/**
 * Once a second, the cumulative process CPU time and a monotonic clock. The summary's CPU figure for an interval is
 * {@code Δprocess_cpu_ns / (Δt_ns × available_processors)}. {@code available_processors} follows the affinity mask
 * on Linux. The raw pairs are {@code cpu.csv}.
 */
final class CpuSampler implements AutoCloseable {

    /** Cumulative process CPU time and a monotonic clock, both in nanoseconds. */
    interface Source {
        long monotonicNanos();

        long processCpuNanos();

        int availableProcessors();

        String cpusAllowedList();
    }

    record Sample(long tNs, long processCpuNs) {}

    /** Arithmetic mean and maximum of the per-interval fractions. Null when there is no interval. */
    record Window(int intervals, Double mean, Double max) {}

    record Report(List<Sample> samples, int availableProcessors, String cpusAllowedList, Long steadyFromNs,
                  Long steadyUntilNs, Window wholeRun, Window steady) {}

    private final Source source;
    private final List<Sample> samples = new ArrayList<>();
    private final ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor(task -> {
        Thread thread = new Thread(task, "loadgen-cpu");
        thread.setDaemon(true);
        return thread;
    });
    private volatile boolean stopped;

    CpuSampler() {
        this(operatingSystem());
    }

    CpuSampler(Source source) {
        this.source = source;
    }

    static Source operatingSystem() {
        return new Source() {
            @Override
            public long monotonicNanos() {
                return System.nanoTime();
            }

            @Override
            public long processCpuNanos() {
                java.lang.management.OperatingSystemMXBean bean = ManagementFactory.getOperatingSystemMXBean();
                if (bean instanceof OperatingSystemMXBean sun) {
                    return sun.getProcessCpuTime();
                }
                return -1L;
            }

            @Override
            public int availableProcessors() {
                return Runtime.getRuntime().availableProcessors();
            }

            @Override
            public String cpusAllowedList() {
                return readCpusAllowedList();
            }
        };
    }

    /** The {@code Cpus_allowed_list} line of {@code /proc/self/status}, or null when it cannot be read. */
    static String readCpusAllowedList() {
        try {
            String text = StartChecks.readProc(Path.of("/proc/self/status"));
            for (String line : text.split("\n", -1)) {
                if (line.startsWith("Cpus_allowed_list:")) {
                    return line.endsWith("\r") ? line.substring(0, line.length() - 1) : line;
                }
            }
        } catch (IOException | RuntimeException e) {
            return null;
        }
        return null;
    }

    void start() {
        executor.scheduleAtFixedRate(this::sample, 0, 1, TimeUnit.SECONDS);
    }

    void sample() {
        try {
            long cpu = source.processCpuNanos();
            long t = source.monotonicNanos();
            if (cpu < 0) {
                return;
            }
            synchronized (samples) {
                samples.add(new Sample(t, cpu));
            }
        } catch (RuntimeException ignored) {
            // One missed sample does not stop the series.
        }
    }

    /**
     * @param steadyFromNs monotonic time at which the steady window starts. Null uses every interval for both
     *                     windows (a run that has no open-loop {@code t0}).
     */
    Report report(Long steadyFromNs) {
        return report(steadyFromNs, null);
    }

    /**
     * @param steadyUntilNs monotonic time at which the steady window ends (the loadgen starts closing its sessions);
     *                      an interval whose later sample is after it is not steady. Null leaves the end open.
     */
    Report report(Long steadyFromNs, Long steadyUntilNs) {
        List<Sample> copy;
        synchronized (samples) {
            copy = List.copyOf(samples);
        }
        int processors = source.availableProcessors();
        Window whole = window(copy, processors, null, null);
        Window steady = steadyFromNs == null && steadyUntilNs == null
                ? whole : window(copy, processors, steadyFromNs, steadyUntilNs);
        return new Report(copy, processors, source.cpusAllowedList(), steadyFromNs, steadyUntilNs, whole, steady);
    }

    /**
     * Fractions {@code Δprocess_cpu_ns / (Δt_ns × available_processors)}. An interval is in the steady window when
     * its earlier sample is at or after {@code steadyFromNs}. Null {@code steadyFromNs} keeps every interval.
     */
    static Window window(List<Sample> samples, int processors, Long steadyFromNs) {
        return window(samples, processors, steadyFromNs, null);
    }

    /** As {@link #window(List, int, Long)}, and an interval whose later sample is after {@code steadyUntilNs} is out. */
    static Window window(List<Sample> samples, int processors, Long steadyFromNs, Long steadyUntilNs) {
        if (processors < 1) {
            return new Window(0, null, null);
        }
        double sum = 0;
        int n = 0;
        Double max = null;
        for (int i = 1; i < samples.size(); i++) {
            Sample left = samples.get(i - 1);
            Sample right = samples.get(i);
            long dt = right.tNs() - left.tNs();
            if (dt <= 0 || left.processCpuNs() < 0 || right.processCpuNs() < 0) {
                continue;
            }
            if (steadyFromNs != null && left.tNs() < steadyFromNs) {
                continue;
            }
            if (steadyUntilNs != null && right.tNs() > steadyUntilNs) {
                continue;
            }
            double fraction = (right.processCpuNs() - left.processCpuNs()) / ((double) dt * processors);
            sum += fraction;
            n++;
            max = max == null ? fraction : Math.max(max, fraction);
        }
        return new Window(n, n == 0 ? null : sum / n, max);
    }

    void writeCsv(Path path) throws IOException {
        List<Sample> copy;
        synchronized (samples) {
            copy = List.copyOf(samples);
        }
        writeCsv(path, copy);
    }

    static void writeCsv(Path path, List<Sample> samples) throws IOException {
        StringBuilder text = new StringBuilder("t_ns,process_cpu_ns\n");
        for (Sample sample : samples) {
            text.append(sample.tNs()).append(',').append(sample.processCpuNs()).append('\n');
        }
        Files.writeString(path, text.toString());
    }

    @Override
    public void close() {
        if (stopped) {
            return;
        }
        stopped = true;
        executor.shutdownNow();
    }
}
