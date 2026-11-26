package dev.fleetrelay.config;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.util.Map;
import org.junit.jupiter.api.Test;

/** Inventory §9 defaults and the three {@code MAX_DELIVERY_ATTEMPTS} cases from F34, by variable name. */
class Section9Test {

    private final GoConfig unset = GoConfig.of(Map.of());

    @Test
    void unsetValuesUseTheInventoryDefaults() {
        assertThat(unset.optional("DATABASE_URL")).isEmpty();
        assertThat(unset.optional("REDIS_ADDR")).isEmpty();
        assertThat(unset.optional("DEVICE_JOURNAL_PATH")).isEmpty();
        assertThat(unset.str("REDIS_ADDR", "redis:6379")).isEqualTo("redis:6379");
        assertThat(unset.str("GATEWAY_ID", "gateway-a")).isEqualTo("gateway-a");
        assertThat(unset.str("CONTROL_API_URL", "http://control-api:8080")).isEqualTo("http://control-api:8080");
        assertThat(unset.str("INTERNAL_SHARED_TOKEN", "dev-internal-only")).isEqualTo("dev-internal-only");
        assertThat(unset.str("DEV_OPERATOR_TOKEN", "dev-operator-token")).isEqualTo("dev-operator-token");
        assertThat(unset.str("DEV_VIEWER_TOKEN", "dev-viewer-token")).isEqualTo("dev-viewer-token");
        assertThat(unset.str("DEVICE_ID", "vacuum-floor-2")).isEqualTo("vacuum-floor-2");
        assertThat(unset.str("GATEWAY_GRPC_ADDR", "stream-gateway:9090")).isEqualTo("stream-gateway:9090");
        assertThat(GoConfig.splitComma(unset.str("GATEWAY_GRPC_ADDR", "stream-gateway:9090")))
                .containsExactly("stream-gateway:9090");
        assertThat(GoConfig.fields(unset.str("WS_ORIGINS", "localhost:* 127.0.0.1:*")))
                .containsExactly("localhost:*", "127.0.0.1:*");
        assertThat(unset.dispatcherInt("MAX_DELIVERY_ATTEMPTS", 3)).isEqualTo(3);
        assertThat(unset.simDelayMs("ADAPTER_DELAY_MS", 25)).isEqualTo(25);
        assertThat(unset.exactTrue("DROP_FIRST_ACK")).isFalse();
        assertThat(unset.exactTrue("SIM_EXIT_AFTER_PERSIST")).isFalse();
        assertListen(":8080", "", 8080);
        assertListen(":8081", "", 8081);
        assertListen(":9090", "", 9090);
        assertListen(":8082", "", 8082);
    }

    @Test
    void maxDeliveryAttemptsTruncatesToUint32() {
        assertThat(attempts("4294967296")).isZero();
        assertThat(attempts("4294967297")).isEqualTo(1);
        assertThat(attempts("9223372036854775808")).isEqualTo(3);
        assertThat(attempts("0")).isEqualTo(3);
        assertThat(attempts("-1")).isEqualTo(3);
        assertThat(attempts("4")).isEqualTo(4);
    }

    @Test
    void adapterDelayKeepsNegativesAndDropsInvalidText() {
        assertThat(delay("-5")).isEqualTo(-5);
        assertThat(delay("0")).isZero();
        assertThat(delay("nope")).isEqualTo(25);
        assertThat(delay("9223372036854775808")).isEqualTo(25);
    }

    @Test
    void flagsAndRequiredMatchTheGoChecks() {
        assertThat(GoConfig.of(Map.of("DROP_FIRST_ACK", "true")).exactTrue("DROP_FIRST_ACK")).isTrue();
        assertThat(GoConfig.of(Map.of("DROP_FIRST_ACK", "TRUE")).exactTrue("DROP_FIRST_ACK")).isFalse();
        assertThat(GoConfig.of(Map.of("SIM_EXIT_AFTER_PERSIST", "true")).exactTrue("SIM_EXIT_AFTER_PERSIST")).isTrue();
        assertThat(GoConfig.of(Map.of("DATABASE_URL", "postgres://localhost/db")).required("DATABASE_URL"))
                .isEqualTo("postgres://localhost/db");
        assertThatThrownBy(() -> unset.required("DATABASE_URL"))
                .isInstanceOf(IllegalStateException.class)
                .hasMessage("DATABASE_URL is required");
        assertThat(GoConfig.of(Map.of("HTTP_ADDR", "  :8080")).str("HTTP_ADDR", ":8080")).isEqualTo("  :8080");
    }

    @Test
    void systemEnvironmentTreatsAMissingKeyAsEmpty() {
        assertThat(GoConfig.system().optional("FLEETRELAY_WP5_UNSET_SENTINEL")).isEmpty();
    }

    private static long attempts(String raw) {
        return GoConfig.of(Map.of("MAX_DELIVERY_ATTEMPTS", raw)).dispatcherInt("MAX_DELIVERY_ATTEMPTS", 3);
    }

    private static long delay(String raw) {
        return GoConfig.of(Map.of("ADAPTER_DELAY_MS", raw)).simDelayMs("ADAPTER_DELAY_MS", 25);
    }

    private void assertListen(String raw, String host, int port) {
        ListenAddress addr = ListenAddress.parse(unset.str(
                raw.equals(":8080") || raw.equals(":8081") ? "HTTP_ADDR" : raw.equals(":9090") ? "GRPC_ADDR" : "METRICS_ADDR",
                raw));
        assertThat(addr.host()).isEmpty();
        assertThat(addr.zone()).isEmpty();
        assertThat(addr.port()).isEqualTo(port);
        assertThat(addr.goListenForm()).isEqualTo(host.isEmpty() ? ":" + port : host + ":" + port);
    }
}
