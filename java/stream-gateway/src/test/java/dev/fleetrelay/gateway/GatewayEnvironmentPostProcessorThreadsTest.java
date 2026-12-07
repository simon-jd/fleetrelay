package dev.fleetrelay.gateway;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.config.ListenAddress;
import dev.fleetrelay.runtime.GoTomcatDefaults;
import java.util.HashMap;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.springframework.core.env.MapPropertySource;
import org.springframework.core.env.PropertySource;
import org.springframework.core.env.StandardEnvironment;

/**
 * G4: the gateway's highest-precedence property map. The default map is the map the gateway put before the switch,
 * byte for byte (a frozen copy of that code below); the platform map differs in exactly one key.
 */
class GatewayEnvironmentPostProcessorThreadsTest {

    @Test
    void defaultMapIsTheMapBeforeTheSwitch() {
        assertThat(map(ThreadModel.VIRTUAL)).isEqualTo(frozenMap());
    }

    @Test
    void platformMapDiffersInExactlyOneKey() {
        Map<String, Object> platform = map(ThreadModel.PLATFORM);
        Map<String, Object> before = frozenMap();
        assertThat(platform.keySet()).isEqualTo(before.keySet());
        Map<String, Object> changed = new HashMap<>();
        for (Map.Entry<String, Object> e : platform.entrySet()) {
            if (!e.getValue().equals(before.get(e.getKey()))) {
                changed.put(e.getKey(), e.getValue());
            }
        }
        assertThat(changed).containsExactly(Map.entry("spring.threads.virtual.enabled", "false"));
    }

    @Test
    void theOneArgumentBindUsesTheJvmMode() {
        StandardEnvironment environment = new StandardEnvironment();
        GatewayEnvironmentPostProcessor.bind(environment);
        assertThat(environment.getProperty("spring.threads.virtual.enabled"))
                .isEqualTo(GatewayThreads.mode().isVirtual() ? "true" : "false");
        assertThat(environment.getPropertySources().iterator().next().getName()).isEqualTo("fleetrelay-gateway");
    }

    private static Map<String, Object> map(ThreadModel mode) {
        StandardEnvironment environment = new StandardEnvironment();
        GatewayEnvironmentPostProcessor.bind(environment, mode);
        PropertySource<?> first = environment.getPropertySources().iterator().next();
        assertThat(first.getName()).isEqualTo("fleetrelay-gateway");
        return new HashMap<>(((MapPropertySource) first).getSource());
    }

    /** The body of {@code GatewayEnvironmentPostProcessor.bind} before the thread-model switch, kept verbatim. */
    private static Map<String, Object> frozenMap() {
        dev.fleetrelay.config.GoConfig config = GatewayEnvironment.config();
        Map<String, Object> values = new HashMap<>();
        ListenAddress http = ListenAddress.parse(config.str("HTTP_ADDR", ":8081"));
        values.put("server.port", http.port());
        if (!http.host().isEmpty()) {
            values.put("server.address", http.host());
        }
        ListenAddress grpc = ListenAddress.parse(config.str("GRPC_ADDR", ":9090"));
        if (grpc.host().isEmpty()) {
            values.put("spring.grpc.server.port", grpc.port());
        } else {
            values.put("spring.grpc.server.address", grpc.goListenForm());
        }
        values.put("spring.grpc.server.reflection.enabled", "false");
        values.put("spring.grpc.server.health.enabled", "false");
        values.put("spring.grpc.server.shutdown-grace-period", "-1s");
        values.put("spring.threads.virtual.enabled", "true");
        values.put("server.shutdown", "immediate");
        if (!GoTomcatDefaults.phase2()) {
            values.put("spring.servlet.multipart.enabled", "false");
            values.put("spring.mvc.problemdetails.enabled", "false");
            values.put("server.error.whitelabel.enabled", "false");
            values.put("spring.autoconfigure.exclude",
                    "org.springframework.boot.webmvc.autoconfigure.error.ErrorMvcAutoConfiguration");
            values.put("server.max-http-request-header-size", "64KB");
            values.put("server.tomcat.max-keep-alive-requests", "-1");
            values.put("spring.main.log-startup-info", "false");
        }
        return values;
    }
}
