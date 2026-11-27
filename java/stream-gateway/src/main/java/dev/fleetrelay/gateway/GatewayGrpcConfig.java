package dev.fleetrelay.gateway;

import dev.fleetrelay.relay.Registry;
import io.grpc.ServerBuilder;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.grpc.server.ServerBuilderCustomizer;

@Configuration
public class GatewayGrpcConfig {

    @Bean(destroyMethod = "close")
    ExecutorService grpcVirtualThreadExecutor() {
        return Executors.newThreadPerTaskExecutor(Thread.ofVirtual().name("grpc-vt-", 0).factory());
    }

    @Bean
    <T extends ServerBuilder<T>> ServerBuilderCustomizer<T> grpcExecutorCustomizer(ExecutorService grpcVirtualThreadExecutor) {
        return builder -> builder.executor(grpcVirtualThreadExecutor);
    }

    @Bean
    Registry registry() {
        return new Registry();
    }
}
