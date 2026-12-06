package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/** {@code --gc-log} is accepted only when the injected JVM arguments write GC events to that file. */
class GcLogCheckTest {

    @Test
    void acceptsTheTwoUnifiedLoggingFormsAndRefusesTheRest() {
        Path path = Path.of("gc.log");
        assertThat(GcLogCheck.refusal(null, List.of())).isNull();
        assertThat(GcLogCheck.refusal(path, List.of("-Xlog:gc*:file=gc.log"))).isNull();
        assertThat(GcLogCheck.refusal(path, List.of("-Xlog:gc:file=gc.log"))).isNull();
        assertThat(GcLogCheck.refusal(path, List.of("-Xlog:gc*:file=gc.log:time,level,tags"))).isNull();
        assertThat(GcLogCheck.refusal(path, List.of("-Xlog:gc:file=gc.log:uptime"))).isNull();
        assertThat(GcLogCheck.refusal(path, List.of("-Xlog:gc+heap:file=gc.log"))).contains("gc.log");
        assertThat(GcLogCheck.refusal(path, List.of("-Xlog:gc*:file=other.log"))).contains("gc.log");
        assertThat(GcLogCheck.refusal(path, List.of("--enable-native-access=ALL-UNNAMED"))).contains("-Xlog:gc*:file=");
    }

    @Test
    void executeRefusesBeforeDiallingWhenTheArgumentIsMissing() throws Exception {
        Path dir = Path.of("target", "loadgen-unit", "gc-refused");
        Files.createDirectories(dir);
        String gcLog = "target/loadgen-unit/gc-refused/gc.log";
        Config config = Config.parse(new String[] {
                "--gateways", "127.0.0.1:1",
                "--devices", "1",
                "--duration", "30",
                "--idle",
                "--output", dir.toString(),
                "--run", "gcrefused",
                "--gc-log", gcLog,
                "--operator-token", "token-should-not-leak",
                "--database-url", "postgres://u:secret-db-password@127.0.0.1:1/db"
        });
        StartChecks.Limits limits = new StartChecks.Limits(1_000_000, 32768, 60999);
        long started = System.nanoTime();
        int code = Loadgen.execute(config, limits, List.of("--enable-native-access=ALL-UNNAMED"));
        long elapsedMs = (System.nanoTime() - started) / 1_000_000L;
        assertThat(code).isEqualTo(1);
        assertThat(elapsedMs).isLessThan(2_000);
        String summary = Files.readString(dir.resolve("summary.json"));
        assertThat(summary).doesNotContain("secret-db-password");
        assertThat(summary).doesNotContain("token-should-not-leak");
        JsonNode root = JsonMapper.builder().build().readTree(summary);
        assertThat(root.get("exit_code").asInt()).isEqualTo(1);
        assertThat(root.get("failure").asText()).contains("-Xlog:gc*:file=" + gcLog);
        assertThat(root.get("start_checks").get("ok").asBoolean()).isTrue();
        // A refused run still seals cleanly: no seal failure, and cpu.csv is written.
        assertThat(root.has("seal_failure")).as(summary).isFalse();
        assertThat(dir.resolve("cpu.csv")).exists();
    }
}
