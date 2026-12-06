package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import java.nio.file.Files;
import java.nio.file.Path;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/** Open-file and ephemeral-port refusals happen before any dial. */
class StartCheckTest {

    private static final String LIMITS = """
            Limit                     Soft Limit           Hard Limit           Units
            Max cpu time              unlimited            unlimited            seconds
            Max open files            1024                 524288               files
            Max locked memory         8192                 8192                 bytes
            """;

    @Test
    void readsTheProcessLimits() {
        StartChecks.Limits limits = StartChecks.readOperatingSystem();
        assertThat(limits.openFileSoft()).isPositive();
        assertThat(limits.ephemeralHigh()).isGreaterThan(limits.ephemeralLow());
        assertThat(limits.ephemeralWidth()).isEqualTo(limits.ephemeralHigh() - limits.ephemeralLow() + 1);
    }

    @Test
    void parsesSoftLimitAndUnlimited() {
        StartChecks.Limits limits = StartChecks.parse(LIMITS, "32768\t60999\n");
        assertThat(limits.openFileSoft()).isEqualTo(1024);
        assertThat(limits.ephemeralLow()).isEqualTo(32768);
        assertThat(limits.ephemeralHigh()).isEqualTo(60999);
        assertThat(limits.ephemeralWidth()).isEqualTo(60999 - 32768 + 1);
        String unlimited = LIMITS.replace("1024                 524288", "unlimited            unlimited");
        assertThat(StartChecks.parse(unlimited, "1 2").openFileSoft()).isEqualTo(Long.MAX_VALUE);
    }

    @Test
    void refusesShortFileLimitOrNarrowPortRange() {
        StartChecks.Limits files = new StartChecks.Limits(1024, 32768, 60999);
        StartChecks.Decision fileDecision = StartChecks.evaluate(100, files);
        assertThat(fileDecision.ok()).isFalse();
        assertThat(fileDecision.requiredFiles()).isEqualTo(2L * 100 + 1024);
        assertThat(fileDecision.openFileSoft()).isEqualTo(1024);

        StartChecks.Limits ports = new StartChecks.Limits(1_000_000, 40_000, 40_010);
        StartChecks.Decision portDecision = StartChecks.evaluate(100, ports);
        assertThat(portDecision.ok()).isFalse();
        assertThat(portDecision.ephemeralWidth()).isEqualTo(11);

        StartChecks.Decision ok = StartChecks.evaluate(3, new StartChecks.Limits(100_000, 32768, 60999));
        assertThat(ok.ok()).isTrue();
        assertThat(ok.reason()).isNull();
    }

    @Test
    void executeRefusesBeforeDialling() throws Exception {
        Path dir = Path.of("target", "loadgen-unit", "refused");
        Files.createDirectories(dir);
        Config config = Config.parse(new String[] {
                "--gateways", "127.0.0.1:1",
                "--devices", "1",
                "--duration", "0.2",
                "--idle",
                "--output", dir.toString(),
                "--run", "refuseme",
                "--operator-token", "token-should-not-leak",
                "--database-url", "postgres://u:secret-db-password@127.0.0.1:1/db"
        });
        StartChecks.Limits limits = new StartChecks.Limits(100, 40_000, 40_010);
        long started = System.nanoTime();
        int code = Loadgen.execute(config, limits);
        long elapsedMs = (System.nanoTime() - started) / 1_000_000L;
        assertThat(code).isEqualTo(1);
        assertThat(elapsedMs).isLessThan(2_000);
        String summary = Files.readString(dir.resolve("summary.json"));
        assertThat(summary).doesNotContain("secret-db-password");
        assertThat(summary).doesNotContain("token-should-not-leak");
        JsonNode root = JsonMapper.builder().build().readTree(summary);
        assertThat(root.get("start_checks").get("ok").asBoolean()).isFalse();
        assertThat(root.get("exit_code").asInt()).isEqualTo(1);
        assertThat(root.get("start_checks").get("open_file_limit").asLong()).isEqualTo(100);
    }
}
