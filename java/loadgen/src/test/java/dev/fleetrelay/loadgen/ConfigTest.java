package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.time.Duration;
import org.junit.jupiter.api.Test;

class ConfigTest {

    @Test
    void helpNamesTheMainClassAndDoesNotListen() {
        String help = Loadgen.help();
        assertThat(help).contains("dev.fleetrelay.loadgen.Loadgen");
        assertThat(help).contains("java --enable-native-access=ALL-UNNAMED -jar loadgen.jar");
        assertThat(help).contains("java --enable-native-access=ALL-UNNAMED -cp");
        assertThat(help).doesNotContain("8080");
        assertThat(help).contains("does not listen");
        assertThat(help).contains("-Xlog:gc*:file=gc.log");
        assertThat(help).contains("-Xlog:gc:file=gc.log");
        assertThat(help).contains("--gc-log gc.log");
    }

    @Test
    void warmupMustBeAWholeNumberOfSeconds() {
        Config whole = Config.parse(args("--rate", "1", "--count", "1", "--warmup", "2",
                "--control-api", "http://127.0.0.1:9", "--database-url", "postgres://127.0.0.1:1/db"));
        assertThat(whole.warmupSeconds).isEqualTo(2);
        Config zero = Config.parse(new String[] {
                "--gateways", "127.0.0.1:9", "--devices", "1", "--duration", "1", "--idle",
                "--warmup", "0", "--output", "out", "--run", "w0"
        });
        assertThat(zero.warmupSeconds).isZero();
        assertThatThrownBy(() -> Config.parse(args("--rate", "1", "--count", "1", "--warmup", "1.5",
                "--control-api", "http://127.0.0.1:9", "--database-url", "postgres://127.0.0.1:1/db")))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessageContaining("whole number");
        assertThatThrownBy(() -> Config.parse(args("--rate", "1", "--count", "1", "--warmup", "-1",
                "--control-api", "http://127.0.0.1:9", "--database-url", "postgres://127.0.0.1:1/db")))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void countWinsAndModesAreExclusive() {
        Config open = Config.parse(args("--rate", "10", "--duration", "100", "--count", "3",
                "--control-api", "http://127.0.0.1:9", "--database-url", "postgres://127.0.0.1:1/db"));
        assertThat(open.count).isEqualTo(3);
        assertThat(open.deviceId(2)).isEqualTo("perf-" + open.runId + "-2");

        Config derived = Config.parse(args("--rate", "10", "--duration", "2.5",
                "--control-api", "http://127.0.0.1:9/", "--database-url", "postgres://127.0.0.1:1/db"));
        assertThat(derived.count).isEqualTo(25);
        assertThat(derived.controlApi).isEqualTo("http://127.0.0.1:9");

        Config idle = Config.parse(new String[] {
                "--gateways", "127.0.0.1:9", "--devices", "2", "--duration", "1", "--idle",
                "--output", "target/loadgen-unit/cfg", "--run", "idle_1"
        });
        assertThat(idle.idle).isTrue();
        assertThat(idle.controlApi).isNull();

        assertThatThrownBy(() -> Config.parse(args("--idle", "--rest-throughput", "--duration", "1")))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> Config.parse(new String[] {"--devices", "1", "--output", "out"}))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> Config.parse(args("--run", "bad id")))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void defaultSubmitExecutorIsVirtualAndTheOnlineWaitGrowsWithTheFleet() {
        Config config = Config.parse(new String[] {"--idle", "--duration", "1", "--devices", "3",
                "--gateways", "127.0.0.1:1", "--output", "target/x"});
        assertThat(config.submitThreads()).isZero();
        assertThat(config.connectRate).isEqualTo(250);
        assertThat(Loadgen.connectOffsetNanos(0, 250)).isZero();
        assertThat(Loadgen.connectOffsetNanos(4_999, 250)).isEqualTo(19_996_000_000L);
        assertThat(Loadgen.connectOffsetNanos(4_999, 0)).isZero();
        assertThatThrownBy(() -> Config.parse(new String[] {"--idle", "--duration", "1", "--devices", "3",
                "--gateways", "127.0.0.1:1", "--output", "target/x", "--connect-rate", "-1"}))
                .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("--connect-rate");
        assertThat(Loadgen.onlineWait(100)).isEqualTo(Duration.ofSeconds(32));
        assertThat(Loadgen.onlineWait(5_000)).isEqualTo(Duration.ofSeconds(130));
        assertThat(Loadgen.outboxWait(100)).isEqualTo(Duration.ofMillis(32_500));
        assertThat(Loadgen.outboxWait(5_000)).isEqualTo(Duration.ofSeconds(155));
    }

    private static String[] args(String... extra) {
        String[] head = {"--gateways", "127.0.0.1:9,127.0.0.1:10", "--devices", "4", "--output", "out"};
        String[] all = new String[head.length + extra.length];
        System.arraycopy(head, 0, all, 0, head.length);
        System.arraycopy(extra, 0, all, head.length, extra.length);
        return all;
    }
}
