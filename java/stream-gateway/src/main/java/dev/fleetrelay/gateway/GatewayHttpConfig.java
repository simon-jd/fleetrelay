package dev.fleetrelay.gateway;

import dev.fleetrelay.gateway.connect.ControlClient;
import dev.fleetrelay.gateway.redis.GatewayRedis;
import dev.fleetrelay.gateway.ws.OperatorWebSocket;
import dev.fleetrelay.runtime.GoMux;
import dev.fleetrelay.runtime.GoMuxFilter;
import jakarta.servlet.DispatcherType;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.boot.web.servlet.FilterRegistrationBean;
import org.springframework.boot.web.servlet.ServletRegistrationBean;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.core.Ordered;

@Configuration
public class GatewayHttpConfig {

    @Bean
    ControlClient controlClient(GatewayEnvironment environment) {
        return new ControlClient(environment.controlApiUrl(), environment.internalToken(), environment.operatorToken());
    }

    @Bean
    GatewayProbeServlet gatewayProbeServlet(GatewayRedis redis, ControlClient control, GatewayServing serving) {
        return new GatewayProbeServlet(redis, control, serving);
    }

    @Bean
    ServletRegistrationBean<GatewayProbeServlet> gatewayProbes(GatewayProbeServlet servlet) {
        return new ServletRegistrationBean<>(servlet, "/healthz", "/readyz", "/metrics");
    }

    @Bean
    GoMuxFilter goMuxFilter(ObjectProvider<OperatorWebSocket> webSocket) {
        GoMux.Builder builder = GoMux.builder()
                .handle("GET /healthz")
                .handle("GET /readyz")
                .handle("GET /metrics");
        if (webSocket.getIfAvailable() != null) {
            builder.handle("GET /ws");
        }
        return new GoMuxFilter(builder.build());
    }

    @Bean
    FilterRegistrationBean<GoMuxFilter> goMuxRegistration(GoMuxFilter filter) {
        FilterRegistrationBean<GoMuxFilter> registration = new FilterRegistrationBean<>(filter);
        registration.addUrlPatterns("/*");
        registration.setOrder(Ordered.HIGHEST_PRECEDENCE);
        registration.setDispatcherTypes(DispatcherType.REQUEST);
        return registration;
    }
}
