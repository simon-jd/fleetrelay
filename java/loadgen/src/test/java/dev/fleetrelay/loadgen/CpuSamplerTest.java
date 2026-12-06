package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;

/** CPU fractions from an injected clock, not from the host's process load. */
class CpuSamplerTest {

    @Test
    void fractionIsCpuDeltaOverWallDeltaTimesProcessors() throws Exception {
        long[] mono = {1_000_000_000L};
        long[] cpu = {0L};
        CpuSampler sampler = new CpuSampler(new CpuSampler.Source() {
            @Override
            public long monotonicNanos() {
                return mono[0];
            }

            @Override
            public long processCpuNanos() {
                return cpu[0];
            }

            @Override
            public int availableProcessors() {
                return 4;
            }

            @Override
            public String cpusAllowedList() {
                return "Cpus_allowed_list:\t0-3";
            }
        });
        sampler.sample();
        mono[0] = 2_000_000_000L;
        cpu[0] = 800_000_000L;
        sampler.sample();
        mono[0] = 3_000_000_000L;
        cpu[0] = 1_600_000_000L;
        sampler.sample();
        mono[0] = 4_000_000_000L;
        cpu[0] = 4_440_000_000L;
        sampler.sample();
        CpuSampler.Report report = sampler.report(3_000_000_000L);
        sampler.close();

        assertThat(report.availableProcessors()).isEqualTo(4);
        assertThat(report.cpusAllowedList()).isEqualTo("Cpus_allowed_list:\t0-3");
        assertThat(report.samples()).hasSize(4);
        double fifth = 800_000_000d / (1_000_000_000d * 4);
        double hot = 2_840_000_000d / (1_000_000_000d * 4);
        assertThat(report.wholeRun().intervals()).isEqualTo(3);
        assertThat(report.wholeRun().max()).isEqualTo(hot);
        assertThat(report.wholeRun().mean()).isEqualTo((fifth + fifth + hot) / 3);
        assertThat(report.steady().intervals()).isEqualTo(1);
        assertThat(report.steady().max()).isEqualTo(hot);
        assertThat(report.steady().mean()).isEqualTo(hot);

        Path csv = Path.of("target", "loadgen-unit", "cpu", "cpu.csv");
        Files.createDirectories(csv.getParent());
        CpuSampler.writeCsv(csv, report.samples());
        assertThat(Files.readString(csv)).isEqualTo("""
                t_ns,process_cpu_ns
                1000000000,0
                2000000000,800000000
                3000000000,1600000000
                4000000000,4440000000
                """);
    }

    @Test
    void steadyWindowStartsAtTheEarlierSample() {
        List<CpuSampler.Sample> samples = new ArrayList<>();
        long t = 1_000_000_000L;
        long cpu = 0;
        for (int i = 0; i < 5; i++) {
            samples.add(new CpuSampler.Sample(t, cpu));
            t += 1_000_000_000L;
            cpu += 800_000_000L;
        }
        CpuSampler.Window whole = CpuSampler.window(samples, 4, null);
        assertThat(whole.intervals()).isEqualTo(4);
        assertThat(whole.max()).isEqualTo(800_000_000d / (1_000_000_000d * 4));
        CpuSampler.Window steady = CpuSampler.window(samples, 4, 3_000_000_000L);
        assertThat(steady.intervals()).isEqualTo(2);
        assertThat(steady.mean()).isEqualTo(whole.mean());
        assertThat(CpuSampler.window(samples, 0, null).intervals()).isZero();
    }

    /** The interval that ends after the sessions start closing (the close burst) is not steady. */
    @Test
    void steadyWindowEndsWhenTheSessionsClose() {
        List<CpuSampler.Sample> samples = List.of(
                new CpuSampler.Sample(1_000_000_000L, 0),
                new CpuSampler.Sample(2_000_000_000L, 800_000_000L),
                new CpuSampler.Sample(3_000_000_000L, 1_600_000_000L),
                new CpuSampler.Sample(4_000_000_000L, 4_800_000_000L));
        CpuSampler.Window open = CpuSampler.window(samples, 4, 2_000_000_000L, null);
        assertThat(open.max()).isEqualTo(3_200_000_000d / (1_000_000_000d * 4));
        CpuSampler.Window closed = CpuSampler.window(samples, 4, 2_000_000_000L, 3_500_000_000L);
        assertThat(closed.intervals()).isEqualTo(1);
        assertThat(closed.max()).isEqualTo(800_000_000d / (1_000_000_000d * 4));
        assertThat(CpuSampler.window(samples, 4, 2_000_000_000L, 4_000_000_000L).intervals()).isEqualTo(2);
    }
}
