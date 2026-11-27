package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.store.OutboxStats;
import java.nio.charset.StandardCharsets;
import org.junit.jupiter.api.Test;

/** The %.6f golden is the Go generator's output. The empty exposition matches the service golden. */
class MetricsTextTest {

    @Test
    void formatSecondsMatchesGoGolden() throws Exception {
        double[] values = {0, 1.0000005, 0.1234565, 2.0000025, 12.3456785, 0.0078125, 86400.1234565};
        String golden = new String(getClass().getResourceAsStream("/go-fixtures/metrics.txt").readAllBytes(),
                StandardCharsets.UTF_8);
        String[] lines = golden.split("\n", -1);
        assertThat(lines).hasSize(values.length + 1);
        assertThat(lines[lines.length - 1]).isEmpty();
        for (int i = 0; i < values.length; i++) {
            assertThat(MetricsText.formatSeconds(values[i])).isEqualTo(lines[i]);
        }
    }

    @Test
    void emptyExpositionMatchesServiceGolden() throws Exception {
        String body = MetricsText.exposition(new OutboxStats(0, 0, 0.0));
        String golden = java.nio.file.Files.readString(Support.repoRoot()
                .resolve("java/scripts/goldens/metrics-dispatcher.txt"));
        assertThat(body).isEqualTo(golden);
    }
}
