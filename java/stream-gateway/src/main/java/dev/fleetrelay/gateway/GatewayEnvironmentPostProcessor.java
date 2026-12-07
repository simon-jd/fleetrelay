package dev.fleetrelay.gateway;

import dev.fleetrelay.config.ListenAddress;
import dev.fleetrelay.runtime.GoTomcatDefaults;
import java.util.HashMap;
import java.util.Map;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.env.EnvironmentPostProcessor;
import org.springframework.core.Ordered;
import org.springframework.core.env.ConfigurableEnvironment;
import org.springframework.core.env.MapPropertySource;

/**
 * Maps {@code HTTP_ADDR} and {@code GRPC_ADDR} onto Spring before later property sources. An empty host binds every
 * interface. A non-empty gRPC host is set only as {@code spring.grpc.server.address}, because setting that together
 * with {@code spring.grpc.server.port} makes the address win and the port is ignored.
 */
public final class GatewayEnvironmentPostProcessor implements EnvironmentPostProcessor, Ordered {

    @Override
    public void postProcessEnvironment(ConfigurableEnvironment environment, SpringApplication application) {
        bind(environment);
    }

    /**
     * Same map as the post-processor. {@code java -jar} does not see
     * {@code META-INF/spring/org.springframework.boot.env.EnvironmentPostProcessor.imports}: the repackaged jar
     * leaves that file at the outer root, and {@code JarLauncher}'s classpath is {@code BOOT-INF/classes} plus
     * {@code BOOT-INF/lib}. {@link GatewayApplication#main} applies this map from an initializer before refresh.
     * Tests load the post-processor from {@code target/classes} and do not call {@code main}.
     */
    public static void bind(ConfigurableEnvironment environment) {
        // First read of fleetrelay.threads: an unknown value throws here, inside SpringApplication.run, before any
        // listener binds (GatewayApplication.startupExit turns it into exit 1).
        bind(environment, GatewayThreads.mode());
    }

    /**
     * The map for an explicit thread model. Default mode puts exactly the map above; platform mode differs only in
     * {@code spring.threads.virtual.enabled=false}, which turns Boot's virtual Tomcat executor off so the platform
     * pool of {@link GatewayTomcatThreads} is the request executor.
     */
    static void bind(ConfigurableEnvironment environment, ThreadModel threads) {
        GoConfigView view = GoConfigView.from(GatewayEnvironment.config());
        Map<String, Object> values = new HashMap<>();
        ListenAddress http = view.http();
        values.put("server.port", http.port());
        if (!http.host().isEmpty()) {
            values.put("server.address", http.host());
        }
        ListenAddress grpc = view.grpc();
        if (grpc.host().isEmpty()) {
            values.put("spring.grpc.server.port", grpc.port());
        } else {
            values.put("spring.grpc.server.address", grpc.goListenForm());
        }
        values.put("spring.grpc.server.reflection.enabled", "false");
        values.put("spring.grpc.server.health.enabled", "false");
        values.put("spring.grpc.server.shutdown-grace-period", "-1s");
        values.put("spring.threads.virtual.enabled", threads.isVirtual() ? "true" : "false");
        values.put("server.shutdown", "immediate");
        // Phase 2 left Boot's error JSON, the multipart resolver and Boot's connector defaults on.
        // The switch keeps them. These two properties are the ones Boot writes onto the connector after a
        // TomcatConnectorCustomizer bean; GatewayHttpDefaults also applies them last, because Boot ignores a
        // non-positive server.tomcat.max-connections and does not accept a negative timeout.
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
        environment.getPropertySources().addFirst(new MapPropertySource("fleetrelay-gateway", values));
    }

    @Override
    public int getOrder() {
        return Ordered.HIGHEST_PRECEDENCE;
    }

    /**
     * Address view that does not construct {@link GatewayEnvironment}, so the instance string is still computed once
     * when the bean is created.
     */
    private record GoConfigView(dev.fleetrelay.config.GoConfig config) {
        static GoConfigView from(dev.fleetrelay.config.GoConfig config) {
            return new GoConfigView(config);
        }

        ListenAddress http() {
            return ListenAddress.parse(config.str("HTTP_ADDR", ":8081"));
        }

        ListenAddress grpc() {
            return ListenAddress.parse(config.str("GRPC_ADDR", ":9090"));
        }
    }
}
