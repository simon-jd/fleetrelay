package dev.fleetrelay.gateway;

import dev.fleetrelay.runtime.GoServerRules;
import dev.fleetrelay.runtime.GoTomcatDefaults;
import jakarta.servlet.DispatcherType;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.boot.tomcat.servlet.TomcatServletWebServerFactory;
import org.springframework.boot.web.server.WebServerFactoryCustomizer;
import org.springframework.boot.web.servlet.FilterRegistrationBean;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;

/**
 * Go's HTTP server defaults on the gateway connector. The keep-alive response header is also cleared by
 * {@code ConsoleWebSocketConfig}, which stays in place so the phase-2 switch still removes it.
 *
 * <p>A {@code TomcatConnectorCustomizer} bean runs before Boot's
 * {@code TomcatWebServerFactoryCustomizer} (order 0). That customizer then writes
 * {@code server.max-http-request-header-size} (8 KiB) and {@code server.tomcat.max-keep-alive-requests} (100)
 * onto the connector. This bean is ordered last so {@link GoTomcatDefaults#customize} runs after those writes.
 * {@code fleetrelay.http.phase2=true} makes {@code customize} a no-op, and Boot's values stay.
 */
@Configuration
public class GatewayHttpDefaults {

    @Bean
    @Order(Ordered.LOWEST_PRECEDENCE)
    WebServerFactoryCustomizer<TomcatServletWebServerFactory> goTomcatDefaults() {
        return factory -> factory.addConnectorCustomizers(GoTomcatDefaults::customize);
    }

    /** Absent when {@code fleetrelay.http.phase2=true}, so the phase-2 filter chain is unchanged. */
    @Bean
    @ConditionalOnProperty(name = GoTomcatDefaults.PHASE2_PROPERTY, havingValue = "false", matchIfMissing = true)
    FilterRegistrationBean<GoServerRules> goServerRules() {
        FilterRegistrationBean<GoServerRules> registration = new FilterRegistrationBean<>(new GoServerRules());
        registration.addUrlPatterns("/*");
        registration.setOrder(Ordered.HIGHEST_PRECEDENCE);
        registration.setDispatcherTypes(DispatcherType.REQUEST);
        registration.setAsyncSupported(true);
        return registration;
    }
}
