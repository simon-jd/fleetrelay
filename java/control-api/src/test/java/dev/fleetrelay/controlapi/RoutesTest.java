package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.runtime.GoMux;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;

/** One route table for the filter and the router, Go's ten patterns, and no client-side UUID parsing (F27). */
class RoutesTest {

    @Test
    void patternsAreGosTen() {
        assertThat(ControlHttp.PATTERNS).containsExactly(
                "GET /healthz", "GET /readyz", "GET /metrics", "GET /v1/devices", "POST /v1/sessions",
                "POST /v1/leases/acquire", "POST /v1/commands", "GET /v1/commands/{id}",
                "POST /v1/commands/{id}/dispatched", "POST /v1/commands/{id}/ack");
        GoMux mux = ControlHttp.mux();
        for (String pattern : ControlHttp.PATTERNS) {
            String[] parts = pattern.split(" ", 2);
            GoMux.Decision d = mux.decide(parts[0], parts[1].replace("{id}", "x"), null);
            assertThat(d.kind).isEqualTo(GoMux.Kind.MATCH);
            assertThat(d.pattern).isEqualTo(pattern);
        }
    }

    @Test
    void pathIdIsGoUnescapedWithoutParsing() {
        assertThat(ControlHttp.pathId("/v1/commands/%41/ack")).isEqualTo("A");
        assertThat(ControlHttp.pathId("/v1/commands/a+b;x=1")).isEqualTo("a+b;x=1");
        assertThat(ControlHttp.pathId("/v1/commands/not-a-uuid")).isEqualTo("not-a-uuid");
    }

    @Test
    void noUuidParsingInMainSources() throws Exception {
        try (Stream<Path> files = Files.walk(Path.of("src/main/java"))) {
            List<Path> offenders = files.filter(p -> p.toString().endsWith(".java")).filter(p -> {
                try {
                    return Files.readString(p).contains("UUID.fromString");
                } catch (java.io.IOException e) {
                    throw new IllegalStateException(e);
                }
            }).toList();
            assertThat(offenders).isEmpty();
        }
    }

    @Test
    void goFoldMatchesGo() {
        assertThat(GoDecode.goFold("ſtate")).isEqualTo("STATE");
        assertThat(GoDecode.goFold("idempotency_Key")).isEqualTo("IDEMPOTENCY_KEY");
        assertThat(GoDecode.goFold("device_id")).isEqualTo("DEVICE_ID");
    }
}
