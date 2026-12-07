package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.gateway.GatewayEnvironment;
import dev.fleetrelay.gateway.GatewayThreads;
import dev.fleetrelay.gateway.connect.ControlClient;
import jakarta.servlet.http.HttpServlet;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import org.apache.coyote.http11.AbstractHttp11Protocol;
import org.springframework.boot.tomcat.TomcatConnectorCustomizer;
import org.springframework.boot.web.servlet.ServletRegistrationBean;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/**
 * The console WebSocket. Registering the {@link OperatorWebSocket} bean adds {@code GET /ws} to the Go mux
 * ({@code GatewayHttpConfig}); this servlet is what the mux match reaches.
 */
@Configuration
public class ConsoleWebSocketConfig {

    @Bean
    ConsoleHandler consoleHandler(ControlClient control, GatewayEnvironment environment, GatewayThreads threads) {
        return new ConsoleHandler(ConsoleControl.of(control), environment.operatorToken(), environment.viewerToken(),
                threads);
    }

    @Bean
    ConsoleSocket consoleSocket(ConsoleHandler handler) {
        return new ConsoleSocket(handler);
    }

    @Bean
    ServletRegistrationBean<HttpServlet> consoleSocketServlet(ConsoleSocket socket) {
        HttpServlet servlet = new HttpServlet() {
            @Override
            protected void service(HttpServletRequest request, HttpServletResponse response) throws IOException {
                try {
                    socket.serve(request, response);
                } catch (IOException | RuntimeException failure) {
                    throw failure;
                } catch (Exception failure) {
                    throw new IOException(failure);
                }
            }
        };
        return new ServletRegistrationBean<>(servlet, "/ws");
    }

    /**
     * Tomcat adds {@code Keep-Alive: timeout=N} and {@code , keep-alive} to responses of keep-alive requests,
     * the 101 included. Go never sends that header.
     */
    @Bean
    TomcatConnectorCustomizer consoleKeepAliveHeaderOff() {
        return connector -> {
            if (connector.getProtocolHandler() instanceof AbstractHttp11Protocol<?> http11) {
                http11.setUseKeepAliveResponseHeader(false);
            }
        };
    }
}
